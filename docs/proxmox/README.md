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

WebAuthn; firewall; remote access; drop root key login.
