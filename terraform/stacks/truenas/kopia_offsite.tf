# Off-site copy of the Kopia repository (Garage bucket `kopia`) to B2, written
# nightly by the cluster job terraform/kopia-offsite (cluster-apps/mini) with
# `rclone sync` of the raw objects: no repository password is involved.
#
# Sync, not copy: Kopia maintenance deletes unused pack files, and the copy
# should follow. Pack files stay live for years, so there is NO age-based hide
# rule here (unlike cnpg_offsite.tf, whose rule would hide live backups). The
# bucket is versioned instead: the lifecycle rule only removes a version 30
# days after it was hidden or overwritten, so anything a bad sync hides stays
# recoverable for 30 days. No Object Lock.
#
# The B2 keys (the job's, with no deleteFiles: rclone's b2 backend hides rather
# than deletes unless --b2-hard-delete; and a read-only restore key) are
# foundation's (b2_keys.tf) since Dec 2026, as is the restore key's Doppler
# secret: no stack CI applies creates B2 keys. A stolen job key can still hide
# every file; that is recoverable for 30 days from the versions.
module "kopia_offsite_store" {
  source = "../../modules/object-store"

  name = "nas-rtrox-io-kopia-offsite"

  lifecycle_rules = [
    {
      file_name_prefix                                       = ""
      days_from_hiding_to_deleting                           = 30
      days_from_starting_to_canceling_unfinished_large_files = 7
    },
  ]
}

# The keys this stack made until Dec 2026, replaced by foundation's:
# forgotten, not destroyed. The owner deletes `nas-rtrox-io-kopia-offsite` and
# `nas-rtrox-io-kopia-offsite-restore` in the B2 web UI once the job runs on
# the new key. A removed block can't name a module's resource instance, and
# the module's resource block still exists, so each instance moves to a root
# address first.
moved {
  from = module.kopia_offsite_store.b2_application_key.this["nas-rtrox-io-kopia-offsite"]
  to   = b2_application_key.forget_kopia_offsite
}

moved {
  from = module.kopia_offsite_store.b2_application_key.this["nas-rtrox-io-kopia-offsite-restore"]
  to   = b2_application_key.forget_kopia_offsite_restore
}

removed {
  from = b2_application_key.forget_kopia_offsite

  lifecycle {
    destroy = false
  }
}

removed {
  from = b2_application_key.forget_kopia_offsite_restore

  lifecycle {
    destroy = false
  }
}

# KOPIA_OFFSITE_RESTORE_BACKBLAZE_BUCKET (hosts-at-home/prd) is foundation's
# now (b2_keys.tf).
removed {
  from = doppler_secret.kopia_offsite_restore_bucket

  lifecycle {
    destroy = false
  }
}

# The job's B2 key, from foundation's KOPIA_OFFSITE_B2_KEY
# ({application_key_id, application_key}; the real key in tf-at-home prd, ci
# and ci-apply, since the plan compares KOPIA_OFFSITE's value, and min-ci,
# which CI's plan token reads, holds it anyway).
locals {
  kopia_offsite_b2_key = jsondecode(var.kopia_offsite_b2_key)
}

# The job's read-only source key on the repository bucket. garage-store only
# makes read-write keys, and the Kopia server's key stays the only writer. A
# destroyed Garage key's ID can't be re-imported (Garage keeps tombstones).
resource "garage_key" "kopia_offsite" {
  name = "kopia-offsite"
}

resource "garage_bucket_key" "kopia_offsite" {
  bucket_id     = module.garage_kopia.bucket.id
  access_key_id = garage_key.kopia_offsite.access_key_id
  read          = true
  write         = false
  owner         = false
}

# Read by cluster-apps/mini/terraform/kopia-offsite (ExternalSecret
# kopia-offsite, through the doppler-ci store): the Garage source and the B2
# destination, in one key since the ESO Doppler provider ignores
# remoteRef.property. In min-ci, not min: CI plans and applies this stack and
# holds no write token for min. Written here, not in foundation, because the
# Garage source key is this stack's; the B2 half comes from foundation.
resource "doppler_secret" "kopia_offsite" {
  provider = doppler.k8s_at_home_min_ci

  lifecycle {
    # The garage provider only knows a key's secret from its create (or an
    # import with the secret): never write an empty key over a live secret.
    # Likewise a missing or malformed KOPIA_OFFSITE_B2_KEY.
    precondition {
      condition = (
        try(length(garage_key.kopia_offsite.access_key_id), 0) > 0 &&
        try(length(garage_key.kopia_offsite.secret_access_key), 0) > 0 &&
        try(length(local.kopia_offsite_b2_key.application_key_id), 0) > 0 &&
        try(length(local.kopia_offsite_b2_key.application_key), 0) > 0
      )
      error_message = "The Garage key or KOPIA_OFFSITE_B2_KEY has no ID or secret; don't write it to Doppler."
    }
  }

  project = "k8s-at-home"
  config  = "min-ci"
  name    = "KOPIA_OFFSITE"
  value = jsonencode({
    src = {
      # The job runs in the cluster, so it reaches Garage through the NAS
      # ingress over HTTPS (#2404 phase 2), not Garage's plain :3900.
      endpoint           = "https://${local.nas_ingress_garage_s3_hostname}"
      region             = local.kopia_region
      bucket             = module.garage_kopia.bucket.name
      application_key_id = garage_key.kopia_offsite.access_key_id
      application_key    = garage_key.kopia_offsite.secret_access_key
    }
    dst = {
      application_key_id = local.kopia_offsite_b2_key.application_key_id
      application_key    = local.kopia_offsite_b2_key.application_key
      bucket             = module.kopia_offsite_store.bucket.name
    }
  })

  depends_on = [garage_bucket_key.kopia_offsite]
}
