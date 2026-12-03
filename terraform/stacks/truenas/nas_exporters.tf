# Disk health and ZFS pool metrics for the main NAS (issue #2458): since
# TrueNAS 25.10 there is no smartd, and nothing else exposes S.M.A.R.T., disk
# temperature or pool state to Prometheus. One custom app, two containers:
#
#   smartctl-exporter  S.M.A.R.T. status, attributes, temperature and self-test
#                      logs for every disk (:9633).
#   node-exporter      the host's ZFS ARC and kernel stats, filesystems, load,
#                      and the textfile collector that carries the pool metrics
#                      the cron job below writes (:9100).
#
# Both ports are published on the NAS's apps address only (as kopia.tf's
# metrics port), plain HTTP and unauthenticated, nothing secret in them. The
# cluster scrapes them through metrics.nas.rtrox.io (ScrapeConfigs nas-smartctl
# and nas-node, cluster-apps/mini/observability/scrape-configs); alerts are the
# PrometheusRule nas-disks there. The S.M.A.R.T. self-tests themselves are two
# TrueNAS cron jobs (not here); the exporter only reads, it never starts one.
#
# Why privileged: smartctl needs the SG_IO / NVMe admin ioctls on the raw block
# devices, which a container only gets with the device nodes AND CAP_SYS_RAWIO
# (and a device cgroup that allows them). `privileged: true` with a bind of
# /dev is what the exporter's README documents. A read-only /dev mount would
# not help: ioctls don't care about the mount flag. The image is pinned by
# digest and nothing but the metrics port is published.
#
# Why not the ZFS pool metrics from node-exporter alone: it exposes ARC and
# per-dataset kstat I/O, not pool size, capacity, fragmentation or health. A
# 5-minute cron job writes those through the textfile collector instead (no
# extra exporter container, no image to track).
#
# Data: the textfile directory is a small dataset of our own on zippy, as
# kopia.tf and garage.tf do, so nothing is written into the apps pool's
# ix-applications area. Unlike theirs it has no prevent_destroy: it holds one
# file that the cron job rewrites every 5 minutes, so losing it costs nothing.
#
# Updating the compose is an in-place update; never rename the app (app_name
# forces a replace), as garage.tf. Renovate bumps the images.

locals {
  # renovate: datasource=docker
  nas_smartctl_exporter_image = "prometheuscommunity/smartctl-exporter:v0.15.0@sha256:a76e08dbf5db4781fefd1ed81c65ad46ae8d2849dae6b6d3acebcde2fc4e59d6"
  # renovate: datasource=docker
  nas_node_exporter_image = "quay.io/prometheus/node-exporter:v1.13.1@sha256:011e2d12c5bff759b90804bda642664775d7b4b127bf5148539bb82d3f590bb7"

  # The names the cluster scrapes (one DNS record, below, for both ports).
  nas_metrics_hostname       = "metrics.nas.rtrox.io"
  nas_smartctl_exporter_port = 9633
  nas_node_exporter_port     = 9100

  # Where the cron job writes and node-exporter reads (inside its container).
  nas_textfile_dir     = truenas_dataset.nas_exporters.mount_point
  nas_textfile_mount   = "/textfile"
  nas_zpool_prom_file  = "${local.nas_textfile_dir}/zpool.prom"
  nas_zpool_prom_stage = "${local.nas_textfile_dir}/.zpool.prom.tmp"

  nas_exporters_compose = {
    services = {
      smartctl-exporter = {
        image   = local.nas_smartctl_exporter_image
        restart = "unless-stopped"
        # root and privileged: see the header. The exporter polls every
        # 60 s (the image's default, stated so a change is deliberate) and
        # rescans for new or removed disks every 10 min. powermode-check
        # stays `standby`, so a spun-down HDD is skipped rather than woken.
        privileged = true
        user       = "root"
        command = [
          "--smartctl.interval=60s",
          "--smartctl.rescan=10m",
          "--smartctl.powermode-check=standby",
          "--web.listen-address=:${local.nas_smartctl_exporter_port}",
        ]
        mem_limit = "256m"
        volumes = [
          "/dev:/dev",
        ]
        ports = [
          "${local.nas_app_address}:${local.nas_smartctl_exporter_port}:${local.nas_smartctl_exporter_port}",
        ]
      }

      node-exporter = {
        image   = local.nas_node_exporter_image
        restart = "unless-stopped"
        # The host's PID namespace, so process and /proc-based collectors see
        # the NAS rather than the container.
        pid = "host"
        # The apps user, which the APPS dataset preset gives access to the
        # textfile directory. Everything else it reads is world-readable.
        user = "568:568"
        command = [
          "--path.rootfs=/host",
          "--web.listen-address=:${local.nas_node_exporter_port}",
          "--collector.textfile.directory=${local.nas_textfile_mount}",
          # Bridge-networked container: these would report the container's
          # own network namespace, not the NAS's, which is misleading. The
          # NAS's network is already seen from the switch and the router.
          "--no-collector.netdev",
          "--no-collector.netclass",
          "--no-collector.netstat",
          "--no-collector.sockstat",
          "--no-collector.arp",
          "--no-collector.conntrack",
          # The zfs collector (ARC, kstats) is on by default on Linux.
        ]
        mem_limit = "256m"
        volumes = [
          # Read-only host root; rslave so the pools' datasets mounted under
          # it later still show up.
          "/:/host:ro,rslave",
          "${local.nas_textfile_dir}:${local.nas_textfile_mount}:ro",
        ]
        ports = [
          "${local.nas_app_address}:${local.nas_node_exporter_port}:${local.nas_node_exporter_port}",
        ]
      }
    }
  }

  # Pool metrics in Prometheus text format, from `zpool list -Hp` (sizes in
  # bytes, health as a word, capacity and fragmentation as a number or `-`).
  # Written to a staging file in the same directory and then renamed, so
  # node-exporter never reads a half-written file; if zpool fails the old file
  # stays and its node_textfile_mtime_seconds goes stale (alert
  # NASPoolMetricsStale, which also fires if node-exporter can't read it). Capacity is allocated / size (0 to 1). Health is one
  # series per pool with the current state, value 1. No `%` anywhere (cron
  # treats it specially) and no timestamp metric: node-exporter's own
  # node_textfile_mtime_seconds shows freshness, so this needs nothing beyond
  # POSIX awk (the NAS may only have mawk). Each metric's lines are buffered and
  # printed together in END: the text format wants one group per metric.
  nas_zpool_awk = join(" ", [
    "{ p = \"{pool=\\\"\" $1 \"\\\"}\";",
    "s = s \"truenas_zpool_size_bytes\" p \" \" $2 \"\\n\";",
    "a = a \"truenas_zpool_allocated_bytes\" p \" \" $3 \"\\n\";",
    "f = f \"truenas_zpool_free_bytes\" p \" \" $4 \"\\n\";",
    "h = h \"truenas_zpool_health{pool=\\\"\" $1 \"\\\",state=\\\"\" $5 \"\\\"} 1\\n\";",
    "c = c \"truenas_zpool_capacity_ratio\" p \" \" $3 / $2 \"\\n\";",
    "if ($7 != \"-\") g = g \"truenas_zpool_fragmentation_ratio\" p \" \" ($7 + 0) / 100 \"\\n\" }",
    "END { ORS = \"\"; print s a f h c g }",
  ])
  nas_zpool_command = join(" ", [
    "zpool list -Hp -o name,size,alloc,free,health,capacity,fragmentation > ${local.nas_zpool_prom_stage}.in &&",
    "awk '${local.nas_zpool_awk}' ${local.nas_zpool_prom_stage}.in > ${local.nas_zpool_prom_stage} &&",
    "mv ${local.nas_zpool_prom_stage} ${local.nas_zpool_prom_file}",
  ])
}

resource "truenas_dataset" "nas_exporters" {
  pool       = "zippy"
  name       = "nas-exporters"
  share_type = "APPS"
}

resource "truenas_app" "nas_exporters" {
  # Never rename: app_name forces a replace.
  app_name       = "nas-exporters"
  custom_compose = yamlencode(local.nas_exporters_compose)

  lifecycle {
    precondition {
      condition = (
        can(cidrhost("${local.nas_app_address}/32", 0)) &&
        !strcontains(coalesce(local.nas_app_address, ":"), ":")
      )
      error_message = "nas.rtrox.io has no valid IPv4 app_address in inventory/hosts.yaml."
    }
  }

  depends_on = [truenas_dataset.nas_exporters]
}

# Pool metrics every 5 minutes, as root (zpool list needs it), output hidden
# (nothing prints on success; errors still reach TrueNAS's cron error mail).
resource "truenas_cronjob" "nas_zpool_metrics" {
  description     = "Write zpool metrics for node-exporter's textfile collector"
  command         = local.nas_zpool_command
  user            = "root"
  enabled         = true
  # stdout = true hides it (TrueNAS's "Hide Standard Output"); stderr stays
  # unhidden so a failing zpool or awk still mails.
  stdout          = true
  stderr          = false
  schedule_minute = "*/5"
  # The provider doesn't document defaults for the rest: set them all.
  schedule_hour  = "*"
  schedule_dom   = "*"
  schedule_month = "*"
  schedule_dow   = "*"

  depends_on = [truenas_dataset.nas_exporters]
}

# metrics.nas.rtrox.io -> the NAS's apps address, for the two scrapes. A name
# of its own rather than kopia.nas.rtrox.io, so Kopia's name keeps meaning
# Kopia. DNS-only; from inventory, as kopia.tf's record.
resource "cloudflare_dns_record" "nas_metrics" {
  zone_id = local.zone_id
  name    = local.nas_metrics_hostname
  type    = "A"
  content = local.nas_app_address
  comment = "Prometheus exporters (smartctl, node) on the NAS"
  proxied = false
  ttl     = 1

  lifecycle {
    precondition {
      condition = (
        can(cidrhost("${local.nas_app_address}/32", 0)) &&
        !strcontains(coalesce(local.nas_app_address, ":"), ":")
      )
      error_message = "nas.rtrox.io has no valid IPv4 app_address in inventory/hosts.yaml."
    }
  }
}
