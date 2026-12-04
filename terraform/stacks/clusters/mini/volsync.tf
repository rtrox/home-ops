# Volsync's daily restic backups to B2 (cluster-apps/components/volsync,
# b2.yaml), one repository per app under <CLUSTER_NAME>/<app>.
#
# The key restic uses, and its Doppler secret VOLSYNC_BACKBLAZE_BUCKET, are
# foundation's (b2_keys.tf) since Dec 2026: no stack CI applies creates B2
# keys. That key has no deleteFiles, so restic's prune hides rather than
# deletes, and the mini/ rule below removes hidden versions.
#
# Object Lock (compliance, 30 days): no key, the account key included, can
# remove a version within 30 days of upload, and the lifecycle rules wait for
# it. The owner turned the lock on by hand in the B2 web UI (Dec 2026): the
# provider can only turn it on by replacing the bucket, which prevent_destroy
# refuses, so this config matches what's there. Compliance retention can't be
# shortened or lifted for files already uploaded, so think twice before
# raising the period.
module "volsync_store" {
  source = "../../../modules/object-store"

  name = "k8s-rtrox-io-volsync-store"

  # Mini's restic repositories live under mini/<app>. Everything else is
  # orphaned: Bitty's (bitty/) and Chongus's (chongus/) repositories, and an
  # older layout with no cluster prefix (object names starting with "/", last
  # written 2026-07-31). Those rules expire everything under their prefix:
  # hidden a day after upload, deleted a day later. Once they've emptied their
  # prefixes, remove those three rules.
  #
  # WARNING: a new cluster named bitty or chongus would back up to bitty/ or
  # chongus/, and these rules would silently expire its backups within two
  # days (32, with the lock). Remove the matching rule BEFORE that cluster's
  # first volsync run. Likewise, an empty CLUSTER_NAME in Doppler would make
  # Mini write to /<app>, which the "/" rule expires: don't change CLUSTER_NAME
  # while it exists.
  #
  # mini/ only gets delete-after-hiding: restic's prune "deletes" by hiding,
  # and without this B2 keeps every pruned chunk forever. Never give mini/ an
  # upload-to-hiding rule; it would expire live backups.
  #
  # Same rules as terraform-record had, sorted by prefix: B2 returns a
  # bucket's rules sorted by file_name_prefix (not in the order they were
  # set), and the plan compares them by position, so any other order shows
  # as an update that rewrites every rule. Keep this list sorted.
  lifecycle_rules = [
    { file_name_prefix = "/", days_from_uploading_to_hiding = 1, days_from_hiding_to_deleting = 1, days_from_starting_to_canceling_unfinished_large_files = 1 },
    { file_name_prefix = "bitty/", days_from_uploading_to_hiding = 1, days_from_hiding_to_deleting = 1, days_from_starting_to_canceling_unfinished_large_files = 1 },
    { file_name_prefix = "chongus/", days_from_uploading_to_hiding = 1, days_from_hiding_to_deleting = 1, days_from_starting_to_canceling_unfinished_large_files = 1 },
    { file_name_prefix = "mini/", days_from_hiding_to_deleting = 30, days_from_starting_to_canceling_unfinished_large_files = 7 },
  ]

  file_lock = {
    default_retention = {
      mode     = "compliance"
      duration = 30
      unit     = "days"
    }
  }
}

# The key this stack made until Dec 2026 (the module's default capabilities,
# deleteFiles included), replaced by foundation's: forgotten, not destroyed.
# The owner deletes `k8s-mini-rtrox-io-volsync-store` in the B2 web UI once
# volsync runs on the new key. A removed block can't name a module's resource
# instance, and the module's resource block still exists, so the instance
# moves to a root address first.
moved {
  from = module.volsync_store.b2_application_key.this["k8s-mini-rtrox-io-volsync-store"]
  to   = b2_application_key.forget_volsync_store
}

removed {
  from = b2_application_key.forget_volsync_store

  lifecycle {
    destroy = false
  }
}

# VOLSYNC_BACKBLAZE_BUCKET is foundation's now (b2_keys.tf).
removed {
  from = doppler_secret.volsync_bucket

  lifecycle {
    destroy = false
  }
}
