# clusters/mini

What mini needs from outside the cluster to boot and run: its API DNS
records, its Cloudflare Tunnel and the tunnel's credentials, the B2
buckets for volsync and the CNPG off-site copy (their keys are
`foundation`'s, see "B2 keys"), and the four Garage buckets
(below), with the Doppler secrets the cluster's ExternalSecrets read from
`k8s-at-home/min`. Moved from
terraform-record's `cloudflare` and `backblaze` stacks in migration P2-3.
The backups of the root of trust and mini's controller tokens live in
`foundation`.

## Garage buckets

`garage.tf` makes mini's four buckets on Garage (the NAS, `truenas` stack):
`k8s-rtrox-io-volsync-store`, `k8s-rtrox-io-mini-cnpg`,
`k8s-rtrox-io-mini-thanos` and `k8s-rtrox-io-mini-sure`, the MinIO buckets'
names, through the `garage-store` module. Each has
one key, named after the bucket, with read and write on that bucket only. Each
writes `{application_key_id, application_key, endpoint, bucket, region}` to
Doppler `k8s-at-home/min` as `VOLSYNC_LOCAL_BUCKET`, `CNPG_LOCAL_BUCKET`,
`THANOS_LOCAL_BUCKET` and `SURE_LOCAL_BUCKET` (`endpoint` is a full URL like
the B2 keys', not MinIO's host:port: `https://s3.nas.rtrox.io` through the NAS
ingress since #2404 phase 2, `http://s3.nas.rtrox.io:3900` before; `region` is
`garage`, and Garage needs path-style requests). Thanos's template strips the scheme and derives
`insecure` from it. Thanos reads its objstore config only at startup: after an
endpoint change, restart the compactor, store gateway, ruler and Prometheus
(its sidecar).

The owner applies them from the laptop (`task tf:apply STACK=clusters/mini`;
the stack is `ci-skip`): the garage provider reaches Garage's admin API
(`https://garage-admin.nas.rtrox.io`, the NAS ingress) with `GARAGE_ADMIN_TOKEN` from `tf-at-home/prd` (the
full-scope `terraform-apply` token, made by hand with `garage admin-token
create`; see the `truenas` README). The stack stays `ci-skip` for now (CI's
job firewall allows the ingress since #2438, so it could move to CI later). So
every plan of this stack needs Garage up: with the NAS down, plan the rest
with `-target`. Every consumer reads its
`*_LOCAL_BUCKET` key since the phase 4 cutovers (Sure, Thanos, CNPG, volsync;
Nov 30 to Dec 1, 2026); the old `*_MINIO_BUCKET` keys went with the MinIO
decommission (#2402). Garage's layout isn't in Terraform (the provider's `garage_node`
fails on Garage v2.6.0), and a destroyed key can't be re-imported (Garage
keeps tombstones), so never destroy and re-create one: rotate by adding a
second key.

## B2 keys

The two B2 buckets (`k8s-rtrox-io-volsync-store`, `k8s-mini-rtrox-io-cnpg-offsite`)
are this stack's, with their lifecycle rules and Object Lock. Their keys, and
the Doppler secrets that carry them (`VOLSYNC_BACKBLAZE_BUCKET`,
`CNPG_OFFSITE_BACKBLAZE_BUCKET`, `CNPG_OFFSITE_RESTORE_BACKBLAZE_BUCKET` in
`k8s-at-home/min`, same names and shape as before), are `foundation`'s
(`b2_keys.tf`) since Dec 2026. The owner's rule: **CI apply credentials never
create credentials.** A B2 key with `writeKeys` can mint keys with any
capability it lacks (`deleteFiles`, `bypassGovernance`, `deleteBuckets`;
tested Dec 3, 2026), so a key-creating key is as good as the master key, and
only the laptop-only `foundation` holds one.

| Bucket | Object Lock | Keys (foundation) |
| --- | --- | --- |
| `k8s-rtrox-io-volsync-store` | compliance, 30 days | `k8s-mini-rtrox-io-volsync-store-2026-12`: `listBuckets`, `readBuckets`, `listFiles`, `readFiles`, `writeFiles` (v4, this bucket only). restic's init, backup, `forget --prune`, check and restore work without `deleteFiles` on a compliance-locked bucket (tested Dec 3, 2026): its deletes become hides, which the `mini/` rule removes 30 days later |
| `k8s-mini-rtrox-io-cnpg-offsite` | compliance, 45 days (governance until Dec 2026) | `k8s-mini-rtrox-io-cnpg-offsite-2026-12` (list, read, write) and `k8s-mini-rtrox-io-cnpg-offsite-restore-2026-12` (list, read) |

- **Volsync's Object Lock was turned on by hand** in the B2 web UI (Bucket
  Settings, Object Lock: enable, then default retention compliance, 30 days).
  The b2 provider (0.15.0) can only turn it on for an existing bucket by
  replacing the bucket, which `prevent_destroy` refuses; `volsync.tf` only
  matches what's there, and the default retention is an in-place update.
  Compliance retention can't be shortened or lifted for files already
  uploaded, by anyone.
- **CNPG's governance to compliance** is an in-place update of the bucket's
  default retention (only `is_file_lock_enabled` forces a replacement in the
  provider). It applies to new uploads; files uploaded before keep their
  governance retention until it runs out.
- The old keys (`k8s-mini-rtrox-io-volsync-store`,
  `k8s-mini-rtrox-io-cnpg-offsite`, `k8s-mini-rtrox-io-cnpg-offsite-restore`)
  and the three Doppler secrets were forgotten here (`removed` with
  `destroy = false`), never destroyed. The owner deletes the old keys in the
  B2 web UI once the new ones are proven.
- **Rotating one:** a new entry in `foundation`'s `local.b2_consumer_keys`
  with a new date suffix, its Doppler secret pointed at it (the same apply),
  the consumer checked, then the old entry removed (that apply deletes the
  old key).

### The cutover (Dec 2026)

The keys moved to `foundation` along with the `truenas` stack's (its README,
"Credentials"). In order:

1. **Owner, B2 web UI:** turn on Object Lock for `k8s-rtrox-io-volsync-store`
   (default retention compliance, 30 days; step 4 sets it if left off).
   Without it, step 4's plan wants to replace the bucket and
   `prevent_destroy` stops it.
2. **Laptop, `foundation`, from the PR branch before merging:**
   `task tf:plan STACK=foundation`, then apply. Expect only creates: seven
   `b2_application_key` (six consumer keys, CI's apply key) and thirteen
   `doppler_secret` (five consumer secrets, overwriting the old values; four
   for `truenas`'s variables; ci-apply's two B2 key entries, replacing the
   references to `prd`'s account key). It has to come before the merge:
   `truenas` (`ci-apply`) reads `KOPIA_OFFSITE_B2_KEY` and
   `TRUENAS_BACKUP_B2_KEY` from `ci` and `ci-apply`, so its PR plan fails
   until then, and so would the apply on merge. Don't apply `foundation` from
   `main` until the PR is merged: it would destroy all of it.
3. **Re-run the PR's plan, then merge** (owner's OK: a merge applies every
   `ci-apply` stack). `truenas`'s plan: five forgets (three
   `b2_application_key` via `moved` to `b2_application_key.forget_*`, two
   `doppler_secret`), `doppler_secret.kopia_offsite` updated in place (the new
   job key), the Cloud Sync key pushed to TrueNAS (`terraform_data.nas_backup_key`
   and `truenas_cloudsync_credential.nas_backup` replaced, new credential
   first; `truenas_cloud_sync.nas_backup` updated in place, **never
   created**). It waits in `tofu-apply-gated` for the owner's approval. The
   only destroys are that marker and the old TrueNAS credential.
4. **Laptop, this stack** (`ci-skip`): `task tf:plan STACK=clusters/mini`,
   then apply. Expect six forgets (three keys, three Doppler secrets) and the
   two buckets updated in place (volsync's default retention, if not set in
   the UI; CNPG's governance to compliance). Nothing else.
5. **Check the consumers:** force-sync the ExternalSecrets (every
   `*-volsync-b2`, `database/cnpg-offsite`, `terraform/kopia-offsite`) or wait
   for their refresh, then one volsync B2 run (a manual trigger on one
   `ReplicationSource` `<app>-b2`), one `cnpg-offsite` and one
   `kopia-offsite` job, and in TrueNAS: Verify Credential, a Dry Run, then a
   run of Cloud Sync task 1.
6. **Owner, B2 web UI:** delete the old keys: `k8s-mini-rtrox-io-volsync-store`,
   `k8s-mini-rtrox-io-cnpg-offsite`, `k8s-mini-rtrox-io-cnpg-offsite-restore`,
   `nas-rtrox-io-kopia-offsite`, `nas-rtrox-io-kopia-offsite-restore`,
   `nas-rtrox-io-truenas-backup-locked` (the ones without `-2026-12`). Then
   the `moved` and `removed` blocks can go, in a later PR.

## Before tagging this stack ci-apply

The stack is tagged `ci-skip`, which keeps CI off it. The PR that swaps it for `ci-apply` needs
CI to plan it with read-only credentials, and to apply it with
`tf-at-home/ci-apply`:

| For CI | Plan (`ci`) | Apply (`ci-apply`) |
| --- | --- | --- |
| Cloudflare | `CLOUDFLARE_MINI_TOKEN` = the read-only CI token (`ci_readonly`, which has account-level `Cloudflare Tunnel Read`); done in foundation | `CLOUDFLARE_MINI_TOKEN` = the real token; done in foundation (`mini_ci_apply.tf`) |
| B2 | `BACKBLAZE_APPLICATION_KEY_ID`/`_KEY`: the hand-made read-only `home-ops-ci-plan-readonly` (list and read buckets, their settings and keys, no files), which truenas's plans already use | foundation's `home-ops-ci-apply-2026-12` (`b2_keys.tf`): bucket settings only, no key, file or delete capability; done in foundation. This stack makes no B2 keys any more (see "B2 keys") |
| Doppler | `DOPPLER_MINI_WRITE_TOKEN`, a read token on `k8s-at-home/min`; done in foundation | the same key, a read/write token on `min`; done in foundation |
| Garage | `GARAGE_ADMIN_TOKEN` in `tf-at-home/ci`: the read-only scoped admin token the `truenas` stack's plans already use (`GetBucketInfo`, `GetKeyInfo`; see that README), and the runner able to reach the admin API through the NAS ingress (#2438) | `GARAGE_ADMIN_TOKEN` in `ci-apply`: a same-project reference to `prd`'s full-scope token (it can create and delete buckets and keys) |

**Doppler: `k8s-at-home/min`.** This stack writes to `min`, which holds every
mini app's secrets, so every PR plan job can read them through the read token
in `ci`. The owner accepted that broader read over moving this stack's secrets
to `min-ci` or splitting `min` (Dec 2026): no secrets move, and the cluster
keeps reading them through the existing `doppler` store. `min-ci` stays for
`infra.yaml` clients (`clusters/mini-services`). Phase 3's split into
`kubernetes` and `kubernetes-platform` projects can narrow this later.

**State.** This stack's state uses the shared passphrase: `ci-skip`, unlike
`laptop-only`, doesn't change that. So CI could decrypt it once it exists,
even while `ci-skip` keeps CI from planning it. A same-repo PR's job on the
runner has the shared passphrase and the read-only R2 token that reads every
key. The state holds the tunnel secret. Since Dec 2026 it holds no B2 key
(foundation's), and it never held the restic password or the controller
tokens.

**B2 keys.** Done (Dec 2026): the volsync key is narrowed and Object Lock
protects the bucket; see "B2 keys" above.
