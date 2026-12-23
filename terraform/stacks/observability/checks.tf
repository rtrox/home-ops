# Every check is created fresh (no imports): the ping URLs of the oldest hand-made
# ones leaked in Nov 2026 and healthchecks.io can't regenerate a ping URL. Slugs are
# left unset: the provider generates them from the name, so they may duplicate
# the old checks' slugs while both exist. Harmless: consumers use the ping URL
# (it carries the check's UUID) and healthchecks.io allows duplicate slugs.
#
# A cron check sets schedule (UTC unless it sets timezone); a simple one sets
# timeout. Both in seconds, grace included. Add a check here, then to the Doppler secret in
# doppler.tf (README, "Adding a check").
locals {
  checks = {
    # Alertmanager's always-firing Watchdog (the dead-man's switch).
    watchdog = {
      name    = "watchdog"
      desc    = "Alertmanager Watchdog, routed by the healthchecks-watchdog receiver; alerts if the pings stop"
      tags    = ["mini", "alertmanager"]
      timeout = 300
      # 15 minutes of silence in all: rides out a router or ISP blip.
      grace = 600
    }
    cnpg-offsite = {
      name     = "cnpg-offsite"
      desc     = "database/cnpg-offsite: nightly copy of the CNPG Garage bucket to B2"
      tags     = ["mini", "backup"]
      schedule = "0 2 * * *"
      grace    = 10800
    }
    doppler-export = {
      name     = "doppler-export"
      desc     = "security/doppler-export: weekly encrypted export of every Doppler config"
      tags     = ["mini", "backup"]
      schedule = "0 3 * * 0"
      grace    = 7200
    }
    kopia-offsite = {
      name     = "kopia-offsite"
      desc     = "truenas kopia-offsite: nightly sync of the Kopia Garage bucket to B2"
      tags     = ["nas", "backup"]
      schedule = "0 11 * * *"
      grace    = 25200
    }
    tofu-state-copy = {
      name     = "tofu-state-copy"
      desc     = "tofu-state-copy: nightly copy of the R2 state bucket to B2"
      tags     = ["mini", "backup", "terraform"]
      schedule = "0 4 * * *"
      grace    = 7200
    }
    netbox-export = {
      name     = "netbox-export"
      desc     = "network/netbox-export: nightly NetBox dump and inventory export"
      tags     = ["mini", "backup", "netbox"]
      schedule = "30 9 * * *"
      grace    = 3600
    }
    netbox-discovery = {
      name    = "netbox-discovery"
      desc    = "network/netbox-discovery: nightly draft-device discovery"
      tags    = ["mini", "netbox"]
      timeout = 86400
      grace   = 7200
    }
    tofu-drift = {
      name    = "tofu-drift"
      desc    = "terraform-drift workflow: nightly plan of every stack; pings /fail on drift"
      tags    = ["ci", "terraform"]
      timeout = 86400
      # GitHub starts the scheduled run 4 to 21 hours late, so the gap between
      # two pings reached 30 hours in Dec 2026. 36 hours in all is a compromise:
      # a very late or skipped night can still alert.
      grace = 43200
    }
    # Armed only while an apply waits: terraform-apply pings /start when a stack
    # needs approval and success once its apply jobs are over, and
    # healthchecks.io alerts when that takes longer than the grace. Nothing
    # pings it between approvals, hence the longest period it allows (a year).
    tofu-apply-approval = {
      name    = "tofu-apply-approval"
      desc    = "terraform-apply workflow: a merged change has waited over 24 hours for approval in tofu-apply-gated"
      tags    = ["ci", "terraform"]
      timeout = 31536000
      grace   = 86400
    }
    # The ZTNet droplet's nightly backup (the Ansible role pings it).
    ztnet-backup = {
      name     = "ztnet-backup"
      desc     = "ZTNet droplet: nightly backup job"
      tags     = ["ztnet", "backup"]
      schedule = "0 10 * * *"
      grace    = 7200
    }
    # The Proxmox host's nightly vzdump job. Proxmox itself pings it through
    # its notification webhooks (ansible/roles/proxmox, notifications.yaml).
    # The job runs on the host's clock, so the schedule follows Pacific time.
    pve-backup = {
      name     = "pve-backup"
      desc     = "Proxmox host: nightly vzdump of every VM to the NAS; pings /fail if any VM fails"
      tags     = ["pve", "backup"]
      schedule = "0 21 * * *"
      timezone = "America/Los_Angeles"
      grace    = 7200
    }
    # The Proxmox host's backup of its own configuration (a systemd timer from
    # the proxmox Ansible role pings it).
    pve-host-backup = {
      name     = "pve-host-backup"
      desc     = "Proxmox host: nightly encrypted backup of its own configuration to B2"
      tags     = ["pve", "backup"]
      schedule = "0 9 * * *"
      grace    = 7200
    }
  }
}

resource "healthchecksio_check" "check" {
  for_each = local.checks

  name     = each.value.name
  desc     = each.value.desc
  tags     = each.value.tags
  channels = local.channels

  timeout  = try(each.value.timeout, null)
  schedule = try(each.value.schedule, null)
  timezone = try(each.value.schedule, null) == null ? null : try(each.value.timezone, "UTC")
  grace    = each.value.grace

  lifecycle {
    # A read-only API key returns no ping_url; without this an apply would
    # write empty URLs to Doppler.
    postcondition {
      condition     = startswith(self.ping_url, "https://hc-ping.com/")
      error_message = "healthchecks.io returned no ping URL (read-only API key?)."
    }
  }
}
