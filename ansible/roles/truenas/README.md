# truenas role

Basics for `nas.rtrox.io` (TrueNAS): the admin user's authorized keys and key-only SSH.
Playbook: `ansible/truenas.yaml` (`task ansible:truenas-check`, then `task ansible:truenas-apply`).

## What it does not do

Ansible never configures TrueNAS itself. The `truenas` Terraform stack owns datasets, apps, shares,
cloud sync and the network through the API, and TrueNAS's middleware owns the OS (shell edits are
unsupported and wiped on update). So the role never runs apt, never edits files under `/etc` and
never touches systemd units. Every change goes through `midclt call ...`, read first and updated
only on a difference (check mode reads, then reports "would change" lines and calls no update).

## What it does

- **Keys** (`tasks/keys.yaml`): `user.query` for the admin user (`truenas_admin_user`, default the
  connecting `ansible_user`), then `user.update` with `sshpubkey` = the existing keys plus the
  GitHub keys that are missing (compared by type and key body; an option prefix like `from="..."`
  on an existing line is ignored; only `ssh-`, `ecdsa-` and `sk-` lines from GitHub count).
  **Existing keys are never removed**, so the key a run connects with can't be dropped; remove a
  stale key by hand in the UI. The play refuses to write unless the user already has a non-empty
  `sshpubkey` (the bootstrap puts one there). The GitHub account is the key
  `proxmox_ssh_github_username` in the NAS device's NetBox config context (the same host var the
  Proxmox role reads; never in git).
- **SSH settings** (`tasks/ssh.yaml`): `ssh.config`, then `ssh.update` for the fields that differ in
  `truenas_ssh_settings` (default `passwordauth: false`). Lockout guard: nothing changes unless the
  admin user holds a key and the run isn't connecting with a password (`ansible_password` and
  `ansible_ssh_pass` undefined). **`passwordauth: false` is global: it covers every TrueNAS user,
  including the built-in `truenas_admin`**, which then can't SSH by password (it stays the
  UI/break-glass account, as TrueNAS ships it).
- **BMC** (`tasks/bmc.yaml`, tag `bmc`): the Supermicro BMC's LAN settings through `ipmi.lan.query`
  and `ipmi.lan.update` (the middleware drives `ipmitool lan` in-band, so no BMC password). It pins
  the BMC static at the NAS device's **OOB IP in NetBox** (host var `oob_address`), with the netmask
  from its prefix and the gateway from the **management VLAN's router** in `inventory/sites.yaml`
  (the host's `site`; `truenas_bmc_gateway` can override it). The play fails unless the OOB IP is in
  that VLAN's network with the same prefix length and is not the router, the network or broadcast
  address or inside the VLAN's DHCP range. It updates only on a difference (check mode prints
  "would change BMC channel ..."), keeps the current VLAN tag and leaves the password untouched,
  and reads the channel back afterwards, failing if it isn't the wanted static. The update always
  also sets `lan set access on`, MD2/MD5 authentication for the user, operator, admin and callback
  levels, ARP respond and generate, and re-enables user 2 (Supermicro ADMIN). The raw
  `ipmi.lan.query` holds MAC addresses, so those tasks are `no_log` and only the address fields are
  kept. Skipped when the device has no OOB IP. Why:
  core infra never depends on DHCP, and the BMC, left on DHCP, lost its router lease at the Kea
  cutover (2026-12-15) and came up on a pool address.
- **Root login** is checked on the root user itself, which works on every release: `user.query` for
  `root` (`ssh_password_enabled`, `password_disabled`, `sshpubkey`). The play fails if root has
  password SSH enabled, and reports (never prints a key) whether root has keys. It doesn't change
  root. `truenas_ssh_expect` can additionally assert other `ssh.config` fields; a name the release
  doesn't have fails the play. Every run prints the boolean `ssh.config` fields (`REPORT ...`).

## Bootstrap (by hand, once)

1. In the TrueNAS UI create the admin user matching `ansible_user` (`rtrox`, or an existing admin
   account named in the config context key `ssh_user`, step 3): its home directory
   lives under a pool (`/mnt/<pool>/...`), shell `bash`/`sh`, **Allow all sudo commands with no
   password** (the repo convention; the fact play also needs root for DMI serials), and at least
   one SSH public key (paste the one you connect with). Keep `truenas_admin` as the UI/break-glass
   account. (`system.dmidecode_info` might one day replace the sudo need for DMI; unverified.)
2. System > Services: turn SSH on (start automatically). Confirm `ssh <that user>@nas.rtrox.io` works
   with the key.
3. In NetBox, on the NAS device: role slug `truenas`, tag `ansible-managed`, status `active`, and
   **add** the key `proxmox_ssh_github_username` (and `ssh_user`, the SSH account Ansible connects
   as, when it isn't `rtrox`) to the existing Local Config Context Data, **keeping `app_address`**
   (replacing the context breaks the github-runner role, which reads it), so it reads
   `{"app_address": "172.21.1.13", "proxmox_ssh_github_username": "<github account>", "ssh_user": "<nas admin>"}`.
4. `task ansible:truenas-check`, read the output, then `task ansible:truenas-apply`.
   `task netbox:facts-check` then covers the NAS too.

## What tagging the NAS changes

- `auto_upgrade_slot` counts hosts outside `unmanaged`, sorted: the NAS (`nas`) sorts before `ns1`,
  so the hosts after it (ns1 to ns4) move 30 minutes later at their next apply.
- `task netbox:inventory-diff` flags the NAS until `inventory/hosts.yaml` moves it out of
  `unmanaged` (a separate, owner-merged change).
- The fact play now includes the NAS.

Not in `site.yaml` or `upgrade.yaml`: those target specific groups (`pis`, `dns`, ...). `truenas` is not
in `preflight_required_groups`, so an offline or untagged NAS stops nothing else; instead `truenas.yaml`
fails itself unless the group has exactly one host.
