# Garage v2 (S3 storage; replaced MinIO in migration phase 4), a TrueNAS custom app on the main
# NAS: one node, replication factor 1 (migration P4-1). Buckets and keys are
# garage-store modules (kopia.tf here, mini's in clusters/mini), and the
# cluster layout isn't Terraform's: `server
# --single-node` lays the node out itself (the garagehq provider's
# `garage_node` fails on v2.6.0).
#
# Consumers use HTTPS through the ingress app (nas_ingress.tf):
# https://s3.nas.rtrox.io and https://garage-admin.nas.rtrox.io (the garagehq
# provider), reaching this app over its compose network (ix-garage_default);
# the Kopia server joins that network directly. S3 (3900) and the admin API
# (3903, and /metrics) aren't published on the host since #2404 phase 3.
# RPC (3901) stays inside the container.
#
# Two datasets, both prevent_destroy: the data on rusty (the HDD pool), the
# metadata (an LMDB database, which wants fast storage) on zippy (the SSD
# pool). TrueNAS deletes an app's ixVolumes with the app, hence datasets of
# our own. The app mounts them as bind mounts, so removing
# the app never removes data (remove_ix_volumes stays at its default, false).
#
# **A plan that destroys or replaces truenas_dataset.garage_* is a mistake:**
# a change of `pool` or `name` is a replace, which prevent_destroy refuses.
#
# Secrets: the RPC secret (32 bytes, hex) and the metrics token are generated
# here, passed as environment variables (garage.toml has none) and written to
# Doppler hosts-at-home/prd. There is no admin token in the config: the admin
# API's tokens are made by hand with `garage admin-token create` (README.md),
# so the full one is never in this state, the compose or a Doppler config CI
# reads. The RPC secret and metrics token are in the compose, so also in this
# stack's state (encrypted; CI can read it, see README.md).
#
# Updating the compose is an in-place update (custom_compose). app_name,
# catalog_app, train and version force a replace; only app_name is set, so
# never rename the app.
# Plan after any Garage upgrade (a new image digest here), see README.md.

resource "truenas_dataset" "garage_data" {
  pool        = "rusty"
  name        = "garage"
  share_type  = "APPS"
  record_size = "1M" # objects are large; fewer, bigger records

  lifecycle {
    prevent_destroy = true
  }
}

resource "truenas_dataset" "garage_meta" {
  pool        = "zippy"
  name        = "garage-meta"
  share_type  = "APPS"
  record_size = "16K" # small records suit an LMDB database

  lifecycle {
    prevent_destroy = true
  }
}

# RPC secret: 32 bytes as 64 hex characters, what Garage requires.
# random_bytes, not random_id: random_id's attributes aren't sensitive, and its
# id (the secret in base64) is printed in plan and apply progress lines.
resource "random_bytes" "garage_rpc_secret" {
  length = 32
}

# No symbols in the tokens: Compose would treat a `$` as interpolation.

resource "random_password" "garage_metrics_token" {
  length  = 48
  special = false
}

locals {
  # renovate: datasource=docker
  garage_image = "dxflrs/garage:v2.6.0@sha256:4b5a318fc9fe2fbec5d3af590eeafe05d83492e6411266fa0b9e215c20264013"

  # No secrets: the RPC secret and the metrics token come from the environment.
  garage_toml = <<-EOT
    metadata_dir = "/var/lib/garage/meta"
    data_dir = "/var/lib/garage/data"
    db_engine = "lmdb"
    # One copy and no other node to repair from: fsync both, and snapshot the
    # metadata (Garage recommends it for LMDB; snapshots go in metadata_dir).
    metadata_fsync = true
    data_fsync = true
    metadata_auto_snapshot_interval = "6h"

    replication_factor = 1

    rpc_bind_addr = "[::]:3901"
    rpc_public_addr = "127.0.0.1:3901"

    [s3_api]
    s3_region = "garage"
    api_bind_addr = "[::]:3900"

    [admin]
    api_bind_addr = "[::]:3903"
  EOT

  garage_compose = {
    services = {
      garage = {
        image   = local.garage_image
        command = ["/garage", "server", "--single-node"]
        # The apps user, which the APPS dataset preset gives access to.
        user    = "568:568"
        restart = "unless-stopped"
        environment = {
          GARAGE_RPC_SECRET    = random_bytes.garage_rpc_secret.hex
          GARAGE_METRICS_TOKEN = sensitive(random_password.garage_metrics_token.result)
        }
        # Nothing published (#2404 phase 3): S3 and the admin API are reached
        # over HTTPS through the ingress app, or on this app's compose network
        # (ix-garage_default) by the ingress and the Kopia server.
        volumes = [
          "${truenas_dataset.garage_meta.mount_point}:/var/lib/garage/meta",
          "${truenas_dataset.garage_data.mount_point}:/var/lib/garage/data",
        ]
        configs = [
          { source = "garage_toml", target = "/etc/garage.toml" },
        ]
      }
    }
    configs = {
      garage_toml = { content = local.garage_toml }
    }
  }
}

resource "truenas_app" "garage" {
  app_name       = "garage"
  custom_compose = yamlencode(local.garage_compose)

  # Provider 3.1.0+ enforces timeouts (20 minutes by default); a slow image
  # pull on a deploy or update shouldn't fail the apply.
  timeouts {
    create = "30m"
    update = "30m"
  }

  depends_on = [
    truenas_dataset.garage_data,
    truenas_dataset.garage_meta,
  ]
}

# The S3 endpoint's name: s3.nas.rtrox.io -> the NAS's apps address
# (inventory app_address, so the NAS's move back to the house is an inventory
# edit, as in records.tf), where the ingress app (nas_ingress.tf) serves
# https://s3.nas.rtrox.io. Garage publishes no ports of its own.
resource "cloudflare_dns_record" "garage_s3" {
  zone_id = local.zone_id
  name    = local.nas_ingress_garage_s3_hostname
  type    = "A"
  content = local.nas_app_address
  comment = "Garage S3 API on the NAS"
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

resource "doppler_secret" "garage_rpc_secret" {
  provider = doppler.hosts_at_home_prd

  project = "hosts-at-home"
  config  = "prd"
  name    = "GARAGE_RPC_SECRET"
  value   = random_bytes.garage_rpc_secret.hex
}

resource "doppler_secret" "garage_metrics_token" {
  provider = doppler.hosts_at_home_prd

  project = "hosts-at-home"
  config  = "prd"
  name    = "GARAGE_METRICS_TOKEN"
  value   = random_password.garage_metrics_token.result
}
