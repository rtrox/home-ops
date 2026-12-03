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
# The job's key has no deleteFiles (rclone's b2 backend hides rather than
# deletes unless --b2-hard-delete). A stolen job key can still hide every file;
# that is recoverable for 30 days from the versions.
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

  keys = {
    # The nightly job's: list, read and write, never delete.
    "nas-rtrox-io-kopia-offsite" = { capabilities = ["listBuckets", "listFiles", "readFiles", "writeFiles"] }
    # Read-only, for restores: nothing reads it day to day. Kept on purpose;
    # don't remove it as unused.
    "nas-rtrox-io-kopia-offsite-restore" = { capabilities = ["listBuckets", "listFiles", "readFiles"] }
  }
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
# kopia-offsite, through the doppler-ci store): the Garage source and the B2 destination, in one key since
# the ESO Doppler provider ignores remoteRef.property. In min-ci, not min: CI
# plans and applies this stack and holds no write token for min.
resource "doppler_secret" "kopia_offsite" {
  provider = doppler.k8s_at_home_min_ci

  lifecycle {
    # The provider only knows a key's secret from its create (or an import
    # with the secret): never write an empty key over a live secret.
    precondition {
      condition = (
        try(length(garage_key.kopia_offsite.access_key_id), 0) > 0 &&
        try(length(garage_key.kopia_offsite.secret_access_key), 0) > 0 &&
        try(length(module.kopia_offsite_store.keys["nas-rtrox-io-kopia-offsite"].application_key_id), 0) > 0 &&
        try(length(module.kopia_offsite_store.keys["nas-rtrox-io-kopia-offsite"].application_key), 0) > 0
      )
      error_message = "The Garage or B2 key for KOPIA_OFFSITE has no ID or secret in state; don't write it to Doppler."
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
      application_key_id = module.kopia_offsite_store.keys["nas-rtrox-io-kopia-offsite"].application_key_id
      application_key    = module.kopia_offsite_store.keys["nas-rtrox-io-kopia-offsite"].application_key
      bucket             = module.kopia_offsite_store.bucket.name
    }
  })

  depends_on = [garage_bucket_key.kopia_offsite]
}

# Nothing reads this one day to day; it's there for a restore, by hand.
resource "doppler_secret" "kopia_offsite_restore_bucket" {
  provider = doppler.hosts_at_home_prd

  project = "hosts-at-home"
  config  = "prd"
  name    = "KOPIA_OFFSITE_RESTORE_BACKBLAZE_BUCKET"
  value = jsonencode({
    application_key_id = module.kopia_offsite_store.keys["nas-rtrox-io-kopia-offsite-restore"].application_key_id
    application_key    = module.kopia_offsite_store.keys["nas-rtrox-io-kopia-offsite-restore"].application_key
    endpoint           = module.kopia_offsite_store.bucket.endpoint
    bucket             = module.kopia_offsite_store.bucket.name
  })
}
