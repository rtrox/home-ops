# Off-site copy of mini's CNPG backups (source: the Garage bucket), written by
# the nightly database/cnpg-offsite job with `rclone copy`: the job never hides
# or deletes anything. The lifecycle rule ages files out instead: each is
# hidden 30 days after upload and deleted 30 days after that. Barman keeps 14
# days at the source with a daily base backup, so B2 holds about a 30-day
# window, every base backup in it with the WAL it needs. (Until 2026-11-30 the
# job ran `rclone sync` from MinIO, since removed; it copies from Garage now.
# The MinIO-era backups still here leave by this rule, by ~2026-12-30.)
#
# B2 lists only visible files, so anything still in Garage after 30 days
# (timeline .history files, which Barman never prunes, or the last backup if
# base backups stop) is hidden, then re-uploaded by the next 02:00 UTC run;
# for up to a day B2 lacks it. If Garage or the job is lost instead, every
# file here counts down: hidden at 30 days, deleted at 60. Restoring from B2
# after losing the source: first remove days_from_uploading_to_hiding (laptop
# apply), or restore hidden files from their versions.
#
# Object Lock (governance, 45 days): neither key nor the lifecycle rule can
# remove a version within 45 days of upload. The writer key (no deleteFiles)
# can still hide files, so a stolen key still causes loss: each hidden version
# goes at the later of 30 days after hiding and 45 days after upload.
# Everything survives at least 30 days after a compromise. Hidden files go at
# 60 days, past the lock, so the lock costs no extra storage. The job's guard
# fails a run whose own count drops by over 20%; the count also falls between
# runs, by design, as this rule hides files.
module "cnpg_offsite_store" {
  source = "../../../modules/object-store"

  name = "k8s-mini-rtrox-io-cnpg-offsite"

  file_lock = {
    default_retention = {
      mode     = "governance"
      duration = 45
      unit     = "days"
    }
  }

  lifecycle_rules = [
    {
      file_name_prefix                                       = ""
      days_from_uploading_to_hiding                          = 30
      days_from_hiding_to_deleting                           = 30
      days_from_starting_to_canceling_unfinished_large_files = 7
    },
  ]

  keys = {
    # The nightly job's: list, read and write, never delete.
    "k8s-mini-rtrox-io-cnpg-offsite" = { capabilities = ["listBuckets", "listFiles", "readFiles", "writeFiles"] }
    # Read-only, for restores: nothing in home-ops reads it day to day. A
    # Cluster restoring from the off-site copy (disaster recovery, or a restore
    # test) gets this one, so it can't write to or hide anything there. Kept on
    # purpose; don't remove it as unused.
    "k8s-mini-rtrox-io-cnpg-offsite-restore" = { capabilities = ["listBuckets", "listFiles", "readFiles"] }
  }
}

# Read by cluster-apps/mini/database/cnpg-offsite (ExternalSecret cnpg-offsite).
resource "doppler_secret" "cnpg_offsite_bucket" {
  provider = doppler.k8s_at_home_min

  project = "k8s-at-home"
  config  = "min"
  name    = "CNPG_OFFSITE_BACKBLAZE_BUCKET"
  value = jsonencode({
    application_key_id = module.cnpg_offsite_store.keys["k8s-mini-rtrox-io-cnpg-offsite"].application_key_id
    application_key    = module.cnpg_offsite_store.keys["k8s-mini-rtrox-io-cnpg-offsite"].application_key
    endpoint           = module.cnpg_offsite_store.bucket.endpoint
    bucket             = module.cnpg_offsite_store.bucket.name
  })
}

# Nothing in the cluster reads this one; it's there for a restore, by hand.
resource "doppler_secret" "cnpg_offsite_restore_bucket" {
  provider = doppler.k8s_at_home_min

  project = "k8s-at-home"
  config  = "min"
  name    = "CNPG_OFFSITE_RESTORE_BACKBLAZE_BUCKET"
  value = jsonencode({
    application_key_id = module.cnpg_offsite_store.keys["k8s-mini-rtrox-io-cnpg-offsite-restore"].application_key_id
    application_key    = module.cnpg_offsite_store.keys["k8s-mini-rtrox-io-cnpg-offsite-restore"].application_key
    endpoint           = module.cnpg_offsite_store.bucket.endpoint
    bucket             = module.cnpg_offsite_store.bucket.name
  })
}
