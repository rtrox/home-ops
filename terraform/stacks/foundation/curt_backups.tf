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
