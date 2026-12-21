# curt's nightly D1 backups. The curt admin Worker (github.com/rtrox/curt)
# exports its D1 database through D1's export REST API and writes
# d1/<date>.sql into the curt-backups bucket through a Worker binding
# (BACKUP_BUCKET), so writing to the bucket needs no token. The token below is
# only for the export call.

locals {
  curt_d1_export_permissions = ["D1 Write"]
}

# User-owned like curt_analytics, not a cloudflare_account_token: an account
# token stores its creator's email in state as a non-sensitive attribute, and
# foundation's credential isn't known to hold "Account API Tokens Write".
#
# D1 permissions are account-wide and can't be scoped to one database, so this
# token can read and write every D1 database in the account.
#
# Copied by hand into the admin Worker's D1_EXPORT_TOKEN secret, so, as
# curt_analytics, it has no expiry and doesn't rotate on its own; a
# replacement leaves the Worker on a dead token until it's copied again.
resource "cloudflare_api_token" "curt_d1_export" {
  name   = "curt-d1-export"
  status = "active"

  policies = [
    {
      # This account only.
      effect            = "allow"
      permission_groups = [for name in local.curt_d1_export_permissions : { id = local.permission_group_ids[name] }]
      resources         = jsonencode({ "com.cloudflare.api.account.${local.account_id}" = "*" })
    },
  ]

  lifecycle {
    create_before_destroy = true
    precondition {
      condition     = alltrue([for name in local.curt_d1_export_permissions : local.permission_group_ids[name] != null])
      error_message = "A Cloudflare permission group was not found by name; Cloudflare may have renamed it."
    }
  }
}

resource "doppler_secret" "curt_d1_export_token" {
  project = "tf-at-home"
  config  = "prd"
  name    = "CURT_D1_EXPORT_TOKEN"
  value   = cloudflare_api_token.curt_d1_export.value
}

# Both curt Workers, admin and redirect, build on Cloudflare Workers Builds
# (Git integration: every push to curt's main deploys them, and the admin
# build applies D1 migrations). Both builds run wrangler with this one token
# (owner's decision, 2026-12-18), so no Cloudflare-made "Workers Builds" token,
# which would carry R2, KV and Routes write, stays in use: delete any such
# token after switching the builds over. Permissions, trimmed to what that
# needs: Account Settings Read, Workers Scripts Write and D1 Write on the
# account, and User Details Read and Memberships Read on the owner's user
# (wrangler asks who the token is and which accounts it can reach). Left out
# on purpose: Workers R2 Storage Write (binding an existing bucket needs only
# Workers Scripts Write; R2 Write would add direct access to every bucket,
# tofu-state included), Workers KV Storage Write (curt's wrangler configs bind
# an existing namespace by id) and Workers Routes Write (curt's custom domains
# are in Terraform).
#
# Accepted risk (owner's decision, 2026-12-17): Workers Scripts Write lets a
# deployed Worker bind any R2 bucket, so read, overwrite and delete objects in
# every bucket: tofu-state (encrypted; copied nightly to versioned B2 with a
# 90-day compliance lock) and curt-backups (plaintext D1 dumps, no off-site
# copy). It can also replace or delete any Worker in the account and set its
# secrets, and D1 Write is account-wide. The token lives in Cloudflare's build
# system, which runs curt's code and dependencies.
#
# As curt_d1_export: user-owned, no expiry, no rotation (copied by hand into
# each Worker's Workers Builds settings), and no IP condition, since
# Cloudflare's build machines call the API.
locals {
  curt_builds_permissions = {
    account = ["Account Settings Read", "D1 Write", "Workers Scripts Write"]
    user    = ["User Details Read", "Memberships Read"]
  }
}

resource "cloudflare_api_token" "curt_builds" {
  name   = "curt-builds"
  status = "active"

  policies = [
    {
      # This account only.
      effect            = "allow"
      permission_groups = [for name in local.curt_builds_permissions.account : { id = local.permission_group_ids[name] }]
      resources         = jsonencode({ "com.cloudflare.api.account.${local.account_id}" = "*" })
    },
    {
      # User-scoped groups can't take an account resource: the owner's user ID
      # (ci_readonly.tf), not looked up, so no name or email lands in state.
      effect            = "allow"
      permission_groups = [for name in local.curt_builds_permissions.user : { id = local.permission_group_ids[name] }]
      resources         = jsonencode({ "com.cloudflare.api.user.${local.cloudflare_user_id}" = "*" })
    },
  ]

  lifecycle {
    create_before_destroy = true
    precondition {
      condition     = alltrue([for name in flatten(values(local.curt_builds_permissions)) : local.permission_group_ids[name] != null])
      error_message = "A Cloudflare permission group was not found by name; Cloudflare may have renamed it."
    }
    precondition {
      condition = alltrue([
        for g in data.cloudflare_api_token_permission_groups_list.all.result :
        contains(g.scopes, "com.cloudflare.api.account") if contains(local.curt_builds_permissions.account, g.name)
      ])
      error_message = "An account-scoped curt-builds permission group is no longer account-scoped; Cloudflare may have moved it."
    }
    precondition {
      condition = alltrue([
        for g in data.cloudflare_api_token_permission_groups_list.all.result :
        contains(g.scopes, "com.cloudflare.api.user") if contains(local.curt_builds_permissions.user, g.name)
      ])
      error_message = "A user-scoped curt-builds permission group is no longer user-scoped; Cloudflare may have moved it."
    }
    precondition {
      condition     = can(regex("^[0-9a-f]{32}$", local.cloudflare_user_id))
      error_message = "CLOUDFLARE_USER_ID is missing or not a 32-character hex ID."
    }
  }
}

resource "doppler_secret" "curt_builds_token" {
  project = "tf-at-home"
  config  = "prd"
  name    = "CURT_BUILDS_TOKEN"
  value   = cloudflare_api_token.curt_builds.value
}

# Created by hand (wrangler r2 bucket create), so it's imported. The first plan
# must show the import with no changes; if it shows any, match the attributes
# here to the bucket rather than apply.
import {
  to = cloudflare_r2_bucket.curt_backups
  id = "${local.account_id}/curt-backups/default"
}

resource "cloudflare_r2_bucket" "curt_backups" {
  account_id    = local.account_id
  name          = "curt-backups"
  jurisdiction  = "default"
  storage_class = "Standard"
  # location is left to the provider: wrangler created the bucket with
  # automatic placement.

  lifecycle {
    prevent_destroy = true
  }
}

# Owns the bucket's whole lifecycle configuration. The rule matches the one
# made by hand: R2's default multipart-abort rule (it would be deleted if
# left out of the list) and expire-copies (30 days). This resource has no
# import in provider 5.30.0, so the first apply writes the same two rules again.
resource "cloudflare_r2_bucket_lifecycle" "curt_backups" {
  account_id   = local.account_id
  bucket_name  = cloudflare_r2_bucket.curt_backups.name
  jurisdiction = cloudflare_r2_bucket.curt_backups.jurisdiction

  rules = [
    {
      id         = "Default Multipart Abort Rule"
      enabled    = true
      conditions = { prefix = "" }
      abort_multipart_uploads_transition = {
        condition = {
          type    = "Age"
          max_age = 604800 # 7 days
        }
      }
    },
    {
      id         = "expire-copies"
      enabled    = true
      conditions = { prefix = "d1/" }
      delete_objects_transition = {
        condition = {
          type    = "Age"
          max_age = 2592000 # 30 days
        }
      }
    },
  ]
}
