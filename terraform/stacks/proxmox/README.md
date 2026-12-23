# proxmox

The Proxmox VE host `pve.rtrox.io`: its ACME DNS plugin (`acme.tf`), the VM
templates and the VMs cloned from them (`vms.tf`: the runner, knot-primary,
devvm), their nightly backup job (`backups.tf`), the VMs' entries in NetBox
(`netbox.tf`, #2917) and their records in the internal zone (`dns.tf`, #2919).

Tags `ci-apply` and `ci-apply-gated`: CI applies it after merge, and every apply
waits for the owner's approval in `tofu-apply-gated`. CI never applies a change
to the runner's own VM (the apply job refuses it): apply that from the laptop.
The backup job is laptop-applied too: the ci-apply token lacks
`Datastore.Allocate`, which Proxmox needs to edit one (see `backups.tf`).

## Providers and credentials

- `bpg/proxmox`: `PROXMOX_VE_API_TOKEN` from `hosts-at-home` (`PVE_TERRAFORM_API_TOKEN`).
  CI's plan token is read-only (PVEAuditor), so PR plans and drift skip the ACME
  plugin (`ci-plan-exclude.txt`); the post-merge plan-full job and the apply job
  plan the full stack with the ci-apply token.
- `e-breuninger/netbox` 6.0.1: reads `NETBOX_API_TOKEN` itself; the stack's
  `provider_keys` points it at `NETBOX_PROXMOX_STACK_TOKEN`, written by the
  `netbox` stack (laptop-only) under one key name in three `tf-at-home` configs:
  the `proxmox-stack` user's token in `prd` and `ci-apply` (add, change and
  delete only on VMs in cluster `pve` with a role from the inventory's `vms`
  groups, their interfaces, and the IPs and MACs on them), and the
  `proxmox-stack-plan` user's view-only token in `ci`. So CI's PR plans and drift
  plan the NetBox resources too; nothing about them is excluded.
- `CLOUDFLARE_PVE_ACME_TOKEN` (`secret_vars`): the ACME plugin's DNS-01 token.
- `hashicorp/dns` 3.6.2: the VMs' records in Knot (`dns.tf`), with the
  `DNS_UPDATE_KEY*` variables (`provider_env`): the `tf-apply` TSIG key in `prd`
  and `ci-apply`, `tf-plan` in `ci`, as for the dns stack.

## The VMs' DNS records (`dns.tf`)

The stack that creates a VM writes its names (#2919), as `truenas` and
`clusters/mini` write theirs: an A record in the internal `rtrox.io` zone for
every host of the inventory's `vms` groups, and a PTR when its address is in
one of the apartment's reverse zones. The dns stack leaves those hosts out, so
each name has one writer. The records were moved here from the dns stack's
state without touching Knot: that stack forgot them and this one imported them
in the same merge.

- **A new VM:** apply the Knot role (`task ansible:knot-apply`) before this
  stack's apply, since its `tf-apply-reverse` ACL lists the PTR names it may
  write (from the inventory); without it the PTR gets NOTAUTH.
- **A renumber** changes the records in the same gated apply as the VM.
- **Knot down:** Knot answers only the runner, so a knot-primary outage fails
  CI's plans of this stack, the stack that would rebuild it. Plan from the
  laptop with the excludes below.

### Laptop plans

The laptop isn't in Knot's ACLs, so every laptop plan of this stack (the
runner's own VM, the backup job, the ACME plugin) needs
`-exclude=dns_a_record_set.vm -exclude=dns_ptr_record.vm`, or it fails reading
the records. The records are applied by CI.

## Backups (`backups.tf`)

vzdump copies every VM and template to `truenas-nfs` on the NAS at 21:00
Pacific and keeps 7 daily, 4 weekly and 3 monthly backups of each. The copies
are only on the NAS: its Cloud Sync doesn't include `proxmox-nfs`. The runner
and knot-primary can be rebuilt from this repo, and the devvm's home has its own
off-site copy through Kopia.

Each run's result goes to the healthchecks.io check `pve-backup`, which alerts
(Discord and email) when a VM's backup fails, or when no result arrives by 23:00
Pacific.

**Test a restore** (on the host, as root). The copy gets a new VM id and new MAC
addresses, and its network cable stays unplugged, so it can't clash with the
running VM. Don't leave it there at 21:00, or the job backs it up too.

1. `qm status 990` must fail: the id is free. If it doesn't, pick another id for
   every step.
2. Pick a backup: `pvesm list truenas-nfs --content backup --vmid 121`.
3. Restore it and start it (put the backup's name in `BACKUP`):

   ```sh
   BACKUP=truenas-nfs:backup/NAME.vma.zst
   qmrestore "$BACKUP" 990 --storage local-lvm --unique 1 &&
     qm set 990 --onboot 0 --name restore-test --net0 virtio,bridge=vmbr0,link_down=1 &&
     qm start 990
   ```

4. Wait until `qm agent 990 ping` succeeds, then look inside:
   `qm guest exec 990 --timeout 60 -- systemctl --failed`, and check a file that
   matters (on knot-primary, the zone's journal in `/var/lib/knot`). Units that
   need the network fail, as expected with the cable out.
5. Only if `qm config 990` shows `name: restore-test`:
   `qm stop 990 && qm destroy 990 --purge`.

## The VMs in NetBox (`netbox.tf`)

Whatever creates a machine registers it (the owner's rule, #2917), on the
pattern of the ZTNet droplet in the `network` stack. For each VM (not the
templates): the NetBox VM (name = the inventory key, cluster `pve`, site, role,
status `active` at creation, the pve device, description, vCPUs, memory, disk),
its interface `eth0`, the MAC Proxmox assigned (and as the interface's primary
MAC), the IP (the inventory address with its VLAN's prefix length, `dns_name`
only where the inventory has one) and the primary IP. `task netbox:sync` no longer creates VMs; it still creates the roles
and the `pve` cluster, which this stack looks up and never creates.

- **One way:** the NetBox resources read the Proxmox VMs' shape and MAC; no
  NetBox value reaches a `proxmox_*` resource, so a NetBox change can never make
  a VM, the runner's above all, show a diff.
- **Role:** the inventory group that lists the host itself, other than `all`,
  `pis`, `offline` and `vms`, as `inventory_to_netbox.py` derived it; a
  precondition fails if there isn't exactly one, and another if it isn't a
  child group of `vms` (the roles the token may write). A new group needs the
  role (`task netbox:sync`) and the `netbox` stack applied (the token's role
  list) before this stack's apply.
- **Tags:** the stack owns only `managed-by-terraform`. It reads the VMs' current
  tags (`data.netbox_virtual_machines.pve`) and keeps the others, so the owner's
  `ansible-managed` survives; it drops the sync's old `inventory-sync`. A tag
  edit made between a plan and its apply is lost. Interfaces, MACs and IPs carry
  just `managed-by-terraform`.
- **`ignore_changes`:** the fact play owns the platform and the custom fields
  (`os_version`, `kernel`, `facts_updated`). The owner owns the status (created
  `active`), the local config context and comments. Tenant, config template, VM
  type, owner and serial are never set by the stack, and the provider has no
  default for them, so they're ignored too, or an owner's value would be planned
  back to null.
- **Units:** memory is Proxmox's MiB as is (the fact play compares it with the
  guest's MiB); disk is GiB times 1000, because the repo's NetBox sets no
  `DISK_BASE_UNIT` (default 1000), as the network stack does for the droplet.
- **MAC:** a `netbox_mac_address` on the interface, made its primary MAC by
  `netbox_virtual_machine_interface_primary_mac_address` (a change to the VM
  interface). MACs live in state and NetBox only, never in git; a laptop plan
  prints them.
- **Destroy:** removing a VM removes its NetBox VM, interface, MAC and IP in the
  same apply (the Proxmox VMs keep `prevent_destroy`).
- **Imports:** the runner's and knot-primary's NetBox objects, made earlier by
  `task netbox:sync`, were imported in the first apply (#2917) and the import
  blocks then removed. A new VM's objects are simply created.

### When NetBox is down

NetBox runs in mini (`netbox.rtrox.io` on envoy-internal, which the runner's job
firewall already allows on 443), so CI plans of this stack fail while it is down.
To plan or apply the Proxmox side from the laptop without it:

`task tf:plan STACK=proxmox -- -exclude=data.netbox_cluster.pve -exclude=data.netbox_device.pve -exclude=data.netbox_site.vm -exclude=data.netbox_device_role.vm -exclude=data.netbox_virtual_machines.pve -exclude=netbox_virtual_machine.vm -exclude=netbox_virtual_machine_interface.vm -exclude=netbox_mac_address.vm -exclude=netbox_virtual_machine_interface_primary_mac_address.vm -exclude=netbox_ip_address.vm -exclude=netbox_primary_ip.vm -exclude=dns_a_record_set.vm -exclude=dns_ptr_record.vm -out=<absolute scratchpad path>`

A VM created that way is registered at the next full apply.
