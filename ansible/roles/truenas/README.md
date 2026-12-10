# truenas role

Basics for `nas.rtrox.io` (TrueNAS SCALE): the admin user's authorized keys and key-only SSH.
Playbook: `ansible/truenas.yaml` (`task ansible:truenas-check`, then `task ansible:truenas-apply`).

## What it does not do

Ansible never configures TrueNAS itself. The `truenas` Terraform stack owns datasets, apps, shares,
cloud sync and the network through the API, and TrueNAS's middleware owns the OS (shell edits are
unsupported and wiped on update). So the role never runs apt, never edits files under `/etc` and
never touches systemd units. Every change goes through `midclt call ...`, read first and updated
only on a difference (check mode reports and calls nothing but reads).

## What it does

- **Keys** (`tasks/keys.yaml`): `user.query` for the admin user (`truenas_admin_user`, default the
  connecting `ansible_user`), then `user.update` with `sshpubkey` = the existing keys plus the
  GitHub keys that are missing (compared by type and key body). **Existing keys are never removed**,
  so the key a run connects with can't be dropped; remove a stale key by hand in the UI. The GitHub
  account is the NetBox config context key `proxmox_ssh_github_username` of the NAS device (the
  same host var the Proxmox role reads; never in git).
- **SSH settings** (`tasks/ssh.yaml`): `ssh.config`, then `ssh.update` for the fields that differ in
  `truenas_ssh_settings` (default `passwordauth: false`). Lockout guard: nothing changes unless the
  admin user holds at least one key after the key step.
- **Root login** is only asserted, not changed: the switch's field name differs between TrueNAS
  releases (`rootlogin` on older ones, `adminlogin` in newer), and the role doesn't guess. Every check
  run prints `REPORT ssh.config <field>=<bool>` lines; once you've read the right name, add it to
  `truenas_ssh_expect` (for instance `{rootlogin: false}`), and the play fails if it ever differs.
  A name that doesn't exist in `ssh.config` fails the play. Verify against the API docs of the
  installed release (`ssh.update`).

## Bootstrap (by hand, once)

1. In the TrueNAS UI create the admin user matching `ansible_user` (`rtrox`): a home directory, shell
   `bash`/`sh`, **Allow all sudo commands with no password**, and at least one SSH public key (paste
   it). The play uses `become` for `midclt`, DMI and the fact play's serial.
2. System > Services: turn SSH on (start automatically). Confirm `ssh rtrox@nas.rtrox.io` works with
   the key.
3. In NetBox, on the NAS device: role slug `truenas`, tag `ansible-managed`, status `active`, config
   context `{"proxmox_ssh_github_username": "<github account>"}`.
4. `task ansible:truenas-check`, read the REPORT lines and the diff, then `task ansible:truenas-apply`.
   `task netbox:facts-check` then covers the NAS too.

Not in `site.yaml` or `upgrade.yaml`: those target specific groups (`pis`, `dns`, ...). `truenas` is not
in `preflight_required_groups`, so an offline or untagged NAS stops nothing else.
