# CI's credentials for the proxmox stack (terraform/stacks/proxmox), moving to
# ci-apply. Foundation mints them; the stack and CI only read them.
#
# - CLOUDFLARE_PROXMOX_TOKEN: the stack's own Cloudflare token, narrowed to what
#   it uses: the rtrox.io zone lookup (Zone Read) and its DNS records (DNS
#   Write). Zone-scoped, no account permission, and no API Tokens permission,
#   so it can't mint others. The real token is in tf-at-home/prd (laptop runs)
#   and ci-apply; ci holds the shared read-only CI token (ci_readonly.tf), which
#   covers a plan's reads (Zone Read, DNS Read).
# - DOPPLER_HOSTS_TOKEN (tf-at-home/ci-apply): a read-only service token for
#   hosts-at-home/ci-apply, where Ansible writes the Proxmox API token CI's
#   applies use. Named as .github/workflows/terraform-apply.yaml's header and
#   tf_read_credentials expect.
locals {
  proxmox_token_permissions = ["Zone Read", "DNS Write"]
}

# Reissued every 90 days; each token expires 180 days after issue.
resource "time_rotating" "proxmox_token" {
  rotation_days = 90
}

resource "cloudflare_api_token" "proxmox" {
  name       = "home-ops-proxmox-${formatdate("YYYY-MM-DD", time_rotating.proxmox_token.id)}"
  status     = "active"
  expires_on = timeadd(time_rotating.proxmox_token.id, "4320h")

  policies = [{
    # rtrox.io only.
    effect            = "allow"
    permission_groups = [for name in local.proxmox_token_permissions : { id = local.permission_group_ids[name] }]
    resources         = jsonencode({ "com.cloudflare.api.account.zone.${data.cloudflare_zone.rtrox_io.zone_id}" = "*" })
  }]

  lifecycle {
    # As mini's token (mini_token.tf): a new period replaces the token, and
    # Doppler has the new one before the old one is deleted.
    replace_triggered_by  = [time_rotating.proxmox_token]
    create_before_destroy = true
    precondition {
      condition     = alltrue([for name in local.proxmox_token_permissions : local.permission_group_ids[name] != null])
      error_message = "A Cloudflare permission group was not found by name; Cloudflare may have renamed it."
    }
    precondition {
      condition     = can(regex("^[0-9a-f]{32}$", data.cloudflare_zone.rtrox_io.zone_id))
      error_message = "The rtrox.io zone lookup returned no zone ID."
    }
  }
}

check "proxmox_token_expiry" {
  assert {
    condition     = timecmp(plantimestamp(), timeadd(cloudflare_api_token.proxmox.expires_on, "-720h")) < 0
    error_message = "The proxmox stack's Cloudflare token expires within 30 days (${cloudflare_api_token.proxmox.expires_on}). Apply the foundation stack to reissue it, or that stack's plans and applies fail."
  }
}

# The proxmox stack reads this key (provider_keys in its stack.tm.hcl): the
# laptop from prd, CI's applies from ci-apply. CI's plans read the same key from
# ci (ci_readonly.tf).
resource "doppler_secret" "proxmox_token_prd" {
  project = "tf-at-home"
  config  = "prd"
  name    = "CLOUDFLARE_PROXMOX_TOKEN"
  value   = cloudflare_api_token.proxmox.value
}

resource "doppler_secret" "proxmox_token_ci_apply" {
  project = "tf-at-home"
  config  = doppler_config.this["tf-at-home/ci-apply"].name
  name    = "CLOUDFLARE_PROXMOX_TOKEN"
  value   = cloudflare_api_token.proxmox.value
}

# Read-only: the apply job only reads the Proxmox API token. A new token is
# created before the old one is revoked.
resource "doppler_service_token" "hosts_apply_read" {
  project = local.doppler_config_ref["hosts-at-home/ci-apply"].project
  config  = local.doppler_config_ref["hosts-at-home/ci-apply"].name
  name    = "ci-apply-read"
  access  = "read"

  lifecycle {
    create_before_destroy = true
  }
}

resource "doppler_secret" "ci_apply_hosts_ci_apply_token" {
  project = "tf-at-home"
  config  = doppler_config.this["tf-at-home/ci-apply"].name
  name    = "DOPPLER_HOSTS_TOKEN"
  value   = doppler_service_token.hosts_apply_read.key
}
