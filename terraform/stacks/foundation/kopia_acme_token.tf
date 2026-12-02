# The Cloudflare token Kopia's Traefik (terraform/stacks/truenas, kopia.tf)
# uses for its ACME DNS-01 challenge on kopia.nas.rtrox.io, limited to
# rtrox.io: Zone Read finds the zone, DNS Write adds and removes the
# _acme-challenge TXT record. Made here, not in the truenas stack, for the same
# reason as the TrueNAS ACME tokens (truenas_acme_tokens.tf): no stack that
# applies from CI holds a token that can create tokens.
#
# Unlike those, this value reaches its consumer through Terraform: the truenas
# stack reads CLOUDFLARE_KOPIA_ACME_TOKEN as the sensitive variable
# kopia_acme_cloudflare_token (its stack.tm.hcl `secret_vars`) and puts it in
# the Kopia app's compose. So it's written where that stack's runs read
# tf-at-home: prd (the laptop), ci-apply (CI's applies) and ci (CI's plans and
# drift checks), like CLOUDFLARE_TRUENAS_TOKEN (truenas_token.tf,
# truenas_ci.tf).
#
# ci holds the real token, not a read-only stand-in as CLOUDFLARE_TRUENAS_TOKEN
# does: the value is part of the compose, so a different value in ci would
# show the app changing in every PR plan and in every drift check. That
# exposes nothing new: the compose, token included, is in the truenas state,
# which CI's plan jobs decrypt, and the same permissions already sit in
# hosts-at-home/prd (TRUENAS_CLOUDFLARE_TOKEN), which they read. A known gap,
# accepted (truenas README, "In CI").
#
# The Doppler writes go through the default provider (the owner's token), as
# with every other Doppler write here (doppler.tf).
#
# No expiry and no scheduled reissue, like the TrueNAS ACME tokens: Traefik
# only uses it at a renewal, so an expiry would surface weeks later as a failed
# renewal, not at the next apply.
#
# Rotating it, rarely, never with `-replace`: create_before_destroy makes the
# new token first, but this apply deletes the old one while Traefik still has
# it, until the truenas stack is applied. Instead:
#   1. add a second entry to kopia_acme_tokens (a new key and name) and point
#      kopia_acme_token at it; apply (one token created, the three Doppler
#      secrets updated);
#   2. apply the truenas stack (terraform-apply's workflow_dispatch, or the
#      laptop): the compose update restarts Traefik with the new token. Check
#      its log for a clean start;
#   3. remove the old entry; apply (the old token deleted).
locals {
  kopia_acme_token_permissions = ["Zone Read", "DNS Write"]

  # Token key -> its name. More than one only mid-rotation.
  kopia_acme_tokens = {
    "kopia-1" = { name = "kopia-nas-rtrox-io-acme-dns01" }
  }

  # The token (a key above) written to Doppler.
  kopia_acme_token = "kopia-1"

  # tf-at-home configs holding CLOUDFLARE_KOPIA_ACME_TOKEN: every config the
  # truenas stack's runs read.
  kopia_acme_token_configs = {
    "prd"      = "prd"
    "ci"       = "ci"
    "ci-apply" = doppler_config.this["tf-at-home/ci-apply"].name
  }
}

resource "cloudflare_api_token" "kopia_acme" {
  for_each = local.kopia_acme_tokens

  name   = each.value.name
  status = "active"

  policies = [{
    effect            = "allow"
    permission_groups = [for name in local.kopia_acme_token_permissions : { id = local.permission_group_ids[name] }]
    resources         = jsonencode({ "com.cloudflare.api.account.zone.${data.cloudflare_zone.rtrox_io.zone_id}" = "*" })
  }]

  lifecycle {
    # Only for a replacement Terraform forces; rotate as above, not by -replace.
    create_before_destroy = true
    precondition {
      condition     = alltrue([for name in local.kopia_acme_token_permissions : local.permission_group_ids[name] != null])
      error_message = "A Cloudflare permission group was not found by name; Cloudflare may have renamed it."
    }
    precondition {
      condition     = can(regex("^[0-9a-f]{32}$", data.cloudflare_zone.rtrox_io.zone_id))
      error_message = "The rtrox.io zone lookup returned no zone ID."
    }
  }
}

# The truenas stack reads this key (secret_vars in its stack.tm.hcl).
resource "doppler_secret" "kopia_acme_token" {
  for_each = local.kopia_acme_token_configs

  project = "tf-at-home"
  config  = each.value
  name    = "CLOUDFLARE_KOPIA_ACME_TOKEN"
  value   = cloudflare_api_token.kopia_acme[local.kopia_acme_token].value
}
