# proxmox

The Proxmox VE host `pve.rtrox.io`: its ACME DNS plugin (`acme.tf`), the VM
templates and the VMs cloned from them (`vms.tf`: the runner, knot-primary,
devvm), and the VMs' entries in NetBox (`netbox.tf`, #2917).

Tags `ci-apply` and `ci-apply-gated`: CI applies it after merge, and every apply
waits for the owner's approval in `tofu-apply-gated`. CI never applies a change
to the runner's own VM (the apply job refuses it): apply that from the laptop.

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
- **Imports** (`netbox_imports.tf`): the runner's and knot-primary's VM,
  interface, IP and primary IP were made by `task netbox:sync`; their NetBox ids
  are literals, read with a view-only token on 2026-12-17. The first plan imports
  them (with in-place updates: the tag swap, vCPUs, memory and disk, which the
  sync never set), creates their MACs and primary MACs, and creates devvm's six
  objects (devvm wasn't in NetBox). **Delete the file in a follow-up right after
  the first apply:** an import block whose target leaves the configuration fails
  the plan, so while it exists, removing the runner or knot-primary needs its
  entry removed too.

### When NetBox is down

NetBox runs in mini (`netbox.rtrox.io` on envoy-internal, which the runner's job
firewall already allows on 443), so CI plans of this stack fail while it is down.
To plan or apply the Proxmox side from the laptop without it:

`task tf:plan STACK=proxmox -- -exclude=data.netbox_cluster.pve -exclude=data.netbox_device.pve -exclude=data.netbox_site.vm -exclude=data.netbox_device_role.vm -exclude=data.netbox_virtual_machines.pve -exclude=netbox_virtual_machine.vm -exclude=netbox_virtual_machine_interface.vm -exclude=netbox_mac_address.vm -exclude=netbox_virtual_machine_interface_primary_mac_address.vm -exclude=netbox_ip_address.vm -exclude=netbox_primary_ip.vm -out=<absolute scratchpad path>`

A VM created that way is registered at the next full apply.

## Order of the first rollout (#2917)

Steps 0 to 2 run **before the merge**, from a checkout of this change's branch:
the merge triggers `terraform-apply`, whose post-merge plan of this stack needs
the `devvms` role and the token to exist already, or it fails.

0. **The `devvms` role**, which NetBox doesn't have yet (the data source
   `data.netbox_device_role.vm["devvms"]` fails without it). From the branch:
   `task netbox:sync-check`, which must list only the role `devvms` to create
   (stop if it lists anything else), then `task netbox:sync`. **Never run the
   sync from main before the merge:** main's sync still creates VMs, so it
   would create devvm's VM, interface and IP, which this stack then creates a
   second time. Alternatively the owner creates the role in the UI (name and
   slug `devvms`, "VM role" on), as the sync would.
1. **The `netbox` stack**, from the laptop: it creates the `proxmox-stack` and
   `proxmox-stack-plan` users and writes `NETBOX_PROXMOX_STACK_TOKEN` to
   `tf-at-home` prd, ci-apply and ci. Until then this stack's plans fail (no key).
2. **This stack, planned from the laptop:** imports with in-place updates, the
   MAC and primary-MAC creates and devvm's objects only; nothing here changes a
   `proxmox_virtual_environment_vm` (a pending devvm create from #2915 would
   show if it hasn't been applied yet).
3. **Merge**, then the gated CI apply.
4. **Follow-up PR deleting `netbox_imports.tf`**, right after that apply (see
   "Imports" above).

From step 0 until the step 3 apply, the sync's drift report lists the runner's
and knot-primary's IPs as "tagged inventory-sync but no longer in the YAML".
That's harmless: the apply replaces that tag with `managed-by-terraform`.
