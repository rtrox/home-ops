# The B2 application keys the other stacks' consumers use, and CI's B2 apply
# key. Only this stack (laptop-only, the account key) creates B2 keys: a key
# with writeKeys can mint keys with any capability it lacks itself
# (deleteFiles, bypassGovernance, deleteBuckets; tested against B2 on
# Dec 3, 2026), so any key-creating key is master-equivalent and Object Lock in
# governance mode doesn't protect against it. So no stack CI applies holds one.
#
# The buckets stay in their stacks (clusters/mini, truenas; the secrets-backup
# bucket is foundation's own, in backups.tf, and is looked up by name too), with their
# lifecycle rules and Object Lock; this stack only looks them up by name to
# limit each key to its bucket. Each key's Doppler secret is written here, with
# the same project, config, name and JSON shape as when the bucket's stack
# wrote it, so no consumer changes.
#
# Key names carry the month they were made (`-2026-12`), so they coexist with
# the keys the bucket stacks made, which were forgotten there (`removed`, never
# destroyed) and are deleted by hand once the new ones are proven (README.md
# of each stack; the PR that moved them lists the old names). Rotate a key the
# same way: a new entry with a new suffix, its consumer moved to it, then the
# old entry removed (that apply deletes the old key).

data "b2_account_info" "current" {}

# Looked up, not managed: a rename or replace of one of these happens in its
# own stack, and the keys below follow the new bucket ID on the next apply.
data "b2_bucket" "consumer" {
  for_each = toset([
    "k8s-rtrox-io-volsync-store",
    "k8s-mini-rtrox-io-cnpg-offsite",
    "nas-rtrox-io-kopia-offsite",
    "nas-rtrox-io-truenas-backup-locked",
    "k8s-mini-rtrox-io-secrets-backup",
  ])

  bucket_name = each.key
}

locals {
  # Key name -> its bucket and capabilities. None has deleteFiles,
  # bypassGovernance or any key or bucket capability.
  b2_consumer_keys = {
    # Volsync's restic (S3 API), every app's B2 repository. restic init,
    # backup, forget --prune, check and restore all work without deleteFiles
    # (tested on a compliance-locked bucket, Dec 3, 2026): its deletes become
    # hides, which the bucket's lifecycle rule removes 30 days later.
    "k8s-mini-rtrox-io-volsync-store-2026-12" = {
      bucket       = "k8s-rtrox-io-volsync-store"
      capabilities = ["listBuckets", "readBuckets", "listFiles", "readFiles", "writeFiles"]
    }
    # The nightly database/cnpg-offsite job: list, read and write, never delete.
    "k8s-mini-rtrox-io-cnpg-offsite-2026-12" = {
      bucket       = "k8s-mini-rtrox-io-cnpg-offsite"
      capabilities = ["listBuckets", "listFiles", "readFiles", "writeFiles"]
    }
    # Read-only, for restores: nothing reads it day to day. A Cluster restoring
    # from the off-site copy gets this one. Kept on purpose; don't remove it as
    # unused.
    "k8s-mini-rtrox-io-cnpg-offsite-restore-2026-12" = {
      bucket       = "k8s-mini-rtrox-io-cnpg-offsite"
      capabilities = ["listBuckets", "listFiles", "readFiles"]
    }
    # The nightly terraform/kopia-offsite job (rclone sync; its deletes are
    # hides): list, read and write, never delete.
    "nas-rtrox-io-kopia-offsite-2026-12" = {
      bucket       = "nas-rtrox-io-kopia-offsite"
      capabilities = ["listBuckets", "listFiles", "readFiles", "writeFiles"]
    }
    # Read-only, for restores. Kept on purpose; don't remove it as unused.
    "nas-rtrox-io-kopia-offsite-restore-2026-12" = {
      bucket       = "nas-rtrox-io-kopia-offsite"
      capabilities = ["listBuckets", "listFiles", "readFiles"]
    }
    # The nightly network/netbox-export job: list and write under the
    # `netbox/` prefix (rclone check compares listing hashes, so no readFiles) of the secrets-backup bucket, never delete. rclone needs
    # listBuckets to find the bucket. The bucket's Object Lock (compliance, 90
    # days) holds every upload, so nothing here can remove one.
    "k8s-mini-rtrox-io-netbox-export-2026-12" = {
      bucket       = "k8s-mini-rtrox-io-secrets-backup"
      capabilities = ["listBuckets", "listFiles", "writeFiles"]
      name_prefix  = "netbox/"
    }
    # The ZTNet droplet's nightly backup job (Ansible `ztnet` role, #2555):
    # list and write under the `ztnet/` prefix of the secrets-backup bucket,
    # never read or delete, like netbox-export. The bucket's Object Lock
    # (compliance, 90 days) holds every upload.
    "k8s-mini-rtrox-io-ztnet-backup-2026-12" = {
      bucket       = "k8s-mini-rtrox-io-secrets-backup"
      capabilities = ["listBuckets", "listFiles", "writeFiles"]
      name_prefix  = "ztnet/"
    }
    # The Proxmox host's nightly backup of its own configuration (Ansible
    # `proxmox` role, #2135): the same limits, under `pve-host/`.
    "k8s-mini-rtrox-io-pve-host-backup-2026-12" = {
      bucket       = "k8s-mini-rtrox-io-secrets-backup"
      capabilities = ["listBuckets", "listFiles", "writeFiles"]
      name_prefix  = "pve-host/"
    }
    # The main TrueNAS's Cloud Sync task (the truenas stack's cloud_sync.tf):
    # uploads and hides, never delete or bypass the lock. legacy_api: TrueNAS's
    # rclone (1.70.2 on 25.10.8) logs in with B2's v1 API, which refuses a v4
    # bucket-limited key; rclone 1.73 is said to accept them.
    "nas-rtrox-io-truenas-backup-locked-2026-12" = {
      bucket       = "nas-rtrox-io-truenas-backup-locked"
      capabilities = ["listBuckets", "listFiles", "readFiles", "writeFiles"]
      legacy_api   = true
    }
  }

  # Each key's secret in the shape the consumers have always read.
  b2_consumer_key_secrets = {
    for name, key in b2_application_key.consumer : name => {
      application_key_id = key.application_key_id
      application_key    = key.application_key
      endpoint           = data.b2_account_info.current.s3_api_url
      bucket             = local.b2_consumer_keys[name].bucket
    }
  }
}

resource "b2_application_key" "consumer" {
  for_each = local.b2_consumer_keys

  key_name     = each.key
  capabilities = each.value.capabilities

  # bucket_ids makes a v4 key, which only clients logging in with v4 accept;
  # the deprecated bucket_id makes one every client accepts (see the
  # object-store module).
  bucket_id  = try(each.value.legacy_api, false) ? data.b2_bucket.consumer[each.value.bucket].bucket_id : null
  bucket_ids = try(each.value.legacy_api, false) ? null : [data.b2_bucket.consumer[each.value.bucket].bucket_id]

  # Limits the key to one prefix of its bucket (null: the whole bucket).
  name_prefix = try(each.value.name_prefix, null)
}

# The consumers' Doppler secrets, written by clusters/mini and truenas until
# Dec 2026 (forgotten there, so the first apply here overwrites the old key in
# each; doppler_secret's create sets the value whether or not the secret
# exists).
locals {
  b2_consumer_doppler_secrets = {
    # Every app's ${APP}-volsync-b2 ExternalSecret (components/volsync). The
    # restic password isn't here: VOLSYNC_B2_RESTIC_PASSWORD_V2 is made by hand
    # and never in Terraform.
    "k8s-at-home/min/VOLSYNC_BACKBLAZE_BUCKET" = "k8s-mini-rtrox-io-volsync-store-2026-12"
    # database/cnpg-offsite (ExternalSecret cnpg-offsite).
    "k8s-at-home/min/CNPG_OFFSITE_BACKBLAZE_BUCKET" = "k8s-mini-rtrox-io-cnpg-offsite-2026-12"
    # Nothing in the cluster reads it; it's there for a restore, by hand.
    "k8s-at-home/min/CNPG_OFFSITE_RESTORE_BACKBLAZE_BUCKET" = "k8s-mini-rtrox-io-cnpg-offsite-restore-2026-12"
    # Nothing reads it day to day; it's there for a restore, by hand.
    "hosts-at-home/prd/KOPIA_OFFSITE_RESTORE_BACKBLAZE_BUCKET" = "nas-rtrox-io-kopia-offsite-restore-2026-12"
    # network/netbox-export (ExternalSecret netbox-export).
    "k8s-at-home/min/NETBOX_EXPORT_BACKBLAZE_BUCKET" = "k8s-mini-rtrox-io-netbox-export-2026-12"
    # The ztnet Ansible role's backup job on the droplet.
    "ansible/prd/ZTNET_BACKUP_BACKBLAZE_BUCKET" = "k8s-mini-rtrox-io-ztnet-backup-2026-12"
    # The proxmox Ansible role's host backup job on pve.
    "ansible/prd/PVE_HOST_BACKUP_BACKBLAZE_BUCKET" = "k8s-mini-rtrox-io-pve-host-backup-2026-12"
    # A copy for the owner: the truenas stack writes the key to TrueNAS itself,
    # from TRUENAS_BACKUP_B2_KEY below.
    "hosts-at-home/prd/TRUENAS_BACKUP_BUCKET" = "nas-rtrox-io-truenas-backup-locked-2026-12"
  }
}

resource "doppler_secret" "b2_consumer" {
  for_each = local.b2_consumer_doppler_secrets

  project = split("/", each.key)[0]
  config  = split("/", each.key)[1]
  name    = split("/", each.key)[2]
  value   = jsonencode(local.b2_consumer_key_secrets[each.value])
}

# The two keys the truenas stack (ci-apply) still needs in its own config: it
# reads them as sensitive variables (its stack.tm.hcl secret_vars), so they
# must be in tf-at-home prd (the laptop), ci (PR plans and drift) and ci-apply.
#   KOPIA_OFFSITE_B2_KEY   the kopia-offsite job's key, which truenas writes
#                          into KOPIA_OFFSITE (k8s-at-home/min-ci) beside the
#                          Garage source key it makes. Real in all three: the
#                          plan compares that doppler_secret's value, and
#                          KOPIA_OFFSITE is in min-ci, which CI's plan token
#                          already reads, so ci holding it exposes nothing new.
#   TRUENAS_BACKUP_B2_KEY  the Cloud Sync key, which truenas writes to TrueNAS.
#                          ci gets the real key ID but a placeholder key: plans
#                          compare the credential by key ID only (its
#                          provider_attributes_json is ignore_changes), and
#                          applies re-plan with ci-apply. The placeholder only
#                          keeps the key out of the ci config: the truenas
#                          state (which PR jobs can decrypt) still holds it in
#                          the credential's provider_attributes_json, as it
#                          did before this move.
locals {
  truenas_b2_key_configs = {
    "prd"      = { config = "prd", real = true }
    "ci-apply" = { config = "ci-apply", real = true }
    "ci"       = { config = "ci", real = false }
  }

  truenas_b2_key_secrets = merge([
    for slug, c in local.truenas_b2_key_configs : {
      "${slug}/KOPIA_OFFSITE_B2_KEY" = {
        config = c.config
        name   = "KOPIA_OFFSITE_B2_KEY"
        key    = "nas-rtrox-io-kopia-offsite-2026-12"
        real   = true
      }
      "${slug}/TRUENAS_BACKUP_B2_KEY" = {
        config = c.config
        name   = "TRUENAS_BACKUP_B2_KEY"
        key    = "nas-rtrox-io-truenas-backup-locked-2026-12"
        real   = c.real
      }
    }
  ]...)
}

resource "doppler_secret" "truenas_b2_key" {
  for_each = local.truenas_b2_key_secrets

  project = "tf-at-home"
  config  = each.value.config
  name    = each.value.name
  value = jsonencode({
    application_key_id = b2_application_key.consumer[each.value.key].application_key_id
    application_key    = each.value.real ? b2_application_key.consumer[each.value.key].application_key : "not-the-real-key-ci-plans-compare-the-key-id-only"
  })
}

# CI's B2 apply key, in tf-at-home/ci-apply as BACKBLAZE_APPLICATION_KEY_ID and
# _KEY (replacing the hand-set references to prd's account key). Enough for
# clusters/mini and truenas to manage their buckets' settings (b2_bucket:
# type, lifecycle rules, default retention, encryption), never their files or
# keys. No writeKeys, deleteKeys, deleteBuckets, deleteFiles or
# bypassGovernance, and no file capability at all.
#   listKeys          the refresh before those stacks forget their old keys
#                     reads each key (b2_list_keys). Names and capabilities,
#                     never a secret.
#   writeBuckets      lifecycle rules and bucket type (b2_update_bucket).
#   *BucketRetentions reading and setting a bucket's default retention.
#   *BucketEncryption reading (and, when the config changes it, setting) the
#                     default server-side encryption, which every bucket
#                     read returns.
#
# Account-wide, not limited to those stacks' four buckets: B2's capability docs
# say writeBuckets isn't allowed on a bucket-restricted key (its application-key
# docs list it as allowed; untested), and listKeys is account-level only.
#
# Residual risk, accepted: writeBuckets works on every bucket in the account. A
# stolen copy can (1) add a lifecycle rule that hides and deletes every file
# after a day, which in a bucket without Object Lock loses everything within
# about two days, and in a locked one everything whose lock has run out;
# (2) make any bucket allPublic, so anyone can download its files. Buckets in
# home-ops without Object Lock: nas-rtrox-io-kopia-offsite. Any bucket outside
# home-ops (made by hand) is exposed the same way. (3) writeBucketRetentions
# can set a locked bucket's default retention to none, so new uploads go
# unlocked (files already locked stay locked; compliance can't be shortened),
# or put a long compliance lock on an unlocked bucket, locking in its storage
# cost. Kept so CI can apply retention changes once clusters/mini is ci-apply.
# CI's plan key (home-ops-ci-plan-readonly, made by hand) is unchanged.
resource "b2_application_key" "ci_apply" {
  key_name = "home-ops-ci-apply-2026-12"
  capabilities = [
    "listBuckets",
    "readBuckets",
    "writeBuckets",
    "readBucketRetentions",
    "writeBucketRetentions",
    "readBucketEncryption",
    "writeBucketEncryption",
    "listKeys",
  ]
}

resource "doppler_secret" "ci_apply_b2_key_id" {
  project = "tf-at-home"
  config  = doppler_config.this["tf-at-home/ci-apply"].name
  name    = "BACKBLAZE_APPLICATION_KEY_ID"
  value   = b2_application_key.ci_apply.application_key_id
}

resource "doppler_secret" "ci_apply_b2_key" {
  project = "tf-at-home"
  config  = doppler_config.this["tf-at-home/ci-apply"].name
  name    = "BACKBLAZE_APPLICATION_KEY"
  value   = b2_application_key.ci_apply.application_key
}
