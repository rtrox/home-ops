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
# The keys (the job's writer and a read-only restore key) and their Doppler
# secrets, CNPG_OFFSITE_BACKBLAZE_BUCKET and
# CNPG_OFFSITE_RESTORE_BACKBLAZE_BUCKET, are foundation's (b2_keys.tf) since
# Dec 2026: no stack CI applies creates B2 keys.
#
# Object Lock (compliance, 45 days; governance until Dec 2026): no key, the
# account key included, and not the lifecycle rule, can remove a version
# within 45 days of upload. The writer key (no deleteFiles) can still hide
# files, so a stolen key still causes loss: each hidden version goes at the
# later of 30 days after hiding and 45 days after upload. Everything survives
# at least 30 days after a compromise. Hidden files go at 60 days, past the
# lock, so the lock costs no extra storage. Files uploaded while the mode was
# governance keep their governance retention until it runs out (45 days); the
# mode change applies to new uploads. The job's guard fails a run whose own
# count drops by over 20%; the count also falls between runs, by design, as
# this rule hides files.
module "cnpg_offsite_store" {
  source = "../../../modules/object-store"

  name = "k8s-mini-rtrox-io-cnpg-offsite"

  file_lock = {
    default_retention = {
      mode     = "compliance"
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
}

# The keys this stack made until Dec 2026, replaced by foundation's:
# forgotten, not destroyed. The owner deletes `k8s-mini-rtrox-io-cnpg-offsite`
# and `k8s-mini-rtrox-io-cnpg-offsite-restore` in the B2 web UI once the job
# runs on the new key. Moved to root addresses first, since a removed block
# can't name a module's resource instance (volsync.tf).
moved {
  from = module.cnpg_offsite_store.b2_application_key.this["k8s-mini-rtrox-io-cnpg-offsite"]
  to   = b2_application_key.forget_cnpg_offsite
}

moved {
  from = module.cnpg_offsite_store.b2_application_key.this["k8s-mini-rtrox-io-cnpg-offsite-restore"]
  to   = b2_application_key.forget_cnpg_offsite_restore
}

removed {
  from = b2_application_key.forget_cnpg_offsite

  lifecycle {
    destroy = false
  }
}

removed {
  from = b2_application_key.forget_cnpg_offsite_restore

  lifecycle {
    destroy = false
  }
}

# CNPG_OFFSITE_BACKBLAZE_BUCKET and CNPG_OFFSITE_RESTORE_BACKBLAZE_BUCKET are
# foundation's now (b2_keys.tf).
removed {
  from = doppler_secret.cnpg_offsite_bucket

  lifecycle {
    destroy = false
  }
}

removed {
  from = doppler_secret.cnpg_offsite_restore_bucket

  lifecycle {
    destroy = false
  }
}
