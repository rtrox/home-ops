# truenas

What the two TrueNAS hosts need from outside themselves: their A records
(`nas.rtrox.io`, `backup.rtrox.io`, from `inventory/hosts.yaml`) and the main
TrueNAS's Cloud Sync bucket `nas-rtrox-io-truenas-backup-locked` and task.
The bucket's key, and its copy in Doppler `hosts-at-home/prd`
(`TRUENAS_BACKUP_BUCKET`), are `foundation`'s since Dec 2026 (see
"Credentials"), as are the Kopia off-site keys. Moved from
terraform-record's `cloudflare` and `backblaze` stacks in migration P2-5.
The hosts' ACME DNS-01 tokens (`TRUENAS_CLOUDFLARE_TOKEN`,
`TRUENAS_BACKUP_CLOUDFLARE_TOKEN`) live in `foundation`
(`truenas_acme_tokens.tf`), so this stack can't mint tokens. It also runs
Garage (S3) as a TrueNAS custom app, with its datasets and the
`s3.nas.rtrox.io` record (see "Garage (S3)"), a Kopia repository
server for desktop backups (`kopia.nas.rtrox.io`, see "Kopia"),
and the NAS ingress app, a Traefik that terminates TLS for both (see "NAS
ingress (Traefik)").

Tagged `ci-apply`: CI plans it on PRs, applies it on merge and checks it for
drift nightly, with the shared state passphrase (see "In CI" below).

## The off-site bucket

`module.nas_backup_locked_bucket` has Object Lock (governance, 45 days) and a
Cloud Sync key that can't delete, so a leaked key can't destroy the copy. That's what
lets this stack's state, which holds the key, be read by CI. The key is
`foundation`'s (`nas-rtrox-io-truenas-backup-locked-2026-12`, `b2_keys.tf`);
`cloud_sync.tf` reads it from `TRUENAS_BACKUP_B2_KEY`, writes it to TrueNAS
and manages task 1 (Remote Encryption stays in the UI; see that file).

**Follow-up: compliance.** Governance retention can be lifted by a key with
`bypassGovernance`, and any key with `writeKeys` can mint one (tested Dec 3,
2026). The CNPG off-site bucket moved to compliance in Dec 2026 and the
volsync bucket got compliance; this one stays governance for now. Switching
is an in-place update of the default retention (new uploads only), once the
owner is sure 45 days of compliance is what they want: it can't be shortened
afterwards.

It replaced `nas-rtrox-io-truenas-backup` in phase 4: a server-side copy
(rclone, B2 to B2), Cloud Sync switched over, then the old key destroyed and
the bucket forgotten and purged by hand (Nov 2026). Two trade-offs came with it:
- **History:** a hidden or overwritten version is kept 30 days (45 within
  the lock), not forever as before. The copy took current files only.
- **Reads:** the key keeps `readFiles` (rclone needs it), so whoever reads this
  state can download the backup. That's why the Cloud Sync task's Remote
  Encryption matters: it was confirmed on before the stack moved to CI, so
  those downloads are ciphertext.

## Garage (S3)

`garage.tf`: Garage v2 (replaced MinIO in migration phase 4) as a TrueNAS custom
app on the main NAS: one node, replication factor 1, `garage server
--single-node` (it lays itself out, so the layout isn't Terraform's).
Kopia's bucket is in `kopia.tf`; mini's buckets are in `clusters/mini`.

- **Endpoint:** `https://s3.nas.rtrox.io` (region `garage`). Garage publishes
  no ports on the host (#2404 phase 3): the S3 API (`:3900`) and the admin API
  and `/metrics` (`:3903`) are reached through the NAS ingress over HTTPS, or
  on the `ix-garage_default` compose network (the ingress and the Kopia
  server). RPC (`:3901`) is inside the container too.
- **HTTPS endpoints:** the NAS ingress app (below) also serves
  `https://s3.nas.rtrox.io` (path-style only) and
  `https://garage-admin.nas.rtrox.io` (the admin API and `/metrics`). The
  `s3` and `garage-admin` A records point at the NAS's apps address
  (inventory `app_address`); the plain ports answer there too. Consumers move
  to HTTPS one PR at a time (#2404, phase 2), then the plain publishes are
  dropped (phase 3).
- **Before moving an S3 consumer to HTTPS (phase 2):** Traefik may normalise
  some request paths (double slashes, some percent-encoded characters), which
  changes what Garage sees and breaks SigV4 signatures. Test each consumer
  with awkward object keys (`a//b`, spaces, `%`, `+`, non-ASCII) before
  switching it.
- **Storage:** two datasets, both `prevent_destroy`: the data on
  `rusty/garage` (HDD pool), the LMDB metadata on `zippy/garage-meta` (SSD
  pool). They are bind mounts, not ixVolumes, so deleting the app deletes no
  data. The app runs as 568:568 (the APPS dataset preset).
- **Config:** `garage.toml` is inline in the compose (`configs:` with
  `content:`), with no secrets. The RPC secret (`random_bytes`, 32 bytes hex; not `random_id`, whose id would print it) and
  the metrics token (`random_password`) are env vars in the compose and are
  written to Doppler `hosts-at-home/prd` (`GARAGE_RPC_SECRET`,
  `GARAGE_METRICS_TOKEN`). They are in this stack's state too (encrypted,
  but CI can read it).
- **Admin tokens are made by hand, never by Terraform.** The config has no
  `admin_token`, so no full-admin token is in state, the compose (which CI's
  read-only TrueNAS key reads back) or `hosts-at-home/prd` (which plan jobs
  read). Garage v2 keeps tokens made with `garage admin-token create` in its
  metadata, so they survive restarts and upgrades. Make both, with the
  container's own CLI (it talks to the daemon over RPC with the container's
  `GARAGE_RPC_SECRET`; the default scope is `*`, and no `--expires-in` means
  no expiry, which `Expiration: never` in the output confirms):

  ```
  docker exec ix-garage-garage-1 /garage admin-token create --scope '*' terraform-apply
  docker exec ix-garage-garage-1 /garage admin-token create --scope GetBucketInfo,GetKeyInfo ci-plan-readonly
  ```

  Each prints its bearer token once (`<id>.<secret>`). Put them in Doppler
  `tf-at-home`, key `GARAGE_ADMIN_TOKEN`: `prd` = the `terraform-apply`
  token, `ci-apply` = the reference `'${prd.GARAGE_ADMIN_TOKEN}'` (single-quoted in the shell), `ci` = the
  `ci-plan-readonly` token. Rotate by making a new one, updating Doppler,
  then `garage admin-token delete --yes` the old (`garage admin-token list`).
- **Updates:** a compose edit (a new image digest, a config change) updates the
  app in place; only `app_name`, `catalog_app`, `train` and `version` would
  replace it, and only `app_name` is set (never rename it). Replacing the app is safe for data (bind mounts)
  but not for uptime. **Plan after any Garage upgrade**, and check a major
  upgrade's notes for a metadata migration first.
- **Rotating a secret:** `task tf:apply STACK=truenas -- -replace=random_password.garage_metrics_token`
  (or `random_bytes.garage_rpc_secret`). On this single
  node an RPC-secret rotation only restarts the container; with more nodes,
  every node must change together.
- **Durability:** one copy, so `metadata_fsync`, `data_fsync` and a 6-hourly
  metadata snapshot (`metadata_auto_snapshot_interval`) are on. After an
  unclean shutdown that corrupts LMDB, restore the newest snapshot from
  `metadata_dir/snapshots` (Garage's recovery docs).

- **Buckets:** made through the `garage-store` module (Kopia's in
  `kopia.tf`): one key per bucket with read and write on that bucket only
  (never owner). The bucket is `prevent_destroy`, and a destroyed key can't be
  re-imported, so rotate a key by adding a second one.
- **The garagehq provider and a fresh apply:** the provider configures
  itself with only a host and a token (it makes no API call until a resource
  is read or written), so the provider being configured before Garage exists
  isn't a failure by itself. But on a first apply, or a rebuild after a
  disaster, `module.garage_kopia` needs the admin API up, which this
  stack creates, and **a rebuilt Garage has no admin tokens**: its metadata
  is new (or restored from an older snapshot). So: `task tf:apply STACK=truenas
  -- -target=truenas_app.garage`, wait until
  `https://garage-admin.nas.rtrox.io/health` answers (the nas-ingress app must be up), make both tokens again (see
  above), update the three Doppler entries, then a plain apply. The module
  `depends_on` the app, so within one apply the bucket waits for the app's
  update, but not for the daemon to be listening again: if a bucket call
  fails on a restart, re-run the apply (it's idempotent). With the NAS down,
  plan the rest with `-target`.
- **A garage plan needs the runner to reach the NAS ingress:** the provider
  talks to `https://garage-admin.nas.rtrox.io` (`garage_admin_host`/`_scheme`
  in `terraform/terramate.tm.hcl`), the NAS's app address on :443, which the
  CI runner's job firewall allows (`github_runner_allowed_lan`, #2438). So a
  garage plan also needs the nas-ingress app running.

## NAS ingress (Traefik)

`nas_ingress.tf`: the TrueNAS custom app `nas-ingress`, one Traefik
container that terminates TLS for the NAS's apps (#2404). It listens on the
NAS's apps address (inventory `app_address`, 172.21.1.13), port 443, with
Let's Encrypt certificates by DNS-01 through Cloudflare. The TrueNAS UI stays
on the NAS's own address (172.21.1.12) only, so the two never share an
address or port.

| Name | Backend | Notes |
| --- | --- | --- |
| `kopia.nas.rtrox.io` | `https://kopia:51515` | HTTP/2 (gRPC), Kopia's self-signed certificate not verified (`insecureSkipVerify`) |
| `s3.nas.rtrox.io` | `http://garage:3900` | path-style only: no vhost buckets, no wildcard |
| `garage-admin.nas.rtrox.io` | `http://garage:3903` | admin API, `/health` (no auth), `/metrics` (metrics token) |

- **Networking:** Docker networking, not host networking. Traefik runs as
  568 and listens on 8443 in the container, published as `app_address:443`:
  binding 443 itself would need root, because Docker gives a non-root user no
  capabilities (`cap_add` only reaches the bounding set) and the image's
  binary has no file capabilities. It reaches the backends by service name
  by joining their apps' default compose networks as external networks,
  `ix-kopia_default` and `ix-garage_default` (TrueNAS names a custom app's
  compose project `ix-<app>`; checked on the NAS on 2026-12-02). Nothing is
  published for it: Kopia's 51515 isn't published, and Garage's 3900 and
  3903 aren't published either (#2404 phase 3).
- **Timeouts:** the entrypoint's read and write timeouts are off (`0s`),
  for Kopia's long gRPC streams and large S3 uploads.
- **Dashboard and API:** off (no `--api` flags).
- **Storage:** `acme.json` on `zippy/kopia-traefik`
  (`truenas_dataset.kopia_traefik`, `prevent_destroy`), the dataset Kopia's
  in-app Traefik used, so its certificate carried over. The name is
  historical; never rename the dataset or its address.
- **Token:** `CLOUDFLARE_KOPIA_ACME_TOKEN` (`var.kopia_acme_cloudflare_token`,
  see "Credentials"). Renaming it to something generic is a later
  `foundation` change.
- **Boot order and app stops:** `compose up` fails if an external network
  doesn't exist, so `nas-ingress` needs `kopia` and `garage` (their
  networks) to exist when it is deployed. In Terraform, its `depends_on`
  orders the apply. On the NAS:
  - A TrueNAS app start or update runs `down --remove-orphans`, then
    `up --force-recreate`. Compose's `down` keeps a network that still has
    containers attached, so stopping, starting or updating `kopia` or
    `garage` while `nas-ingress` runs is safe: their networks stay.
  - **The real risk is the other way round:** redeploying or updating
    `nas-ingress` while `kopia` or `garage` is stopped fails on the missing
    external network, and all three names go down. **Fix: start `kopia` and
    `garage`, then restart `nas-ingress` from the Apps UI.** `docker restart`
    of the container doesn't help: the app has to be redeployed.
  - At boot TrueNAS only starts dockerd; containers come back under their
    restart policy (`unless-stopped`) and the networks persist, so a plain
    reboot is fine.
  - The blackbox probes (Monitoring) are what alert: `BlackboxProbeFailed`
    for any of the three names after 15 minutes.
- **Rollback:** the garage provider and every consumer now depend on this
  app (#2404 phase 2), so a revert of #2424 also needs them moved back to
  `nas.rtrox.io:3900`/`:3903` (re-publishing those ports, and the runner's `:3903` rule restored) first.
  Apply such a revert from the laptop. The
  revert's apply destroys `truenas_app.nas_ingress`, so it waits in
  `tofu-apply-gated`. If the Kopia update runs before `nas-ingress` has
  released `app_address:443`, Kopia's Traefik can't bind and the apply needs
  a second run.
- **Monitoring:** the `https-endpoints` Probe checks `https://kopia.nas.rtrox.io`
  and `https://garage-admin.nas.rtrox.io/health` (module `https_auth`); the
  `s3-endpoints` Probe checks `https://s3.nas.rtrox.io/` (module `https_s3`,
  which wants a 403: Garage refuses an unsigned request with
  `AccessDenied`). All feed `BlackboxCertExpiringSoon`, which catches a
  failed renewal.
- **Rollout (#2404):** (1) this app, and the `s3` and `garage-admin` records
  on the apps address, plain ports kept; (2) consumers to HTTPS, one PR at a
  time (Volsync, CNPG, Thanos, Sure, cnpg-offsite, the `garage` tasks, the
  `*_LOCAL_BUCKET` endpoints, Kopia's own S3 connection, the garage provider
  to `https://garage-admin.nas.rtrox.io`, which needs the CI runner's
  firewall to allow the apps address on 443); (3) close-out: Garage stops
  publishing 3900 and 3903 at all (the ingress reaches Garage over its
  compose network, so it needs neither).

## Kopia

`kopia.tf`: a Kopia repository server, the central server for desktop
backups (four Linux and Windows machines; it replaced Duplicacy in December
2026). A TrueNAS
custom app on the main NAS with one container, which runs `kopia server
start` on `:51515` (HTTPS and gRPC, with a self-signed certificate generated
at each start). That port isn't published on the host; only its metrics port
is (see Monitoring). The NAS ingress app (below) serves it as
`https://kopia.nas.rtrox.io`. Until #2404 that Traefik was a second container
in this app.

- **Repository:** Garage bucket `kopia`, with one key that can read and write
  that bucket only (`garage-store`). The key is in
  `hosts-at-home/prd` as `KOPIA_LOCAL_BUCKET`. Kopia's S3 flags:
  `KOPIA_LOCAL_BUCKET`'s endpoint is `https://s3.nas.rtrox.io` (the ingress
  app), so from the laptop Kopia's flags are `--endpoint=s3.nas.rtrox.io
  --region=garage`: a bare host, no port and no `--disable-tls` (HTTPS is
  Kopia's default for S3). The server itself doesn't use it: it joins Garage's
  compose network (`ix-garage_default`, as `nas-ingress` does) and connects to
  `garage:3900` with `--disable-tls`, traffic that never leaves the NAS. Its
  start script reconnects once when the config on the dataset names another
  endpoint (`connect` overwrites the config; never `create`). Later starts
  only reconnect when the config or status check fails, as before.
- **Boot and stop order:** like `nas-ingress`, the Kopia app needs
  `ix-garage_default` to exist (`compose up` fails on a missing external
  network). Redeploying or updating Kopia while Garage is stopped fails the
  same way. **Fix: start `garage`, then redeploy Kopia from the Apps UI.**
  Stopping or updating Garage while Kopia runs is safe: Compose's `down`
  keeps a network that still has containers attached. A plain reboot is fine
  (the restart policy brings both back; Kopia retries until Garage answers).
- **Storage:** `zippy/kopia` (config, cache, logs), `prevent_destroy`, as a
  bind mount. The backups themselves are in Garage. (`zippy/kopia-traefik`
  is the ingress app's now.)
- **Secrets:** `hosts-at-home/prd` `KOPIA` = `{repository_password,
  server_username, server_password, server_control_password}`, generated
  here and passed to the container as environment.
  **Losing `repository_password` loses every backup.** The owner keeps a
  Bitwarden copy (first-time setup, step 5).
  `random_password.kopia_repository` is `prevent_destroy`, so a `-replace`
  is refused (a new value would not open the existing repository).
  **Changing the repository password isn't supported.** `kopia repository
  change-password` would leave the server's `KOPIA_PASSWORD` on the old
  value. Importing a chosen value back into the `random_password` comes in
  with the provider's import defaults (`special = true`), which differ from
  this config and force a replace that `prevent_destroy` refuses. If it ever
  must change, plan it as its own task (a new repository, or reworking this
  resource).
- **The Garage key is on disk in plaintext:** Kopia's `connect` stores the
  S3 access key and secret in `repository.config` on `zippy/kopia`, unlike
  the repository password, which it doesn't persist
  (`KOPIA_PERSIST_CREDENTIALS_ON_CONNECT=false`).
- **Identity:** the server connects as `kopia@nas`
  (`--override-username`/`--override-hostname`). That is the repository's
  maintenance owner: only one `user@host` runs maintenance, and it should be
  the always-on server.
- **Startup only connects.** The container runs `kopia repository status`,
  then `kopia repository connect s3 ...` if that fails, then the server. It
  never creates a repository. Creating one after a failed connect (a Garage
  hiccup, say) could start a second, empty repository. Until the repository
  exists, the container restarts in a loop; that's expected.

### First-time setup

Steps 1 and 2 are networking changes the owner makes by hand in the TrueNAS
UI, not Terraform. The provider has `truenas_network_interface`, but this
stack leaves the NAS's own interface alone, and the UI bind address has no
resource. **Do them in this order:** a wrong UI bind can lock you out.

1. **Static interface with an alias** (Network). The interface is DHCP today;
   the router's static lease for .12 stays as it is.
   - Note the current default gateway and DNS servers (Network → Global
     Configuration).
   - Edit the interface: turn DHCP off, set the address `172.21.1.12/16`, and
     add the alias `172.21.1.13/16`. The prefix is /16, the trusted VLAN's
     (172.21.0.0/16); servers is only a logical /24 inside it.
   - In Global Configuration, set the default gateway to `172.21.254.1` and
     the same DNS servers as before.
   - **Test Changes** (it rolls back on its own unless confirmed). Check that
     `https://nas.rtrox.io` still answers and that 172.21.1.13 answers a
     ping. Then confirm.
2. **Bind the UI to .12 only** (System → General → GUI): set the web UI's
   IPv4 address to `172.21.1.12` (not `0.0.0.0`). Keep the current session
   open until `https://nas.rtrox.io` answers on .12 again. Check that
   nothing answers on `https://172.21.1.13`.
3. **Apply foundation** from the laptop (`task tf:plan STACK=foundation`,
   then `task tf:apply STACK=foundation`). This creates the DNS-01 token and
   `CLOUDFLARE_KOPIA_ACME_TOKEN` in `tf-at-home` `prd`, `ci` and `ci-apply`.
   This stack's plans fail until it exists.
4. **Apply this stack** (merge the PR; CI applies it). That creates the
   bucket, key, datasets, app, record and Doppler secrets. The kopia
   container restarts in a loop until step 6.
   Check Traefik's first-start log (`docker logs ix-nas-ingress-traefik-1`;
   `ix-kopia-traefik-1` before #2404) for an
   `acme.json` permissions error (it must be writable by 568 and mode 600)
   and for the certificate being obtained.
5. **Copy the repository password to Bitwarden:** `repository_password` from
   Doppler `hosts-at-home/prd` `KOPIA`. Do this before any backup exists:
   it's the only other copy.
6. **Create the repository, once,** from the laptop, as the server's identity
   (so `kopia@nas` is the maintenance owner), with a throwaway config so the
   laptop's own Kopia config is untouched:

   ```sh
   doppler run -p hosts-at-home -c prd -- sh -c '
     export KOPIA_PASSWORD="$(printf %s "$KOPIA" | jq -r .repository_password)"
     export AWS_ACCESS_KEY_ID="$(printf %s "$KOPIA_LOCAL_BUCKET" | jq -r .application_key_id)"
     export AWS_SECRET_ACCESS_KEY="$(printf %s "$KOPIA_LOCAL_BUCKET" | jq -r .application_key)"
     dir="$(mktemp -d)"
     kopia --config-file="$dir/repository.config" \
       repository create s3 --no-persist-credentials --bucket=kopia \
       --endpoint=s3.nas.rtrox.io --region=garage \
       --override-username=kopia --override-hostname=nas
     rm -rf "$dir"
   '
   ```

   Then let the container connect on its next restart (or restart the app),
   and check the result with
   `docker exec ix-kopia-kopia-1 kopia maintenance info`. The owner should be
   `kopia@nas`. Before the first backup, turn on compression (new
   repositories have none) and check Garage behaves as Kopia expects (it
   writes and deletes its own test objects):

   ```sh
   docker exec ix-kopia-kopia-1 kopia policy set --global --compression=zstd
   docker exec ix-kopia-kopia-1 kopia repository validate-provider
   ```
7. **Add users**, one per `user@host` that backs up. Each command prompts
   for that user's password:

   ```sh
   docker exec -it ix-kopia-kopia-1 kopia server user add alice@desktop
   docker exec ix-kopia-kopia-1 kopia server user list
   ```

   The server reloads its user list on its periodic refresh. If a new user
   can't log in, restart the app. Default ACLs only: each user sees and writes
   its own snapshots.

### Connecting a client

```sh
kopia repository connect server --url=https://kopia.nas.rtrox.io:443 \
  --override-username=alice --override-hostname=desktop
```

The `:443` is required: without a port, Kopia (0.23.1) builds the gRPC
target as `kopia.nas.rtrox.io:` and fails with `missing port after
port-separator colon`. The `user@host` must match a user added above; if a
just-added user is refused, restart the app. No `--server-cert-fingerprint`
is needed, because the certificate is public. In KopiaUI: Repository →
Kopia Repository Server, with the same URL, port included. The web UI
(`https://kopia.nas.rtrox.io`) logs in as `KOPIA.server_username` /
`server_password`.

### Monitoring

- **Metrics:** `kopia server start --metrics-listen-addr`, published on
  the apps address, port 51516 (`kopia.nas.rtrox.io:51516`; plain HTTP, no auth; server internals only), scraped
  by the cluster (ScrapeConfig `kopia` in
  `cluster-apps/mini/observability/scrape-configs`). `KopiaServerDown` fires
  when the scrape fails for 15 minutes.
- **Endpoint and certificate:** a blackbox probe of
  `https://kopia.nas.rtrox.io` (module `https_auth`: a 401 from the web UI's
  login counts as up, but it must be TLS). `BlackboxProbeFailed` fires when
  it's down; `BlackboxCertExpiringSoon` when the certificate has less than
  14 days left, which catches a failed Traefik renewal.

### Verification checklist

Run at adoption (December 2026); repeat after a major change to the server or
the ingress.

1. **gRPC through Traefik works.** This is the first thing to prove: Kopia's
   docs only show nginx (`grpc_pass grpcs://`), and Traefik to Kopia is
   untested. Connect a client, run `kopia snapshot create` on a small
   directory, then run a larger one to check that long streams aren't cut
   (the entrypoint's read and write timeouts are off for that reason).
2. **Scheduled snapshots:** set a policy schedule
   (`kopia policy set --global --snapshot-interval=...`) and confirm that it
   runs from KopiaUI on each machine.
3. **Windows VSS:** `kopia policy set <path> --enable-volume-shadow-copy=when-available`.
   This may need KopiaUI or the CLI running as administrator. Check that an
   open file (an Outlook PST, say) backs up.
4. **Restore** by mounting a snapshot (`kopia mount <snapshot-id> <dir>`, or
   Mount in KopiaUI) and copying files out.
5. **Open the repository directly from Garage, without the server:** the
   same `repository connect s3` flags as the server, with a throwaway config
   (step 6's command, with `connect` instead of `create`). Then
   `kopia snapshot list --all`. This is the recovery path if the server is
   gone.

### Off-site copy

`kopia_offsite.tf` and the cluster job `terraform/kopia-offsite`
(`cluster-apps/mini/terraform/kopia-offsite`) copy the repository's raw objects
(Garage bucket `kopia`) to the B2 bucket `nas-rtrox-io-kopia-offsite` nightly at
11:00 UTC (3 AM PST, 4 AM PDT), with
`rclone sync`, so no repository password is involved. The first run is the full
seed. The job reads Garage with its own read-only key (`kopia-offsite`; the
server's key stays the only writer) and refuses to run if the source is empty
or under half the size of the copy, and bounds how many files one run may hide
(about 10% of the copy, at least 100). Doppler `KOPIA_OFFSITE`
(`k8s-at-home/min-ci`, read through the `doppler-ci` store, since CI applies
this stack and holds no write token for `min`) holds both sides; a
healthchecks.io check watches it. This stack writes it: the Garage source key
is its own, the B2 destination key is `foundation`'s
(`nas-rtrox-io-kopia-offsite-2026-12`, read from `KOPIA_OFFSITE_B2_KEY`).

It is a sync, because Kopia maintenance deletes unused pack files and the copy
follows. The bucket has no age-based rule (pack files stay live for years), and
the job's B2 key has no `deleteFiles`, so a deletion is a hide. Retention is
the bucket's versioning: a hidden or overwritten version is deleted 30 days
later (no Object Lock). A bad sync is recoverable for 30 days.

**Gap:** a stolen job key can hide every file in the copy. They stay
recoverable from their versions for 30 days. The job's B2 key is in `min-ci`,
so CI plan jobs can read it; that is no new exposure, since CI can already
decrypt this stack's state.

**Large cleanups and the deadline:** the job doesn't retry (`backoffLimit: 0`),
so `--max-delete` (about 10% of the copy, at least 100) bounds a whole night. A
legitimately large Kopia cleanup makes the job fail, pinging `/fail`, for a few
nights while it catches up 10% at a time. To clear it, check the source, then
run the job once by hand with a higher limit. A first seed that runs past the
6-hour deadline is killed without a `/fail` ping; the next night resumes, and
the missed success ping alerts.

**Restore:** the read-only key is `KOPIA_OFFSITE_RESTORE_BACKBLAZE_BUCKET`
(`hosts-at-home/prd`, written by `foundation`). Use `rclone copy` with rclone's native b2 backend (the
key ID as `account`, the key as `key`) from the B2 bucket back into the Garage
`kopia` bucket (or a new bucket), then point Kopia at Garage as usual
(`repository connect s3`, step 5 above).

To recover from a bad sync, copy the state from before it, which the read-only
key can do: `rclone copy --b2-version-at "<time before the bad sync>"`. This
works for 30 days after the sync hid or overwrote the files.

Untested: connecting Kopia read-only straight to B2's S3-compatible endpoint
(`kopia repository connect s3 --readonly`). Don't use `connect b2`; it's
deprecated in Kopia 0.23.1.

### Left out

- **Per-device freshness:** nothing alerts when a device stops backing up.
  Clients only snapshot while powered on, and a per-device check (an
  after-snapshot action pinging healthchecks.io) would need setting up on
  every machine, so it was left out.
- **Users as code:** users are added by hand.

## NAS exporters (disk health and pool metrics)

`nas_exporters.tf` is one custom app, `nas-exporters`, with two containers on
the apps address (plain HTTP, no auth, nothing secret in them), reached at
`metrics.nas.rtrox.io`:

- **smartctl-exporter** (:9633): S.M.A.R.T. status, attributes, temperature
  and self-test logs for every disk. It is **privileged and root** with `/dev`
  bind-mounted, because smartctl's SG_IO and NVMe admin ioctls need the raw
  device nodes and `CAP_SYS_RAWIO`; mounting `/dev` read-only wouldn't change
  that. It only reads: the weekly short and monthly long self-tests are the
  two TrueNAS cron jobs, not this app.
- **node-exporter** (:9100): root (not privileged), with the host mounted
  read-only. Pool health live from the kernel's ZFS kstats
  (`node_zfs_zpool_state`), every dataset's space (`node_filesystem_*`), ARC,
  load. Network collectors are off (the container is bridge-networked, so they
  would show its own namespace). Root so that statfs works on datasets nested
  under directories the apps user can't search.

No cron job or textfile (owner's choice): everything is live from the two
exporters. The kstats carry no pool size, so "percent full"
(`nas:zpool_used_ratio:estimate`) is estimated as the space every mounted
dataset holds over that plus the pool's free space. Snapshots don't show up in
statfs, so it reads a few points low (3 to 4 on rusty in Dec 2026, with 8.7 TB
of snapshots). Zvols and unmounted or locked datasets are invisible too.

- **Removing a pool on purpose:** `NASPoolMissing` compares with the most
  pools seen in the last 7 days, so it fires (critical) for up to a week.
  Silence it in Alertmanager for 7 days.
- **If zippy fails to import:** the apps live on zippy, so the exporters
  can't run either; only `NASExporterDown` (warning) fires.

The cluster scrapes both (ScrapeConfigs `nas-smartctl`, `nas-node`) and the
PrometheusRule `nas-disks` alerts in
`cluster-apps/mini/observability/scrape-configs/app/`. `critical` alerts
(S.M.A.R.T. failing, a new self-test error, a pool not online, a pool missing)
also reach the phone at normal priority; the rest go to Discord. Disks are
labelled by ID (`--smartctl.scan-device-type=by-id`), so a reboot that swaps
`sda`/`sdb` doesn't move a disk's history.

**Check:** `curl -s http://metrics.nas.rtrox.io:9633/metrics | grep smartctl_device_smart_status`
(one series per disk, 12 expected) and
`curl -s http://metrics.nas.rtrox.io:9100/metrics | grep node_zfs_zpool_state`
(three pools, one series per state, 1 on the current one).

## Rotating a credential

The Cloud Sync B2 key is written to TrueNAS by this stack (`cloud_sync.tf`),
but made by `foundation`: to rotate it, add a second entry with a new date
suffix to `foundation`'s `local.b2_consumer_keys` and point the
`TRUENAS_BACKUP_B2_KEY` and `TRUENAS_BACKUP_BUCKET` entries at it (laptop
apply). Then this stack's next apply replaces the TrueNAS credential (the new
one is created first, the task moves to it, then the old one goes; it's named
after the key ID, so names don't clash). A later `foundation` apply removes
the old key. Editing the key by hand in TrueNAS isn't noticed: the
credential is only compared by key ID (`cloud_sync.tf`). The rest of this
section covers the ACME tokens, which still reach TrueNAS by hand.

Nothing else here reaches TrueNAS by itself: the owner pastes each ACME token into the
TrueNAS UI. So a rotation must keep the old value valid until the new one is
pasted in and proven. **Never `-replace`**: that deletes the old credential
in the same apply, before TrueNAS has the new one. Add a second one instead:

1. **Add**: a second entry in foundation's `truenas_acme_tokens`, and point
   the host's `token` in `truenas_acme_hosts` at it. Apply: one created, the
   Doppler secret updated, nothing deleted.
2. **Paste and prove** it in TrueNAS: issue a throwaway certificate for the
   host's name with that authenticator against Let's Encrypt's staging
   directory (a CSR, then Create ACME Certificate), then delete it. The
   certificate in use is untouched.
3. **Remove** the old entry. Apply: the old one deleted.

For the B2 key, the new key keeps `legacy_api = true` while TrueNAS's rclone
is older than 1.73 (it refuses the key otherwise). After the first apply,
Verify Credential and a Dry Run of the task before removing the old key.

The architecture's `host` module (records, ACME token, backup
bucket) is extracted later; the resources here are keyed by host so `moved`
blocks can carry them into it.

## Credentials (the laptop's, `prd`; CI's are under "In CI")

| Provider | Key | Can |
| --- | --- | --- |
| Cloudflare | `CLOUDFLARE_TRUENAS_TOKEN` (foundation's `truenas_token.tf`) | Zone Read and DNS Write on rtrox.io |
| B2 | the shared provider key (the account key `terraform-backblaze`, made by hand) | everything but `bypassGovernance`. Since Dec 2026 this stack only manages its buckets' settings (no keys), so CI applies with a narrower key (below) |
| Doppler | `DOPPLER_TRUENAS_WRITE_TOKEN` | read and write `hosts-at-home/prd` |
| TrueNAS | `TRUENAS_API_KEY`, `TRUENAS_USERNAME` | the full API key (user terraform, Local Administrator) and its username |
| Garage | `GARAGE_ADMIN_TOKEN` (`tf-at-home/prd`, made by hand) | the `terraform-apply` admin token, scope `*`: every bucket and key |

Not provider credentials (sensitive variables, `secret_vars` in
`stack.tm.hcl`, all made by `foundation`):

| Key | Variable | What |
| --- | --- | --- |
| `CLOUDFLARE_KOPIA_ACME_TOKEN` (`kopia_acme_token.tf`) | `kopia_acme_cloudflare_token` | the DNS-01 token that goes into the NAS ingress app's compose for Traefik: Zone Read and DNS Write on rtrox.io |
| `KOPIA_OFFSITE_B2_KEY` (`b2_keys.tf`) | `kopia_offsite_b2_key` | `{application_key_id, application_key}` of `nas-rtrox-io-kopia-offsite-2026-12` (list, read, write; no delete), written into `KOPIA_OFFSITE` |
| `TRUENAS_BACKUP_B2_KEY` (`b2_keys.tf`) | `truenas_backup_b2_key` | the same shape for `nas-rtrox-io-truenas-backup-locked-2026-12` (list, read, write; no delete; a legacy v1 key), written to TrueNAS |

No stack CI applies creates B2 keys (owner's rule, Dec 2026): a key with
`writeKeys` can mint keys with any capability it lacks, `bypassGovernance`
and `deleteFiles` included, so it's as good as the master key. Until Dec 2026
this stack made these keys itself; they were forgotten (`removed`, never
destroyed) and replaced (the cutover is in `clusters/mini`'s README, "B2
keys").

## Known follow-ups

- The NAS moves back to the house at 172.30.1.12 (its `moves_to`): an
  inventory edit; CI plans and applies it.
- The `nas.rtrox.io` comment (`Main TrueNAs`) keeps its live typo; fix it in
  its own change (an in-place update).
- The backup TrueNAS is off until May 2027: paste its ACME token then
  (rtrox/terraform-record#53).

## In CI

Moved from `laptop-only` to `ci-apply` in Nov 2026. CI's credentials:

| | Plans (`tf-at-home/ci`) | Applies (`ci-apply`) |
| --- | --- | --- |
| TrueNAS | `TRUENAS_API_KEY` and `TRUENAS_USERNAME`: user terraform-ro (Read-Only Administrator); its placeholder secrets don't drift (`cloud_sync.tf`); the Garage app's compose reads back unredacted (checked with `CI_KEYS` after the first apply) | the full key (a Doppler reference to `prd`) |
| B2 | `home-ops-ci-plan-readonly`: list and read buckets, their settings and keys, no files | `home-ops-ci-apply-2026-12` (foundation's `b2_keys.tf`, since Dec 2026; the account key before): `listBuckets`, `readBuckets`, `writeBuckets`, read and write bucket retentions and encryption, `listKeys`. No key, file or delete capability. Account-wide (see "B2 apply key") |
| B2 keys handed on | `KOPIA_OFFSITE_B2_KEY` real (`KOPIA_OFFSITE` is in `min-ci`, which plan jobs read anyway); `TRUENAS_BACKUP_B2_KEY` with the real key ID and a placeholder key (plans compare the credential by key ID only; the real key is still in this stack's state, which PR jobs can decrypt) | both real |
| Cloudflare | `CLOUDFLARE_TRUENAS_TOKEN` = the read-only CI token (foundation's `truenas_ci.tf`) | the real token |
| Garage | `GARAGE_ADMIN_TOKEN` = `ci-plan-readonly` (`GetBucketInfo`, `GetKeyInfo` only), made by hand | `GARAGE_ADMIN_TOKEN` = a same-project reference to `prd`'s `terraform-apply` token (full scope, made by hand) |
| Doppler | `DOPPLER_TRUENAS_WRITE_TOKEN`, read on `hosts-at-home/prd` | read/write |
| Kopia DNS-01 | `CLOUDFLARE_KOPIA_ACME_TOKEN`: the real token (it's in the compose, so plans must see the applied value) | the real token |

- **B2 apply key:** account-wide, not limited to this stack's and
  `clusters/mini`'s buckets: B2's capability docs say `writeBuckets` isn't
  allowed on a bucket-restricted key (its application-key docs say it is;
  untested), and `listKeys`, which the refresh before the Dec 2026 forgets
  needed, is account-level only. **Residual risk, accepted:** a stolen copy
  can, on any bucket in the account, add a lifecycle rule that hides and then
  deletes every file a day later, or make the bucket public. Object Lock
  holds in locked buckets (`k8s-rtrox-io-volsync-store` and
  `k8s-mini-rtrox-io-cnpg-offsite` compliance; this stack's backup bucket,
  `rtrox-tofu-state-history` and `k8s-mini-rtrox-io-secrets-backup`
  governance) until each file's retention runs out. Unlocked buckets in
  home-ops: `nas-rtrox-io-kopia-offsite` (its versions too would go within
  about two days), plus any bucket outside home-ops. Narrowing it (bucket
  restriction, dropping `listKeys` now the forgets are done) is a follow-up,
  to test by creating such a key in the web UI first.
- **Gate:** `tf-ci.sh`'s `TF_GATE_ON_CREATE` sends a plan that creates
  `truenas_cloud_sync` to `tofu-apply-gated` (a create would be unencrypted;
  see `cloud_sync.tf`). Don't approve one.
- **Never the read-only TrueNAS key for an apply:** a state saved after its
  refresh would hold the placeholder, and the next rename would send it.
- **Known gap, accepted:** the plan token on `hosts-at-home/prd` reads every
  host's secrets (the Proxmox API token among them), so every PR plan job can.
- **Known gap, accepted:** the runner's job firewall lets every job reach
  `nas.rtrox.io:443` (`github_runner_allowed_lan`), so a PR job can reach the
  TrueNAS web UI and API unauthenticated (and try passwords), and the
  read-only key it gets sees the whole NAS config.
- **Known gap, accepted:** the Garage RPC secret and metrics token are in
  this stack's state, which PR plan jobs decrypt, and in `hosts-at-home/prd`,
  which their read token reads. The full admin token is not in either: it's
  only in `tf-at-home/prd` and `ci-apply` (a reference), which plan jobs
  don't read. The runner's firewall change for the garagehq provider's admin API
  (originally `nas.rtrox.io:3903`, PR #2352; now the NAS ingress, #2438) is a
  prerequisite for planning this stack, and its first Ansible apply had to come after this stack's apply that
  removed the config admin token (until then the full token was in state, the
  compose and `hosts-at-home/prd`, all CI-readable).
- **Known gap, accepted:** the plan token holds `GetKeyInfo`, and Garage
  scopes are per endpoint, not per parameter. A plan's refresh never sends
  `showSecretKey`, but a PR job's own code could call `GetKeyInfo` with
  `showSecretKey=true` and read every key's secret (Kopia's, mini's).
  Those secrets are in this stack's and clusters/mini's state anyway (both
  CI-decryptable), and in Doppler. The admin
  API is also plain HTTP on the LAN.
- **Known gap, accepted:** the Kopia secrets (repository password, UI and
  control passwords, its Garage key, the DNS-01 token) are in the app's
  compose, so in this stack's state, which PR plan jobs decrypt, and in
  `hosts-at-home/prd` or `tf-at-home/ci`, which they read. The DNS-01 token
  matches `TRUENAS_CLOUDFLARE_TOKEN`'s permissions, which plan jobs already
  read. The repository password opens every backup, so the encryption only
  protects against someone who has Garage's data and not this state.
- Test what CI's keys see from the laptop with `task tf:plan STACK=truenas
  CI_KEYS="BACKBLAZE_APPLICATION_KEY_ID BACKBLAZE_APPLICATION_KEY
  TRUENAS_API_KEY TRUENAS_USERNAME GARAGE_ADMIN_TOKEN CLOUDFLARE_TRUENAS_TOKEN DOPPLER_TRUENAS_WRITE_TOKEN
  CLOUDFLARE_KOPIA_ACME_TOKEN KOPIA_OFFSITE_B2_KEY TRUENAS_BACKUP_B2_KEY"`.

**The state's re-encryption** (once, before the merge that tagged it
`ci-apply`), from that branch, where `task tf:*` already picks the shared
passphrase. Two applies with extra key providers in `TF_ENCRYPTION`, which
OpenTofu merges into the code's `encryption` block:

1. Save under a temporary key provider `next` (the shared passphrase), reading
   with `laptop` (the laptop passphrase, aliased to the metadata key the state
   was written under, `key_provider.pbkdf2.main`). The fallback can't simply be
   the laptop key under `main`'s metadata key: the primary method registers
   that key before it fails, and the fallback's then collides ("Duplicate
   metadata key").
2. Save under `main` (the code's), reading with `next`.

Each apply needs a change to save the state (an unchanged state isn't written):
the first creates `terraform_data.state_encryption`, the second replaces it.
Earlier versions in the B2 state history stay encrypted with
`TOFU_STATE_PASSPHRASE_LAPTOP`, which foundation still uses. Both passphrases
are base64, so they're safe inside the HCL strings.

```sh
(
  laptop="$(doppler secrets get TOFU_STATE_PASSPHRASE_LAPTOP -p tf-at-home -c prd --plain)"
  shared="$(doppler secrets get TOFU_STATE_PASSPHRASE -p tf-at-home -c prd --plain)"
  next_kp="key_provider \"pbkdf2\" \"next\" { passphrase = \"$shared\" }
method \"aes_gcm\" \"next\" { keys = key_provider.pbkdf2.next }"
  unset shared

  # 1: laptop -> next
  export TF_ENCRYPTION="$next_kp
key_provider \"pbkdf2\" \"laptop\" {
  passphrase               = \"$laptop\"
  encrypted_metadata_alias = \"key_provider.pbkdf2.main\"
}
method \"aes_gcm\" \"laptop\" { keys = key_provider.pbkdf2.laptop }
state {
  enforced = true
  method   = method.aes_gcm.next
  fallback { method = method.aes_gcm.laptop }
}
plan {
  enforced = true
  method   = method.aes_gcm.next
  fallback { method = method.aes_gcm.laptop }
}"
  unset laptop
  task tf:apply STACK=truenas || exit 1

  # 2: next -> main
  export TF_ENCRYPTION="$next_kp
state {
  enforced = true
  method   = method.aes_gcm.main
  fallback { method = method.aes_gcm.next }
}
plan {
  enforced = true
  method   = method.aes_gcm.main
  fallback { method = method.aes_gcm.next }
}"
  task tf:apply STACK=truenas -- -replace=terraform_data.state_encryption
)
```

Pass 1 should plan 1 to add (the marker), pass 2 1 to add and 1 to destroy
(the marker's replace), nothing else. If pass 2 fails, the state is readable
with pass 2's `TF_ENCRYPTION`; rerun it. Then, without `TF_ENCRYPTION`,
`task tf:plan STACK=truenas` must say No changes.
