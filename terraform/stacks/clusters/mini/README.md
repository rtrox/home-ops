# clusters/mini

What mini needs from outside the cluster to boot and run: its API DNS
records, its Cloudflare Tunnel and the tunnel's credentials, the B2
buckets for volsync and the CNPG off-site copy, and the four Garage buckets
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

## Before tagging this stack ci-apply

The stack is tagged `ci-skip`, which keeps CI off it. The PR that swaps it for `ci-apply` needs
CI to plan it with read-only credentials, and to apply it with
`tf-at-home/ci-apply`:

| For CI | Plan (`ci`) | Apply (`ci-apply`) |
| --- | --- | --- |
| Cloudflare | `CLOUDFLARE_MINI_TOKEN` = the read-only CI token (`ci_readonly`, which has account-level `Cloudflare Tunnel Read`); done in foundation | `CLOUDFLARE_MINI_TOKEN` = the real token; done in foundation (`mini_ci_apply.tf`) |
| B2 | `BACKBLAZE_APPLICATION_KEY_ID`/`_KEY`: a hand-made read-only key (`listBuckets`, `readBuckets`, `listKeys`, and whatever reading file-lock settings needs), no file reads | a key that can create keys on these two buckets (`writeKeys` is account-wide in B2, so this is effectively the provider key; decide then) |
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
key. After this move the state holds the new tunnel secret and three B2
keys. It doesn't hold the restic password or the controller tokens.

**Before `ci-apply`, narrow the volsync key.** It still has the old default
capabilities, `deleteFiles` included, on a bucket without Object Lock. A
leaked key (from this state, or from the cluster) could therefore delete
every B2 backup. Narrow it to what restic needs before CI holds anything
that can read it. Check whether pruning, which on this bucket hides files,
needs `deleteFiles` at all. If it does, protect the bucket another way, e.g.
a retention setting the key can't override.
