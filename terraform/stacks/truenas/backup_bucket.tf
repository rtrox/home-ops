# The main TrueNAS's off-site copy: a TrueNAS Cloud Sync task (rclone,
# cloud_sync.tf) pushes to the bucket here.
#
# With Object Lock, so a leaked key can't destroy the copy and this stack's
# state can be readable by CI (phase 4, "truenas into CI"). Filled by a
# server-side copy from the old bucket, then Cloud Sync switched to it.
#
# The Cloud Sync key, and its copy in Doppler hosts-at-home/prd
# (TRUENAS_BACKUP_BUCKET), are foundation's (b2_keys.tf) since Dec 2026: no
# stack CI applies creates B2 keys. It can list, read and write (uploads and
# hides), never delete or bypass the lock, and is a legacy (v1 API) key:
# TrueNAS's rclone logs in with B2's v1 API, which refuses a v4
# bucket-limited key (1.67 on 25.04, still 1.70.2 on 25.10.8, checked
# 2026-12-03; rclone 1.73 is said to accept them).
#
# Object Lock (governance, 45 days), as the CNPG off-site bucket was: neither
# the key nor the lifecycle rule can remove a version within 45 days of
# upload. Cloud Sync's deletes become hides (its rclone doesn't hard-delete),
# which the key can do without deleteFiles; the lifecycle rule removes hidden
# versions 30 days later, once they're out of the lock. A stolen key can hide
# files, but every version stays recoverable for at least 30 days.
# Governance can be bypassed by a key with bypassGovernance (or one that can
# mint such a key); compliance is the follow-up (README.md), as the CNPG
# off-site bucket got in Dec 2026.
module "nas_backup_locked_bucket" {
  source = "../../modules/object-store"

  name = "nas-rtrox-io-truenas-backup-locked"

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
      days_from_hiding_to_deleting                           = 30
      days_from_starting_to_canceling_unfinished_large_files = 7
    },
  ]
}

# The key this stack made until Dec 2026, replaced by foundation's
# `nas-rtrox-io-truenas-backup-locked-2026-12`: forgotten, not destroyed. The
# owner deletes `nas-rtrox-io-truenas-backup-locked` in the B2 web UI once a
# Cloud Sync run on the new key has succeeded. Moved to a root address first,
# since a removed block can't name a module's resource instance.
moved {
  from = module.nas_backup_locked_bucket.b2_application_key.this["nas-rtrox-io-truenas-backup-locked"]
  to   = b2_application_key.forget_nas_backup_locked
}

removed {
  from = b2_application_key.forget_nas_backup_locked

  lifecycle {
    destroy = false
  }
}

# TRUENAS_BACKUP_BUCKET (hosts-at-home/prd) is foundation's now (b2_keys.tf).
removed {
  from = doppler_secret.nas_backup_bucket

  lifecycle {
    destroy = false
  }
}
