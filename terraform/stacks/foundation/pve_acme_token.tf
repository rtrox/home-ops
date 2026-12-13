# Cloudflare API token for Proxmox's ACME DNS-01 plugin (the proxmox stack,
# acme.tf), scoped to the rtrox.io zone only. acme.sh's dns_cf, given just
# CF_Token, looks the zone up (Zone Read) and then writes the _acme-challenge
# TXT record (DNS Write). Moved here from the proxmox stack, which minted it
# itself: no stack that applies from CI holds a token that can create tokens.
#
# The proxmox stack reads CLOUDFLARE_PVE_ACME_TOKEN as the sensitive variable
# pve_acme_cloudflare_token (its stack.tm.hcl `secret_vars`) and passes it to
# the plugin. The real token is in tf-at-home prd (the laptop) and ci-apply
# (CI's applies). ci, which PR plan jobs read, holds a fixed placeholder, not
# the token: CI's plans skip the plugin (proxmox's ci-plan-exclude.txt, since
# reading it needs Sys.Modify), so the variable only has to resolve.
#
# Lifetime: a foundation apply after the 90-day rotation date reissues the
# token (each expires 90 days after its reissue was due, so 180 days at most).
# - The reissue deletes the old token in the same apply (create_before_destroy
#   only orders it), while the plugin on pve still holds the old one. So apply
#   the proxmox stack right after any foundation apply that replaces
#   cloudflare_api_token.pve_acme, or the next renewal fails. Nothing else
#   catches it: CI's plans and drift skip the plugin (ci-plan-exclude.txt).
#   Proxmox renews about every 60 days (90-day certificates, renewed 30 days
#   out), so a missed proxmox apply costs failed renewals with up to a month
#   of certificate left to fix it.
# - If foundation isn't applied, the token outlives its rotation date by 90
#   days, which bounds how long a leaked copy (pve's
#   /etc/pve/priv/acme/plugins.cfg, the proxmox stack's encrypted state) stays
#   useful.
# The check below warns in any plan once the live token is within 30 days of
# expiry.
locals {
  pve_acme_token_permissions = ["Zone Read", "DNS Write"]

  # tf-at-home configs holding CLOUDFLARE_PVE_ACME_TOKEN, with the value each
  # gets: the real token where the proxmox stack applies, a placeholder where
  # it only plans.
  pve_acme_token_configs = {
    "prd"      = { config = "prd", real = true }
    "ci-apply" = { config = "ci-apply", real = true }
    "ci"       = { config = "ci", real = false }
  }
}

resource "time_rotating" "pve_acme_token" {
  rotation_days = 90
}

resource "cloudflare_api_token" "pve_acme" {
  name       = "pve-acme-dns01-${formatdate("YYYY-MM-DD", time_rotating.pve_acme_token.rfc3339)}"
  status     = "active"
  expires_on = timeadd(time_rotating.pve_acme_token.rotation_rfc3339, "2160h") # rotation + 90 days

  policies = [{
    effect            = "allow"
    permission_groups = [for name in local.pve_acme_token_permissions : { id = local.permission_group_ids[name] }]
    resources         = jsonencode({ "com.cloudflare.api.account.zone.${data.cloudflare_zone.rtrox_io.zone_id}" = "*" })
  }]

  lifecycle {
    # expires_on alone updates in place and keeps the old secret, so a new
    # rotation period replaces the token outright. The new token exists, and
    # Doppler has it, before the old one is deleted.
    replace_triggered_by  = [time_rotating.pve_acme_token]
    create_before_destroy = true

    precondition {
      condition     = alltrue([for name in local.pve_acme_token_permissions : local.permission_group_ids[name] != null])
      error_message = "A Cloudflare permission group in local.pve_acme_token_permissions was not found by name; Cloudflare may have renamed it."
    }
    precondition {
      # Never issue a token that isn't pinned to a zone.
      condition     = can(regex("^[0-9a-f]{32}$", data.cloudflare_zone.rtrox_io.zone_id))
      error_message = "The rtrox.io zone lookup returned no zone ID."
    }
  }
}

check "pve_acme_token_expiry" {
  assert {
    condition     = timecmp(plantimestamp(), timeadd(cloudflare_api_token.pve_acme.expires_on, "-720h")) < 0
    error_message = "The Proxmox ACME Cloudflare token expires within 30 days (${cloudflare_api_token.pve_acme.expires_on}). Apply the foundation stack to reissue it, then the proxmox stack, or the next certificate renewal fails."
  }
}

# The proxmox stack reads this key (secret_vars in its stack.tm.hcl).
resource "doppler_secret" "pve_acme_token" {
  for_each = local.pve_acme_token_configs

  project = "tf-at-home"
  config  = each.value.config
  name    = "CLOUDFLARE_PVE_ACME_TOKEN"
  value   = each.value.real ? cloudflare_api_token.pve_acme.value : "not-the-real-token-ci-plans-skip-the-acme-plugin"
}
