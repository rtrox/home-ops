# NixOS hosts

`flake.nix` declares the repo's NixOS hosts. Today there's one: `devvm`, the
development VM on pve (#2801). It's built from this flake rather than
configured by Ansible, so destroying and recreating it gives the same machine;
only `/home` needs restoring.

| Output | What it is |
| --- | --- |
| `nixosConfigurations.devvm` | The whole machine: base plus `hosts/devvm/toolchain.nix` (toolchain, zsh, home-manager, the `/home` backup timer) |
| `nixosConfigurations.devvm-base` | Only the base (`hosts/devvm/default.nix`): user, SSH keys, static network, guest agent, flakes |
| `packages.x86_64-linux.devvm-image` | `devvm-base` as a qcow2 disk image (BIOS boot), which the proxmox stack imports as a template |

The image holds only the base, which keeps it small, so it only needs
rebuilding when the base changes. Everything else arrives with the first
`nixos-rebuild switch`.

## The image

The `devvm-image` workflow builds the image on every PR that touches `nix/`.
On `main` it publishes the image as a GitHub release (`devvm-image-<commit>`)
with its SHA-512, which the proxmox stack downloads.

Build it locally with:

```sh
nix build ./nix#devvm-image
```

## The VM

`terraform/stacks/proxmox/vms.tf` downloads the release named in
`local.devvm_image` into a template (`nixos-devvm`, 9001) and clones the VM
from it (`devvm`, 130: 4 vCPU, 16 GiB, 120 GiB, no cloud-init). Moving
`local.devvm_image` to a newer release replaces the download and the
template; the VM keeps its disk until it's recreated on purpose. Apply that
bump from the laptop (`task tf:plan`/`tf:apply STACK=proxmox`, with the
DNS excludes from the proxmox README's "Laptop plans"): deleting the
old image needs a privilege CI's apply role doesn't have. Its inventory entry
(`devvms` in `inventory/hosts.yaml`) gives it a DNS name, and
`task inventory:check` fails if the address there differs from the flake's.
The `proxmox` stack registers it in NetBox in the same apply that creates it
(`terraform/stacks/proxmox/netbox.tf`, #2917). It never gets the
`ansible-managed` tag: Ansible doesn't manage it.

## First boot

1. SSH in as `rtrox`, with the same keys as `https://github.com/rtrox.keys`
   (`hosts/devvm/authorized_keys`).
2. Switch to the full configuration:

   ```sh
   sudo nixos-rebuild switch --flake 'github:rtrox/home-ops?dir=nix#devvm'
   ```

3. **Doppler:** a service token you create and enter yourself, scoped to the
   configs the VM's work needs (not `doppler login`, which is the whole
   account). In the repo checkout: `doppler configure set token` with that
   token.
4. **Backups:** add the Kopia user on the NAS
   (`kopia server user add rtrox@devvm`, see
   `terraform/stacks/truenas/README.md`), then connect once:

   ```sh
   kopia repository connect server --url=https://kopia.nas.rtrox.io:443 \
     --override-username=rtrox --override-hostname=devvm
   ```

   The `kopia-home` timer then snapshots `/home/rtrox` hourly. It does nothing
   until the connection exists. The snapshot includes the tokens in `/home`
   (Claude, gh, Doppler, kubeconfig), inside the encrypted repository. Keep
   caches out with a `.kopiaignore` in `/home/rtrox` (`.cache/`,
   `.local/share/mise/`).
5. **Dotfiles:** `chezmoi init --apply`, as on the laptop.
6. **Claude Code:** install it with the native installer
   (`curl -fsSL https://claude.ai/install.sh | bash`), which puts it in
   `~/.local/bin` and keeps it updated. The Nix store is read-only, so a Nix
   package couldn't update itself. Sign in by running `claude` and opening the
   link it prints. Run long sessions inside tmux; the user lingers, so they
   survive logging out.
7. **Remote Control** (starting sessions from your phone or the web): clone
   the repo to `~/home-ops`, then run `claude remote-control` there once in
   a terminal. Answer its two first-run questions: enable Remote Control, and
   trust the folder. Stop it with Ctrl+C, then
   `systemctl --user start claude-remote-control`. From then on the
   `claude-remote-control` user service keeps it running, starting at boot and
   restarting after a crash or a long network outage. Start a session from
   the Claude app's Code tab (under Devices) or claude.ai/code's environment
   selector (under Remote Control); each one gets its own git worktree.
   Anyone signed in to your claude.ai account can start sessions here. They
   start in auto mode; the repo's `.claude/settings.json` ask rules still
   prompt for applies and other gated commands.
   Claude Code's docs say a restarted server brings back the sessions it was
   serving, within about four hours of the stop. After the reboot of
   2026-12-24 it didn't do so on its own; see "Sessions after a reboot". A
   `nixos-rebuild switch` or the nightly upgrade doesn't restart it; run
   `systemctl --user restart claude-remote-control` to pick up a new config
   (it stops with SIGINT, like Ctrl+C; never `kill -9` it). Don't run a
   second `claude remote-control` in `~/home-ops` by hand: the server's
   sessions are archived if another one serves the same folder.
   `journalctl --user -u claude-remote-control` shows its log.
8. **Git and GitHub:** the repo requires signed commits. Generate a dedicated
   SSH key on the VM without a passphrase (sessions started remotely have no
   agent to unlock one), add it on GitHub as an authentication and a signing
   key, set git's `gpg.format = ssh` and `user.signingkey`, then
   `gh auth login`. The key is only this VM's: revoke it on GitHub if the VM
   is lost. It's in the Kopia backups too.
9. **Cluster and hosts:** copy `kubeconfig` and `talosconfig` over. For
   Ansible, the VM's key has to be authorized on the hosts (an Ansible run of
   the users' keys).

## Staying up to date

- **Daily auto-upgrade** (`system.autoUpgrade`, 04:00 plus up to 30 minutes):
  the VM switches to what `main` declares. It reboots only when the kernel or
  initrd changed, and only between 04:00 and 05:30. Terminal
  sessions are resumed afterwards (below), but a running task stops there.
- **Weekly lock update:** Renovate opens a PR every Monday that moves
  `flake.lock` along the release branches. CI builds both configurations
  before it merges, and the next morning's auto-upgrade applies it.
- **Release upgrades** (26.11 to the next release) are a hand-made PR: change
  the branch names in `flake.nix`, lock, and read the NixOS release notes.

## Sessions after a reboot

The `claude-sessions` user service (`hosts/devvm/claude-sessions.nix`) saves
the running Claude Code sessions every minute to
`~/.local/state/claude-sessions/running.json`. After a reboot or a power cut it
waits until Anthropic's API answers (up to about an hour), then resumes each
session that was started in a terminal, in tmux, with its history and Remote
Control on. Claude Code itself restores the permission mode it was in, with one
catch: if `permissions.defaultMode` is ever set in `~/.claude/settings.json`, a
session that was in manual mode comes back in that mode instead.

- **What's lost:** a resumed session is idle. The turn it was in and its
  background tasks don't come back, nor does a session started less than a
  minute before the cut, or while a restore was still running.
- **Closed sessions stay closed**, once the next save has run.
- **Not resumed, only logged:** a session started with flags that a resume
  drops (`--settings`, `--disallowedTools`, ...), since it could come back with
  more access than it had. The log says how to resume it by hand, and
  it's only listed at the first boot after it stopped.
- **Not covered:** background sessions (`claude --bg`, `claude agents`).
- **A session that doesn't come up** is tried again at the next boots, five in
  all.
- **Sessions started from the app** are the Remote Control server's. They're
  only logged, since resuming one here as well could leave two copies of the
  same conversation. To bring one back by hand, run
  `claude --resume <id> --remote-control` in its folder, inside tmux; from then
  on it's a terminal session, and this service resumes it.
- **Check it:** `journalctl --user -u claude-sessions -b` says what happened to
  each session, `tmux ls` lists them, and `before-boot.json` in the same folder
  is the list from before the last boot.

## Security

- **Trust model:** the VM auto-upgrades as root from `main`, so merge rights
  on `nix/` are root on this VM, and on the credentials it holds (Doppler,
  kubeconfig, talosconfig, gh, the signing key). Agents ask the owner before
  merging anything under `nix/` (CLAUDE.md). A PR merges only after CI's
  `nix flake check` passes.

- SSH: keys only, only `rtrox`, no root, no X11 forwarding, three tries. The
  firewall allows port 22 and nothing else. With more than three keys in
  your agent, set `IdentitiesOnly yes` and an `IdentityFile` for this host,
  or sshd stops at three failures.
- sudo: passwordless for `wheel` (as on the other guests), and only `wheel`
  may run it.
- Small kernel hardening (`kptr_restrict`, `dmesg_restrict`, reverse-path
  filtering, no ICMP redirects). `/tmp` is cleared at boot, and the journal is
  capped at 1 GB.

## Break-glass

Root is locked and `rtrox` has no password, so nobody can log in on the
console. If a generation breaks SSH or networking:

1. Open the VM's console in Proxmox (serial). Reboot it from there or with
   `qm reset <vmid>` on pve.
2. GRUB's menu shows on that console: pick the previous generation. Once
   it's up, revert the change on `main`, or the next 04:00 auto-upgrade
   applies it again.
3. If that fails: recreate the VM from the flake (the proxmox stack) and
   restore `/home` from Kopia.

## Changing it

Edit the flake, merge, then on the VM:

```sh
sudo nixos-rebuild switch --flake 'github:rtrox/home-ops?dir=nix#devvm'
```

To roll back, run `sudo nixos-rebuild switch --rollback`, or pick the previous
generation at the boot menu. Generations older than a week are cleaned up.

`flake.lock` pins nixpkgs and home-manager. Update it with
`nix flake update --flake ./nix` in a PR of its own.
