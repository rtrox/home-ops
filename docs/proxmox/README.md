# Proxmox host (`pve.rtrox.io`)

Single Proxmox VE node at `172.21.1.21`. Managed with Ansible (`ansible/proxmox.yaml`, role
`proxmox`); VMs are defined in Terraform (`terraform/stacks/proxmox`).

## Hardware

Intel NUC10i5FNK (i5-10210U, 4C/8T, VT-x), 64 GB RAM, one 512 GB Samsung NVMe, one gigabit NIC.
No second drive: the slim chassis has no 2.5" bay, so assume no extra storage. A 2242 SATA M.2 may
fit a second slot; unverified.

## Layout and decisions

| Item | Choice |
| --- | --- |
| Install | Proxmox VE 9.x on Debian 13, `no-subscription` repo, standalone node |
| Disk | LVM-thin on the NVMe: `root` 96 GB, `data` thin pool (VM disks), swap 8 GB |
| VM disks | `local-lvm` (local NVMe, independent of the NAS) |
| Backups | Nightly vzdump to NFS (`truenas-nfs` = `nas.rtrox.io:/mnt/rusty/proxmox-nfs`), in Terraform (`terraform/stacks/proxmox/backups.tf`) |
| Host config backup | Nightly, encrypted, to B2 (Ansible `proxmox` role, `host-backup` tag); see [Restoring the host](#restoring-the-host) |
| NFS export | allowed host `172.21.1.21`, mapall to a dedicated `proxmox` user |
| Removed | TrueNAS iSCSI plugin and apt repo, enterprise repos, the old `restreamer` VM |
| DNS on the host | The apartment Pis: the keepalived VIP, then ns3 and ns4 (Ansible `proxmox` role, `dns` tag); never a VM on this host (dns-a1 was one, retired 2026-12-17). Was `1.1.1.1` |
| Subscription popup | Hidden by a patch that an apt hook reapplies after upgrades |

## Access

- Named admin user with sudo and the GitHub keys; SSH is key-only, root by key only.
- Web UI login uses the admin user (realm *Linux PAM*), Administrator role, with TOTP.
- The admin username is deliberately not written in this repo; see `ansible/CLAUDE.md`.

## Backups of the host itself

vzdump saves the VMs, not the host. `pve-host-backup.timer` (09:00 UTC) uploads
three files and a manifest to `pve-host/<date>/` in the secrets-backup bucket on
B2, age-encrypted to the same recipients as the NetBox and Doppler exports:

| File | Contents |
| --- | --- |
| `config.db.pq.age` | Proxmox's database: everything in `/etc/pve` (VM configs, storage, users, tokens, jobs, notifications, certificates) |
| `host-files.tar.gz.pq.age` | `/etc`, with `/etc/pve` as plain files, and `/root/.ssh` |
| `system.txt.pq.age` | Partition table, LVM layout, versions, package list |

Nothing can delete an upload in its first 90 days (Object Lock), and the bucket's
lifecycle rule removes it after about 13 months. The host's key can't read or
delete. The healthchecks.io check `pve-host-backup` alerts when a run
fails or doesn't happen by 11:00 UTC. To run it now:
`sudo systemctl start pve-host-backup`.

Two things about the VM backup's check, `pve-backup`: "Run now" in the web UI
doesn't ping it (Proxmox sends no job id then), and a check that is already down
doesn't alert again until it has recovered.

## Metrics

Ansible (`proxmox` role, tag `metrics`) installs Debian's
`prometheus-node-exporter` on port 9100 for mini's Prometheus. It answers only
mini's nodes and the host over loopback (`127.0.0.1`): the limit is `IPAddressDeny`/`IPAddressAllow`
in the unit's drop-in, not a firewall rule, so a refused client times out.
The collectors that publish MAC addresses and the drive's serial number are
off, and the play fails if either appears.

`pve-host-metrics.timer` runs a script every 5 minutes that adds what
node-exporter can't see: how full the LVM thin pool is (`pve_thin_pool_*`) and
drive health from `smartctl` (`pve_disk_*`). If one part fails, its last
numbers stay and `pve_host_metrics_last_success_timestamp_seconds` stops
moving; look at `journalctl -u pve-host-metrics`.

The alerts are the `pve-host` rules in
`cluster-apps/mini/observability/scrape-configs/app/prometheusrule.yaml`. A
failing drive, or VM storage or the root disk over 90%, goes to the phone; the
rest go to Discord only.

## Firewall

Proxmox's own host firewall, configured by Ansible (`proxmox` role, tag
`firewall`, issue #2135). **It is written switched off**: the play writes the
rules with `enable: 0`, which filters nothing, and only turns it on when
`proxmox_firewall_enable` is true, which is done with the runbook below.

- **Backend:** `pve-firewall` (iptables), Proxmox VE's default. The nftables
  `proxmox-firewall` is opt-in (`nftables: 1` in `host.fw`); the role never
  sets it.
- **Files:** `/etc/pve/firewall/cluster.fw` (options, the `local_network`
  alias, the ipsets) and `/etc/pve/nodes/pve/host.fw` (the rules, plus one
  option), rendered whole from `roles/proxmox/templates/`. Each is written to a
  temporary file and renamed, as Proxmox's own tools do. Changes made in the
  web UI or with `pvesh` are overwritten by the next apply.
- **Policy:** input DROP, output ACCEPT (so NFS to the NAS, DNS, NTP, apt and
  the B2 uploads are untouched; their replies are `ESTABLISHED`).
- **Allowed in**, besides loopback, established and related traffic, IGMP and
  ICMP errors (types 3, 4, 11), which Proxmox always accepts:

  | From | To |
  | --- | --- |
  | ipset `management` | 22/tcp (SSH), 8006/tcp (web UI, API), ICMP echo (ping) |
  | ipset `management` (Proxmox's built-in rules, can't be removed) | 3128/tcp (SPICE), 5900-5999/tcp (VNC console), 60000-60050/tcp (migration; nothing listens on a single node) |
  | ipset `mini-nodes` | 9100/tcp (node-exporter; its unit filter also limits it) |

- **`management`** is built from the inventory: the trusted VLAN of the host's
  site (NetBox, `172.21.0.0/16` today), the runner, the devvm (NetBox role
  `devvms`) and mini's nodes. The hosts are inside the VLAN today; they are
  listed so they keep access if that entry narrows. The laptop is in it through
  the trusted VLAN. **`mini-nodes`** is mini's three nodes (the Prometheus
  scrape and the blackbox ICMP probes come from them: pod traffic is SNATed to
  the node).
- **`local_network`:** Proxmox always adds the `local_network` alias to
  `management` (in `PVE::Firewall::compile`), and by default auto-detects it as
  the routed subnet holding the host's address (`pve-firewall localnet` shows
  it). The role pins it to the host's own address, so that automatic entry adds
  nobody and `management` is exactly the list above. No corosync rules exist
  (single node, no `corosync.conf`).
- **VM traffic is not filtered.** The VMs' NICs have the firewall off
  (`terraform/stacks/proxmox/vms.tf` sets no `firewall`; bpg's default is
  false), so no VM chains, ipfilters or ebtables MAC filters exist. Once the
  firewall is on, `pve-firewall` sets `bridge-nf-call-iptables`, so bridged VM
  packets pass iptables' FORWARD chain, where its only rule for NICs without a
  firewall is to drop what conntrack calls INVALID; `host.fw` sets
  `nf_conntrack_allow_invalid: 1` to keep that off (the host's own input still
  drops INVALID). The VMs' flows are conntracked from then on (the table is
  sized by pve-firewall's default `nf_conntrack_max`, 262144). Forward rules
  and `policy_forward` only exist in the nftables backend; none are set.
- **IPv6:** no IPv6 rules. Proxmox applies the same DROP policy to IPv6, with
  NDP allowed (`ndp`, default on); `management` has no IPv6 entry, so SSH and
  the web UI are IPv4 only. The apartment has no routed IPv6 prefix in the
  inventory; check `ip -6 addr show scope global` on the host before enabling.

**Preview.** `pve-firewall compile` prints nothing while the firewall is off,
so the role ships `pve-fw-preview`: Proxmox's own parser, compiler and
simulator on two files, with `enable` set in memory only. It prints the
ipsets and the IPv4 and IPv6 chains, simulates packets and fails on any
warning or wrong verdict: from each management host TCP 22, 8006 (accepted),
9100 (accepted from mini's nodes only), ICMP echo-request (accepted) and UDP 53
(dropped); from an outside address the same ports, ping and UDP 53 to the host
(dropped) and TCP 22, 53, 443, UDP 53 and ping through to a VM (accepted). The
play runs it on the wanted files before writing, in `--check` too, and stops if
it fails. On the host, for the live files:
`sudo pve-fw-preview /etc/pve/firewall/cluster.fw /etc/pve/local/host.fw`.
What it can't show: the simulator has no connection tracking (every packet is
new, so replies to the host's own connections aren't simulated) and does IPv4
only, so the IPv6 chains are printed but not simulated.

**Metric:** `pve-host-metrics` (every 5 minutes) writes
`pve_firewall_enabled{backend="pve-firewall"}`, 1 or 0 from
`pve-firewall status`. There is no alert on it yet: the warning
(`pve_firewall_enabled == 0` for 30m, severity warning, Discord only) goes in the
`pve-host` PrometheusRule in the same PR that sets `proxmox_firewall_enable:
true` (runbook step 9), since until then 0 is the intended state.

**Adding an address:** add the host to NetBox and to one of the sources (see
`roles/proxmox/defaults/main.yaml`), or add `{cidr, comment}` to
`proxmox_firewall_management_extra`, then check and apply with
`--tags firewall`.

### Enabling it (runbook)

Every step that writes is the owner's to approve, command by command. Pick a
time **outside the backup windows**: the nightly vzdump job starts at 21:00
Pacific (allow it an hour or two to finish; `pvesh get /cluster/tasks` shows a
running one) and the host-config backup at 09:00 UTC (01:00 Pacific in winter),
since a rollback or a lockout in the middle of either would fail that night's
backup.

1. **Dry run:** `task ansible:proxmox-check -- --tags firewall`. Read the diff
   and the simulated packets (every line `ok`).
2. **Write it off:** `task ansible:proxmox-apply -- --tags firewall`
   (`enable: 0`, nothing changes on the wire).
3. **Check again:** a second `task ansible:proxmox-check -- --tags firewall`
   right after must show no firewall diff (no "Print the firewall diff" output,
   nothing changed). If it still shows one, the comparison is wrong and every
   enabled run would re-arm the rollback: stop and fix that first.
4. **Checks on the host**, read-only:
   - `sudo pve-firewall localnet` says `using user defined local_network: 172.21.1.21`;
   - `sudo pve-fw-preview /etc/pve/firewall/cluster.fw /etc/pve/local/host.fw` passes;
   - `findmnt -t nfs,nfs4 -o TARGET,FSTYPE,OPTIONS` for `truenas-nfs`:
     `vers=4.1` or `vers=4.2` needs no inbound rule (callbacks ride the
     client's own connection); `vers=4.0` works but loses its callback
     channel, so only delegations are lost (no rule needed, note it);
     `vers=3` needs the NAS's lock callbacks (lockd, statd) let in: stop and
     add a rule first;
   - `grep -l 'firewall=1' /etc/pve/qemu-server/*.conf` prints nothing;
   - `ip -6 addr show scope global`: note whether the host has IPv6 at all.
5. **Open two SSH sessions** to pve and leave the second one idle until the end.
6. **Enable**, with a longer window for the first time:
   `task ansible:proxmox-apply -- --tags firewall -e proxmox_firewall_enable=true -e proxmox_firewall_rollback_minutes=20`.
   The play first arms the rollback, a transient timer
   (`systemd-run --collect --unit=pve-fw-rollback --on-active=20min /usr/bin/pvesh set /cluster/firewall/options --enable 0`;
   `systemctl list-timers pve-fw-rollback.timer` shows it), then writes
   `host.fw` and `cluster.fw`, waits for `pve-firewall status` to say
   `enabled/running`, logs in again over a new SSH connection and fetches
   `https://pve.rtrox.io:8006/` from the laptop. If any of that fails, leave it:
   the timer switches the firewall off 20 minutes after it was armed.
   If the checks below need more time, re-arm by hand from the second
   session before it fires. Arm the new timer under its own name first, and
   stop the old one only once the new one is listed, so there is never a
   moment without a rollback:

   ```sh
   sudo systemd-run --collect --unit=pve-fw-rollback-rearm --on-active=20min /usr/bin/pvesh set /cluster/firewall/options --enable 0
   systemctl list-timers 'pve-fw-rollback*'
   sudo systemctl stop pve-fw-rollback.timer
   ```

   The final step below then stops `pve-fw-rollback-rearm.timer` too.

7. **Within that window**, check, from the laptop:
   - a brand-new SSH session: `ssh pve.rtrox.io true`;
   - `curl -sI https://pve.rtrox.io:8006`;
   - a runner job reaching 8006: re-run the last `terraform-plan` job that
     planned `proxmox` (`gh run rerun <run id> --job <job id>`), or any PR
     touching `terraform/stacks/proxmox/`;
   - mini's Prometheus: `up{job="scrapeConfig/observability/pve-node"} == 1`
     after the next scrape, and the blackbox ICMP probe of `pve.rtrox.io`
     succeeding (`probe_success`);
   - the VMs: the runner job above, and `task dns:check-internal-zone`
     (the Knot primary's transfers).
8. **Only then**, from the second SSH session:
   `sudo systemctl stop 'pve-fw-rollback*.timer'`, and check
   `systemctl list-timers 'pve-fw-rollback*'` lists nothing.
9. **Make it stick:** one PR setting `proxmox_firewall_enable: true` in
   `inventory/group_vars/proxmox.yaml` and adding the `PVEFirewallDisabled`
   warning (`pve_firewall_enabled{job="scrapeConfig/observability/pve-node"} == 0`
   for 30m, severity warning) to the `pve-host` group in
   `cluster-apps/mini/observability/scrape-configs/app/prometheusrule.yaml`.
   Until it merges, a plain `task ansible:proxmox-apply` switches the firewall
   off again.

From then on, any apply that changes either file arms the timer again before
writing (with the default 10 minutes), and ends by reminding you to repeat
steps 7 and 8. An apply that changes nothing arms nothing.

**Rolling back by hand:** `sudo pvesh set /cluster/firewall/options --enable 0`
from any session that still works (or the host's own console), then set
`proxmox_firewall_enable` back to false. pve-firewall reloads within about 10
seconds and removes its chains. The rollback rewrites `cluster.fw` in Proxmox's
format, so the next check shows a diff; the next apply puts the file back.
The timer is transient: a reboot inside the window cancels it and the firewall
stays on, so don't reboot until step 8 is done.

## Restoring the host

For a dead boot disk. These steps haven't been rehearsed on a spare machine.

1. Install the same major Proxmox VE version, with the hostname `pve`, the
   address above and the default LVM-thin layout.
2. On another machine, download `pve-host/<date>/` with a B2 key that can read
   the bucket (the owner's), check the sha256 values in `manifest.txt`, then
   decrypt each file: `age -d -i <identity-file> -o config.db config.db.pq.age`
   (age 1.3 or newer; Debian 13's own package is too old).
   They hold private keys and password hashes: delete them when done.
3. Copy `config.db` to the host as `/root/config.db`, then put it in place, as
   root:

   ```sh
   systemctl stop pve-cluster &&
     mkdir -p /root/pve-cluster.new &&
     mv /var/lib/pve-cluster/config.db* /root/pve-cluster.new/ &&
     install -m 0600 /root/config.db /var/lib/pve-cluster/config.db &&
     systemctl start pve-cluster
   ```

   `ls /etc/pve` then shows the old configuration.
4. From `host-files.tar.gz`, copy back only what you need, rather than all of
   `/etc`: `network/interfaces` (check the NIC's name first), `hosts`, and the
   `ssh/ssh_host_*` keys. Reboot.
5. The VM configs are back but their disks aren't. Restore each VM over its
   config: `qmrestore <backup> <vmid> --storage local-lvm --force`, with the
   backup names from `pvesm list truenas-nfs --content backup`. Start with
   `knot-primary`, and start each one with `qm start <vmid>`. The templates are
   in the same backups (don't start those).
6. Run Ansible for the rest. The admin's Linux account doesn't exist yet, so
   connect as root the first time:
   `task ansible:proxmox-apply -- -e ansible_user=root -e proxmox_ssh_harden=false`.
   Check that the admin can log in by key, then run
   `task ansible:proxmox-apply` with hardening on. Set the admin's password again
   by hand (`passwd`), since the web UI login uses it.

If only one setting is lost, step 2 is enough: `/etc/pve` is in
`host-files.tar.gz` as readable files.

## Still to do

WebAuthn; enabling the firewall (written off; [runbook](#enabling-it-runbook));
remote access; drop root key login.
