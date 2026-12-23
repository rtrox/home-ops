# ztnet

The ZTNet controller droplet (`ztnet.rtrox.io`, DigitalOcean, Debian 13, public address; Terraform: `terraform/stacks/network/ztnet.tf`). The role makes the host rebuildable: the compose stack, and a nightly encrypted backup to B2. Issue #2555.

Playbook: `ansible/ztnet.yaml` (not in `site.yaml`; `task ansible:ztnet-check`, then `task ansible:ztnet-apply`). Plays, in order: the admin user (`admin-user`, over the first connection), then `secure-ssh`, `geerlingguy.docker` (Docker's own apt repo, no daemon options), `node-exporter` (the container the droplet already runs, on 9100; the DigitalOcean firewall blocks it publicly) and this role.

## What it does

- **The stack** in `/opt/ztnet` (`docker-compose.yml`, root 0640, no secrets; `.env`, root 0600, the secrets), compose project `ztnet`: Postgres 17 (`postgres`), ZeroTier (`zerotier`), ZTNet (`ztnet`) and Caddy (`ztnet-caddy`, Let's Encrypt for `ztnet.rtrox.io`), on the bridge network `app-network` (172.31.255.0/29). Images are pinned by tag and digest (`defaults/main.yaml`; Renovate bumps them, Postgres stays on major 17). The three data volumes keep their live names (`ztnet_zerotier`, `ztnet_postgres17-data`, `ztnet_caddy_data`) and are `external` in the compose file, so applying the role to the live droplet adopts the data, and `docker compose down -v` can't delete it. A changed compose file or `.env` runs `docker compose up -d --wait` (a handler): it recreates only the containers whose configuration changed. Never `down`, never `-v`.
- **Secrets** come from Doppler `ansible/prd` through the environment (`task ansible:*` runs under `doppler run`): `ZTNET` (JSON `{"postgres_password": ..., "nextauth_secret": ...}`, copied from the live compose file by hand; no Terraform stack makes it, since changing either would break the live database or sessions), `ZTNET_BACKUP_BACKBLAZE_BUCKET` (JSON `{application_key_id, application_key, endpoint, bucket}`, from `foundation`) and `ZTNET_BACKUP_PING_URL` (the healthchecks.io ping URL, a plain string; the `ztnet-backup` check and this key are made by the `observability` stack). The play fails before writing anything if one is missing or malformed. Values are never printed (`no_log`, `diff: false`).
- **The nightly backup**: `ztnet-backup.timer` (10:00 UTC, `Persistent=true`, up to 5 minutes of random delay) runs `ztnet-backup.service` (`PrivateTmp=yes`), which runs `/usr/local/sbin/ztnet-backup`:
  - pings healthchecks `/start`, then the URL on success or `/fail` on any failure (through curl's config on stdin, never argv);
  - `pg_dump -Fc` of the `ztnet` database from the `postgres` container (checked with `pg_restore --list`), a tar of the ZeroTier volume (`identity.secret`, `identity.public`, `authtoken.secret`, `controller.d`, `local.conf`, `planet`, `peers.d`; without the pid, port and metrics files), and copies of `docker-compose.yml` and `.env`;
  - encrypts each with age to the post-quantum recipients only (`age_recipients` in the shared `age` role, the same three as the netbox-export and doppler-export jobs, so one identity opens all of them), as `<name>.pq.age`; plaintext exists only in a root-only temp directory, removed on exit;
  - writes `manifest.txt` (file names, sizes, sha256, the date and the Postgres version: no values);
  - uploads all of it with rclone (S3 API) to `<bucket>/ztnet/<YYYY-MM-DD>/`. The B2 key can only list and write under `ztnet/` (no read, no delete), so the job doesn't read back (`--s3-no-check-bucket`, `--s3-no-head`, and `--no-check-dest` when the installed rclone has it; Debian trixie's 1.60 may not): it lists the upload and compares each file's size. The bucket's Object Lock (compliance, 90 days) holds every object; a lifecycle rule hides them after a year.
- **age** is the release binary (`age_version` in the shared `age` role, sha256 checked), since Debian trixie's 1.2.1 has no post-quantum recipients. `rclone` is Debian's package.
- **Root login off**, last (`tasks/ssh.yaml`): `PermitRootLogin no` in an sshd drop-in, only on a run connected as the admin user with sudo verified, and checked with `sshd -T` afterwards. `secure-ssh` keeps `mlkem768x25519-sha256` first in `KexAlgorithms` (post-quantum only).

## Safety checks on a live stack

Before it writes anything into `/opt/ztnet`, the role looks at the host's containers (read-only, also in `--check`):

- If a stack container (`postgres`, `zerotier`, `ztnet`, `ztnet-caddy`, or one labelled with the compose project `ztnet`) exists, all three named volumes must exist and each container must mount the one this role expects; otherwise the run fails. Volumes are created only on a host with no stack container at all (a rebuild).
- If the `ztnet` or `postgres` container exists (running or stopped), the role compares sha256 of its `POSTGRES_PASSWORD` and `NEXTAUTH_SECRET` with Doppler `ZTNET` (inside the command; nothing but `same`/`differ` comes back) and fails naming only the field that differs. Skipped when no container exists.
- **No task that writes into `/opt/ztnet` shows a diff.** The live compose file holds the secrets as literals and `--diff` would print them. `--check` instead prints whether `docker-compose.yml` would change and the rendered file's sha256; read the template in the repo for what it contains.

## First run (bootstrap) and normal runs

First, in NetBox, the owner adds the tag `ansible-managed` to the VM `ztnet.rtrox.io` (the `network` stack sets its role and status `active`, and only the tag `managed-by-terraform`); that is what puts it in the `ztnet` group. Then bootstrap:

The droplet starts with root and keys only. The first run connects as root and stops after creating the admin user:

```sh
task ansible:ztnet-check -- -e ansible_user=root    # dry run: only the admin user step
task ansible:ztnet-apply -- -e ansible_user=root    # creates rtrox (key-only, passwordless sudo), checks key and sudo, ends
task ansible:ztnet-check                             # as rtrox: the full dry run (secrets never shown)
task ansible:ztnet-apply                             # the rest, root login off last
```

The lockout guard: step 1 (the `admin-user` role) must find the admin user's GitHub keys, then asserts the key block and `NOPASSWD` sudo are really in place; the full play runs only over the admin user's own connection (a run with `-e ansible_user=root` ends after step 1), so root login is turned off only after that connection has already worked. **Keep a root SSH session open** through the bootstrap and the first full apply. **Break-glass** if you are locked out: the DigitalOcean **Recovery Console** with a root password reset (Droplet, Access, Reset root password), which works whatever sshd says. The web Droplet Console logging in as root won't work after `PermitRootLogin no`, and with post-quantum-only key exchange an in-browser SSH session as `rtrox` may not connect either.

**Before the first apply**, on the droplet, as root: save `/opt/ztnet/docker-compose.yml` (and any `.env` there) aside, root-only (for example `install -m 0600 /opt/ztnet/docker-compose.yml /root/docker-compose.yml.pre-ansible`), next to a manual `pg_dump -Fc` of the `ztnet` database and a tar of the `ztnet_zerotier` volume. The role replaces the file; this is the way back. Check the running images too (see Notes). The `ZTNET_BACKUP_PING_URL` check already exists (the `observability` stack), so there is nothing to create in healthchecks.io.

After the first apply, run the backup once by hand and check it (**this first manual run is the real test of the B2 upload**: the rclone flags against a list-and-write, prefix-limited key have not been exercised, and a failure there is expected to show up here, not at 10:00): `sudo systemctl start ztnet-backup.service`, `journalctl -u ztnet-backup.service`, the healthchecks check, and the listing under `ztnet/<date>/` in B2.

## Restore

You need: an age identity for one of the recipients, and a B2 key that can read the bucket (the backup key can't; use the owner's). Download `ztnet/<date>/` from the secrets-backup bucket, verify `manifest.txt`'s sha256 values, then decrypt each file:

```sh
age -d -i <identity-file> -o ztnet-postgres.dump ztnet-postgres.dump.pq.age
age -d -i <identity-file> -o zerotier-volume.tar.gz zerotier-volume.tar.gz.pq.age
age -d -i <identity-file> -o docker-compose.yml docker-compose.yml.pq.age
age -d -i <identity-file> -o ztnet.env ztnet.env.pq.age
```

The decrypted files hold secrets (identity.secret, passwords): keep them in a 0700 directory and delete them afterwards. The compose file and `.env` are for reference: the role renders both from Doppler `ZTNET`.

**Rebuild from scratch** (the droplet is gone):

1. Create the droplet: `terraform/stacks/network` (`ztnet.tf`, Debian 13, the firewall in `ztnet_firewall.tf`), and point the public `ztnet` record at its address (`dns` stack, `host_records.tf`). The `network` stack updates the NetBox VM (`ztnet.rtrox.io`, cluster `digitalocean-sfo3`).
2. Bootstrap and apply the role as above (`-e ansible_user=root` first). This installs Docker, writes the stack and starts it with **empty** volumes (a fresh ZeroTier identity and an empty database): stop it before restoring.
3. On the droplet, as root:

   ```sh
   cd /opt/ztnet && docker compose stop ztnet zerotier caddy
   # ZeroTier: replace the fresh state with the backup's. identity.secret is
   # what keeps the network IDs (and every member's controller address).
   zt=$(docker volume inspect --format '{{ .Mountpoint }}' ztnet_zerotier)
   find "$zt" -mindepth 1 -delete
   tar -xzf zerotier-volume.tar.gz -C "$zt"
   # Postgres: the role's password applies (pg_dump -Fc of one database holds
   # no role passwords). --clean drops what ZTNet's first start created.
   docker exec -i postgres pg_restore -U postgres -d ztnet --clean --if-exists --no-owner < ztnet-postgres.dump
   docker compose up -d --wait
   ```

4. Check: `docker exec zerotier zerotier-cli info` prints the same 10-digit address as `identity.public`'s first field; `https://ztnet.rtrox.io` loads and shows the networks and members (Caddy gets a new certificate by itself once the name points at the droplet); members reconnect on their own.
5. Run the role again (`task ansible:ztnet-apply`): on the empty first apply the controller hosted no network, so the metrics step (`self-member.yaml`) was skipped; now that the restore brought the network back, it joins and pins the address.
6. Run `sudo systemctl start ztnet-backup.service` and check the next backup lands.

To rehearse the restore without touching the droplet, load the dump into a throwaway `postgres:17` container on the laptop (`pg_restore --list` first), and compare `identity.public` in the tar with the live one.

## Notes

- **Postgres stays on major 17** (`ztnet_postgres_image`; Renovate bumps it within 17 only). A newer major is the dump and restore in "Postgres major upgrade" below.
- **The ZTNet and Caddy images were `latest` on the droplet.** The role pins the releases current on Dec 15, 2026 (`sinamics/ztnet` 0.8.8, `caddy` 2.11.9). Compare with the running images before the first apply (`docker inspect --format '{{ .Config.Image }} {{ .Image }}' ztnet ztnet-caddy`), and pin the running digests instead if you don't want an upgrade as part of the first apply: ZTNet runs its database migrations on start, which can't be undone.
- **Disk** (10 GB): the play caps the persistent journal at 200 MB (the `journald` role), turns off UFW's logging of blocked packets, and prunes images no container uses after each stack change (the `Prune unused images` handler), so old images from Renovate bumps don't pile up. Before this, old images and an uncapped journal had filled 86% of it.
- **Logging**: each container gets the `json-file` driver with 10 MB x 3 files, so logs can't fill the disk. It is part of the container configuration, so the first apply recreates the containers (about a minute of downtime for the controller, Caddy and ZeroTier; members keep their sessions).
- No resource limits are set in the compose file (the droplet's size isn't in the inventory).
- The droplet isn't in `inventory/hosts.yaml`: it has no private address, site or VLAN, which `task inventory:check` requires. It is a NetBox VM written by the `network` Terraform stack (cluster `digitalocean-sfo3`). See [docs/NETBOX.md](../../../docs/NETBOX.md#cloud-hosts-the-ztnet-droplet).

## Postgres major upgrade

Done once, 15 to 17, on 2026-12-15. A new major can't read the old data directory, so it's a dump and restore into a new volume, and the old volume stays as the rollback. Only the ZTNet UI is down (the ZeroTier controller doesn't use Postgres, so networks keep working). Do the hand steps only once the role change is reviewed, and go straight on to merge and apply: an apply of the old role in between would bring the old container back, and the 10:00 UTC backup fails while `postgres` is absent. On the droplet, as root, in `/opt/ztnet`, after `umask 077` (no command prints a secret):

1. Run the backup (`systemctl start ztnet-backup.service`) for an off-site copy from minutes before.
2. Stop the UI: `docker compose stop ztnet`. Leave the container (don't `rm` it): the role checks Doppler's password against its environment.
3. Dump and count: `docker exec postgres pg_dump -U postgres -Fc ztnet > /root/ztnet-pgOLD.dump`, check it with `pg_restore --list`, and save an exact `count(*)` per table (not `pg_stat` estimates) to a file.
4. Remove the old container (`docker compose stop postgres && docker compose rm -f postgres`); its volume stays. The role refuses to run while `postgres` mounts a volume other than `ztnet_volume_postgres`, which is why the container goes first.
5. `docker volume create ztnet_postgresNEW-data`. Start a throwaway container of the new image on it with plain `docker run --name pgNEW-restore` (never `docker compose run`: its labels would make the role take it for `postgres`), `-e POSTGRES_DB=ztnet` and `-e POSTGRES_PASSWORD` with no value, from a subshell that sources `.env` and exports `POSTGRES_PASSWORD="$ZTNET_POSTGRES_PASSWORD"` (`--env-file .env` would keep the quotes, and a typed value lands in argv). pg_dump carries no role passwords, so this is the password the new cluster gets. Wait for `pg_isready -h 127.0.0.1` (the image's init server listens on the socket only), then `pg_restore -U postgres -d ztnet --exit-on-error --single-transaction`, compare the counts with step 3, run `ANALYZE`, `docker stop -t 60` and `docker rm` it, and check `docker ps -a --filter volume=ztnet_postgresNEW-data` lists nothing: two servers on one data directory corrupt it.
6. Change `ztnet_postgres_image` and `ztnet_volume_postgres` here and the Renovate major in `.github/renovate/allowedVersions.json5`, merge, and `task ansible:ztnet-apply`: it starts Postgres on the restored volume and the UI (ZTNet's migrations find nothing to do).
7. Check `docker logs ztnet` (no pending migrations, no auth errors), the UI login and the counts. If ZTNet can't log in to the database, set the password interactively: `docker exec -it postgres psql -U postgres -c '\password postgres'`. After a quiet week, `docker volume rm` the old volume and delete the dump and count files.

Rollback before step 7's cleanup: revert the change, `docker compose rm -sf postgres`, and apply: the old container comes back on the untouched old volume. It loses every ZTNet change made since the dump (a newer major's dump doesn't restore into an older one), and it pulls the old image again (the prune handler removed it).

## Metrics

`tasks/self-member.yaml` makes the controller join its own network so the
cluster's Prometheus can scrape the droplet's node-exporter (9100, host network).

- **What joins:** the `zerotier` container's node. The network is discovered from the controller API (it must host exactly one; `ztnet_self_network_id` overrides), joined with `zerotier-cli join` if not listed, then authorised and pinned to `ztnet_self_zt_address` (10.121.15.2) through the API from the host. A second run changes nothing; `--check` only reads.
- **Name:** `ztnet.zt.rtrox.io`, written by the `dns` stack (its `ztnet_zerotier_address` must match `ztnet_self_zt_address`).
- **Forwarder:** the compose service `metrics-forward` (socat, in the zerotier container's network namespace) listens on 9100 on every address of that namespace, and accepts only `ztnet_metrics_allowed_sources` (one network: socat's `range=`; mini's nodes, since Prometheus traffic is SNATed to them), then passes to node-exporter on the bridge gateway. It doesn't bind the ZeroTier address, so it starts before the join (the compose apply waits for it). It keeps the namespace it started in: if `zerotier` is restarted outside compose (a crash, `docker restart`), restart `metrics-forward` too; the `ZTNetDropletUnreachable` alert (#2807) catches a forwarder left behind.
- **UFW:** tcp 9100 from the bridge subnet only. The DigitalOcean cloud firewall never sees ZeroTier traffic (it is encapsulated in 9993/udp).
- **Restore:** the backup's `controller.d` carries the member record, so a restored controller keeps the address.

## Swap

The droplet has 512 MB and no swap of its own. Steady state fits, but apt and
image pulls during an Ansible run don't: on Dec 15, 2026 one check run made the
kernel OOM-kill ZTNet's web UI six times. `tasks/swap.yaml` (run from
`ztnet.yaml`'s pre_tasks, before any apt work) adds a 1 GB `/swapfile` with
`vm.swappiness = 10`, for those peaks only. If ZTNet itself starts swapping in
normal use (watch node-exporter's swap metrics), resize the droplet instead
(`s-1vcpu-1gb`, about $2.40 a month more with backups).

The swap tasks are tagged `swap`. On a host without swap, create it alone
first (`task ansible:ztnet-apply -- --tags swap`), since a check run creates
nothing and would hit the same memory peak. Changing `ztnet_swap_size_mb`
later doesn't resize an existing `/swapfile`: `swapoff`, remove it and re-run.
