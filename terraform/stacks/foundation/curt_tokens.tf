# Cloudflare tokens for curt, the URL shortener on Workers (stacks/curt, and
# github.com/rtrox/curt).
#
# - curt:           the curt stack's own, like mini's (mini_token.tf): storage,
#                   Zone Read on curt's zones (the account lookup and attaching
#                   domains), and Workers Scripts Write, which attaching a
#                   domain needs. That last one
#                   can deploy Workers (see below). In tf-at-home/prd and,
#                   since Dec 2026 (owner's call), ci-apply for CI's applies;
#                   ci gets the read-only CI token.
# - curt_analytics: the admin Worker's, read-only. Copied by hand into a Worker
#                   secret, so it doesn't rotate on its own.
# - curt_grafana:   mini's Grafana's, read-only, the same permission as the
#                   Worker's but its own token so each can be revoked alone.
#                   Delivered to k8s-at-home/min, so it doesn't rotate on its own
#                   either: a reissue would leave Grafana on a dead token until
#                   its ExternalSecret refreshes.
# - curt_d1_export: the admin Worker's D1 export token (curt_backups.tf, with
#                   the curt-backups bucket it writes to).
#
# - curt_builds:    the Workers Builds token of both curt Workers, admin and
#                   redirect (curt_backups.tf).
#
# curt_builds exists for Workers Builds (owner's decision, 2026-12-17). The
# accepted risk: Workers Scripts Write lets a deployed Worker bind any R2
# bucket, so read, overwrite and delete objects in every bucket: tofu-state
# (encrypted; copied nightly to versioned B2 with a 90-day compliance lock) and
# curt-backups (plaintext D1 dumps, no off-site copy). It can also replace or
# delete any Worker in the account and set its secrets, and D1 Write is
# account-wide. The token lives in Cloudflare's build system, which runs curt's
# code and dependencies. R2, KV and Routes write are left out on purpose. No
# token goes to curt's GitHub repo.
locals {
  curt_token_permissions = {
    stack_zone = ["Zone Read"]
    stack      = ["D1 Write", "Workers KV Storage Write", "Workers Scripts Write"]
    analytics  = ["Account Analytics Read"]
  }

  # The zones curt has hostnames in (the curt stack's custom domains).
  curt_zones = toset(["rmt.dev", "trx.fm", "trxl.ink"])
}

data "cloudflare_zone" "curt" {
  for_each = local.curt_zones

  filter = {
    name = each.key
  }
}

# Reissued every 90 days; each token expires 180 days after issue.
resource "time_rotating" "curt_token" {
  rotation_days = 90
}

resource "cloudflare_api_token" "curt" {
  name       = "home-ops-curt-${formatdate("YYYY-MM-DD", time_rotating.curt_token.id)}"
  status     = "active"
  expires_on = timeadd(time_rotating.curt_token.id, "4320h")

  policies = [
    {
      # curt's zones only.
      effect            = "allow"
      permission_groups = [for name in local.curt_token_permissions.stack_zone : { id = local.permission_group_ids[name] }]
      resources         = jsonencode({ for z in data.cloudflare_zone.curt : "com.cloudflare.api.account.zone.${z.zone_id}" => "*" })
    },
    {
      # This account only.
      effect            = "allow"
      permission_groups = [for name in local.curt_token_permissions.stack : { id = local.permission_group_ids[name] }]
      resources         = jsonencode({ "com.cloudflare.api.account.${local.account_id}" = "*" })
    },
  ]

  lifecycle {
    # As mini's token (mini_token.tf): a new period replaces the token, and
    # Doppler has the new one before the old one is deleted.
    replace_triggered_by  = [time_rotating.curt_token]
    create_before_destroy = true
    precondition {
      condition     = alltrue([for name in flatten(values(local.curt_token_permissions)) : local.permission_group_ids[name] != null])
      error_message = "A Cloudflare permission group was not found by name; Cloudflare may have renamed it."
    }
    precondition {
      condition     = alltrue([for z in data.cloudflare_zone.curt : can(regex("^[0-9a-f]{32}$", z.zone_id))])
      error_message = "A curt zone lookup returned no zone ID."
    }
  }
}

check "curt_token_expiry" {
  assert {
    condition     = timecmp(plantimestamp(), timeadd(cloudflare_api_token.curt.expires_on, "-720h")) < 0
    error_message = "The curt stack's Cloudflare token expires within 30 days (${cloudflare_api_token.curt.expires_on}). Apply the foundation stack to reissue it, or that stack's plans and applies fail."
  }
}

# The curt stack reads this key (provider_keys in its stack.tm.hcl).
resource "doppler_secret" "curt_token_prd" {
  project = "tf-at-home"
  config  = "prd"
  name    = "CLOUDFLARE_CURT_TOKEN"
  value   = cloudflare_api_token.curt.value
}

# CI's copy, for applies (owner's call, Dec 2026: the curt stack applies from
# CI). Plans use the read-only token in ci (ci_readonly.tf).
resource "doppler_secret" "curt_token_ci_apply" {
  project = "tf-at-home"
  config  = doppler_config.this["tf-at-home/ci-apply"].name
  name    = "CLOUDFLARE_CURT_TOKEN"
  value   = cloudflare_api_token.curt.value
}

resource "cloudflare_api_token" "curt_analytics" {
  name   = "curt-analytics"
  status = "active"

  policies = [
    {
      # This account only.
      effect            = "allow"
      permission_groups = [for name in local.curt_token_permissions.analytics : { id = local.permission_group_ids[name] }]
      resources         = jsonencode({ "com.cloudflare.api.account.${local.account_id}" = "*" })
    },
  ]

  lifecycle {
    create_before_destroy = true
    precondition {
      condition     = alltrue([for name in local.curt_token_permissions.analytics : local.permission_group_ids[name] != null])
      error_message = "A Cloudflare permission group was not found by name; Cloudflare may have renamed it."
    }
  }
}

resource "doppler_secret" "curt_analytics_token" {
  project = "tf-at-home"
  config  = "prd"
  name    = "CURT_ANALYTICS_CLOUDFLARE_TOKEN"
  value   = cloudflare_api_token.curt_analytics.value
}

resource "cloudflare_api_token" "curt_grafana" {
  name   = "curt-grafana"
  status = "active"

  policies = [
    {
      # This account only.
      effect            = "allow"
      permission_groups = [for name in local.curt_token_permissions.analytics : { id = local.permission_group_ids[name] }]
      resources         = jsonencode({ "com.cloudflare.api.account.${local.account_id}" = "*" })
    },
  ]

  lifecycle {
    create_before_destroy = true
    precondition {
      condition     = alltrue([for name in local.curt_token_permissions.analytics : local.permission_group_ids[name] != null])
      error_message = "A Cloudflare permission group was not found by name; Cloudflare may have renamed it."
    }
  }
}

# Read by mini's Grafana (observability/grafana) through the default doppler
# ClusterSecretStore, for the curt-ae data source.
resource "doppler_secret" "curt_grafana_token" {
  project = "k8s-at-home"
  config  = "min"
  name    = "CURT_GRAFANA_AE_TOKEN"
  value   = cloudflare_api_token.curt_grafana.value
}
