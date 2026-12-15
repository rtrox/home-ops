# Every check is created fresh (no imports): the ping URLs of the oldest hand-made
# ones leaked in Nov 2026 and healthchecks.io can't regenerate a ping URL. Slugs are
# left unset (healthchecks.io derives them from the name), so they don't clash
# with the old checks' while both exist.
#
# A cron check sets schedule (+ timezone); a simple one sets timeout. Both in
# seconds, grace included. Add a check here, then to the Doppler secret in
# doppler.tf (README, "Adding a check").
locals {
  checks = {
    # Alertmanager's always-firing Watchdog (the dead-man's switch).
    watchdog = {
      name    = "watchdog"
      desc    = "Alertmanager Watchdog, routed by the healthchecks-watchdog receiver; alerts if the pings stop"
      tags    = ["mini", "alertmanager"]
      timeout = 300
      grace   = 300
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
      grace   = 10800
    }
    # The ZTNet droplet's nightly backup (the Ansible role pings it).
    ztnet-backup = {
      name     = "ztnet-backup"
      desc     = "ZTNet droplet: nightly backup job"
      tags     = ["ztnet", "backup"]
      schedule = "0 10 * * *"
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
  timezone = try(each.value.schedule, null) == null ? null : "UTC"
  grace    = each.value.grace
}
