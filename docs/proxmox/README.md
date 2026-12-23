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

The bucket's Object Lock keeps each upload for 90 days, and the host's key can't
read or delete. The healthchecks.io check `pve-host-backup` alerts when a run
fails or doesn't happen by 11:00 UTC. To run it now:
`sudo systemctl start pve-host-backup`.

Two things about the VM backup's check, `pve-backup`: "Run now" in the web UI
doesn't ping it (Proxmox sends no job id then), and a check that is already down
doesn't alert again until it has recovered.

## Restoring the host

For a dead boot disk. These steps haven't been rehearsed on a spare machine.

1. Install the same major Proxmox VE version, with the hostname `pve`, the
   address above and the default LVM-thin layout.
2. On another machine, download `pve-host/<date>/` with a B2 key that can read
   the bucket (the owner's), check the sha256 values in `manifest.txt`, then
   decrypt each file: `age -d -i <identity-file> -o config.db config.db.pq.age`.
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
   `knot-primary`. Terraform can rebuild a
   template that has no backup.
6. `task ansible:proxmox-check`, then `proxmox-apply`, for the rest.

If only one setting is lost, step 2 is enough: `/etc/pve` is in
`host-files.tar.gz` as readable files.

## Still to do

WebAuthn; firewall; remote access; monitoring and alerts (disks, memory);
drop root key login.
