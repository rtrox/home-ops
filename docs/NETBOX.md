# NetBox and the inventory: runbook

How to add, change and remove hosts while the inventory moves from
`inventory/*.yaml` into NetBox (#2573). This page tracks the migration: each
section says what to do **today** and what changes **later**. Update it in the
same PR as each migration step.

## Where things live today

| Data | Source of truth today | Read by |
| --- | --- | --- |
| Sites, VLANs, subnets, DHCP ranges | `inventory/sites.yaml` | Terraform stacks, Ansible, `task inventory:check` |
| Hosts: name, address, site, VLAN, groups | `inventory/hosts.yaml` | Ansible (`ansible.cfg`), Terraform (`dns`, `proxmox`, ...) |
| MAC addresses | **NetBox only** (never in git) | Kea reservations, later (#2556 section D) |
| Hardware facts (serial, model, OS) | NetBox, filled by `task netbox:facts` | People |
| Group and role variables | `inventory/group_vars/`, role defaults | Ansible |
| Resource configuration (VM shape, buckets, tokens, DNS settings) | The Terraform stack that manages it | That stack only |

- **NetBox** is at <https://netbox.rtrox.io> (pocket-id login). The YAML is
  copied into it with `task netbox:sync`. The sync is create-only: it adds what's
  missing and never modifies or deletes, so edits made in NetBox survive (see
  `ansible/netbox/README.md`).
- **The public repo never holds** MAC addresses, Wi-Fi SSIDs, AP BSSIDs or public
  WAN addresses. They go in NetBox, or are read from the device or Doppler at
  apply time.
- **Core hosts never depend on DHCP:** ns3/ns4, mini's nodes, pve, the NAS and the
  VMs all have static addresses.

## Who owns what (the target model)

**Every field has exactly one writer, and whoever originates an object decides
which.** Tooling never writes a field it doesn't own: it reports a difference
instead.

| Object | Originated by | Field owners |
| --- | --- | --- |
| Sites, VLANs, subnets, DHCP ranges | The owner, in NetBox | The owner. Routers, Kea and Terraform read them. |
| VM | Terraform (`proxmox` stack) | **Terraform:** name, vCPUs, memory, disk, image, IP (allocated from NetBox's subnet), MAC (assigned by Proxmox), host device (the Proxmox node, `node_name` in `vms.tf`; set by hand on Dec 9, 2026 until the stack writes it). In NetBox these are tagged `managed-by-terraform`, and a UI edit is reverted on the next apply: change `vms.tf` instead. **The owner, in NetBox:** role (which sets the Ansible groups), tags such as `ansible-managed`, status, config context (host variables). **The fact play:** OS and kernel. |
| Physical host | The owner, in NetBox (device, interface, IP) | **The owner:** name, role, site, IP, status, config context. **The fact play:** serial, model, platform, OS, CPU and memory. It fills the MAC only when empty; after that the MAC is the owner's. |
| DHCP-only device (IoT, printers) | The owner, in NetBox | **The owner:** everything. **The MAC importer:** fill-only. |
| DNS names (internal `rtrox.io`) | Derived, by name space | **The `dns` stack:** static host names and their PTRs, from the inventory today and NetBox later. **external-dns:** Kubernetes route hostnames (its `k8s.*` registry). **Kea DDNS:** only names under `apt.rtrox.io` and the PTRs of the DHCP pool ranges, enforced by Knot's `update-owner` (#2556 section D). The name spaces never overlap. |
| Kea reservations, router config | Derived | Their Terraform stacks and Ansible roles, reading NetBox. |

**Enforcement:** each writer has its own NetBox user, with permissions limited
to what it owns. The `netbox` stack (`terraform/stacks/netbox`, laptop-only)
creates the users, groups, object permissions and API tokens, the tags and the
fact play's custom fields, and writes each token to Doppler; change a writer's
permissions there, not in the UI.
- **Terraform:** changes VMs and their IPs, not roles or config contexts.
- **The fact play:** views dcim, ipam and virtualization models; changes devices, VMs and interfaces; adds MACs (on dcim interfaces only), platforms, manufacturers and device types. It can only view IPs.
- **Importers:** add only.
- **Readers** (`netbox-export`, `ci-read`, `kea`, `ansible-inventory`): view only. By convention, the Kea role renders reservations only for IP addresses tagged `dhcp-reservation`, which core static hosts never carry. NetBox doesn't enforce it: the `kea` token can view every IP, and the role filters on the tag.
- **The owner:** full access.

Tags (`managed-by-terraform`, `inventory-sync`, `mac-import`) show in the UI who
wrote an object.

## New physical host (Ansible-managed, e.g. a Pi)

**Today:**
1. **Pick an address** in the right VLAN and subnet (`inventory/sites.yaml`; the
   third octet's meaning is described at the top of that file).
2. **Add the host to `inventory/hosts.yaml`** with `ansible_host`, `site`, `vlan`,
   `subnet`, `address` and `dns_name`, in the groups its plays target. Then run
   `task inventory:check`, and open a PR. The merge publishes its internal DNS
   name through the `dns` stack.
3. **After the merge, run `task netbox:sync`** (approval prompt; preview with
   `task netbox:sync-check`). It creates the device, its `eth0` interface and its
   IP.
4. **Add its MAC in NetBox:** on the interface, add a MAC address and make it
   primary. Or let `task netbox:import-macs` (below) or the fact play
   (step 6) fill it in.
5. **Build the host** with a static address. On Raspberry Pi OS the
   `static-network` role does it, but today only the `dns_apartment_pis` play
   (`ansible/site.yaml`) includes it, so add the role to the new host's play.
   Then bootstrap once:
   `task ansible:apply HOST=<host> -- -e ansible_user=<its original user>`, then
   normal applies (`task ansible:check` first).
6. **Record its facts:** `task netbox:facts-check`, then `task netbox:facts`
   (approval prompts; see "The fact play" below). It fills the serial, platform,
   real device type (replacing the seed's `generic`), OS, kernel, CPU, memory and,
   if the interface has none, its primary MAC.

**Later** (NetBox is the source of truth, and Ansible uses the NetBox inventory
plugin):
1. **Create the device in NetBox:** role, site, status `planned`, interface, IP
   (marked primary), tag `ansible-managed`. `task netbox:new-host` will do this in
   one step, with a preview.
2. **Bootstrap with Ansible** as above, then run the fact play
   (`task netbox:facts`): it fills in the MAC, serial, model and OS.
3. **Set the status to `active`** once the host is in service.

## New VM (Proxmox)

**Today:**
1. **Add the VM to `inventory/hosts.yaml`** under `vms`, plus its play group, with
   an address in the servers subnet.
2. **Add the VM to `terraform/stacks/proxmox/vms.tf`.** The `proxmox` stack is
   `ci-apply-gated`, so the merge waits for the owner's approval in
   `tofu-apply-gated`.
3. **After it's applied, run `task netbox:sync`.** The VM is created in cluster
   `pve`. Then bootstrap with Ansible as for a physical host. `task netbox:facts`
   then records the OS and kernel on the VM (nothing else: its shape and MAC are
   Terraform's) and reports, by field name, any vCPU or memory difference.

**Later:** Terraform originates the VM (see "Who owns what").
- **The VM's shape stays in `vms.tf`:** vCPUs, memory, disk and image are owned by
  the `proxmox` stack alone.
- **Terraform asks NetBox for the next free address** in the servers subnet
  (`netbox_available_ip_address`), so an address can't be claimed twice.
- **Terraform registers the VM in NetBox,** so NetBox shows it, while Terraform
  stays the owner of its shape.
- **The fact play reports any difference** between NetBox and the running VM
  (vCPUs, memory). It never overwrites.

## A device that only needs a DHCP reservation (IoT, printers, cameras)

**Today**, at the apartment (the MikroTik router's DHCP server):
1. **Add the device to `inventory/hosts.yaml`** under `unmanaged`, with `site`,
   `vlan`, `address` and `purpose`, and add `dns_name` if it needs a name. Open a
   PR, then run `task netbox:sync` after the merge.
2. **Add the static lease on the router by hand** (`/ip dhcp-server lease`). The
   reservation still lives on the router until the Kea cutover.
3. **Get its MAC into NetBox:** in the UI, or export the router's leases to a file
   **outside the repo** and run
   `task netbox:import-macs FILE=/absolute/path` (preview), then
   `APPLY=true`. It fills only empty MACs, never replaces one, and prints no MACs.
   Delete the export afterwards.

**Later** (Kea on ns3/ns4 serves DHCP, #2556 section D): create the device in
NetBox with its IP and MAC. Kea's reservations come from NetBox, so the router
no longer needs a lease. The house router's leases move the same way.

## Changing a MAC (hardware swap, new NIC)

Edit the MAC in the NetBox UI: open the interface, then its MAC address. None of
the tooling ever replaces a MAC. The importer and the fact play only fill empty
ones, and the fact play reports a difference instead of overwriting, because the
MAC drives DHCP reservations. After a swap, the next `task netbox:facts-check`
prints `MAC differs on <host> <iface>` until you've edited NetBox to match the
new hardware; fix it in the UI, never by deleting the MAC for the play to refill.
The play writes no MAC on VMs (Terraform owns those).

## The fact play

`task netbox:facts-check` (`--check --diff`, writes nothing) and `task netbox:facts`
run `ansible/netbox/facts.yaml` against every host except `offline` and
`unmanaged`, with the `ansible-facts` token (Doppler `ansible/prd`
`NETBOX_FACTS_TOKEN`). Hosts only gather facts; the NetBox calls run on the
laptop. Each host is found by its inventory name, and its own interface by the
primary IPv4's address, never by interface name.

- **Physical devices:** serial, platform (`debian-13`, `raspios-trixie`; created
  if missing), device type (only the seed's `generic` is replaced, with the model
  read from DMI or the Pi's device tree; manufacturer and type are created if
  missing, a real type is never touched), custom fields `os_version`, `kernel`,
  `cpu_model`, `memory_mb`, `facts_updated`, and the primary MAC, only if empty.
- **VMs:** `os_version`, `kernel` and `facts_updated`. vCPU and memory differences are only reported.
- **Output** names fields and hosts, never serials or MACs. A second run changes
  nothing (`facts_updated` moves only when another fact does).
- **Never written:** names, IPs, roles, site, status, tags (the MAC object is
  tagged `ansible-managed`), or anything in ipam.

## Decommissioning a host

**Today:**
1. **Remove the host from `inventory/hosts.yaml`** (and `vms.tf` for a VM), then
   open a PR. The merge removes its DNS records (the `dns` stack plans the
   deletes; a destroy waits for approval). For a VM, removing it from `vms.tf`
   **deletes the VM and its disks** when that gated apply is approved, so check
   that the plan names only that VM.
2. **In NetBox,** set the device's status to `decommissioning`, or delete it. The
   sync never deletes. Its next run lists the host under "no longer in the YAML"
   until you do.
3. **Remove the host's static lease from the router,** if it has one.

**Hosts that are down but keep their addresses** (like avahi today) go in the
`offline` group, which every play skips. In NetBox, set the status to `offline`.

## Upgrading NetBox or changing its login

SSO login runs our own social-auth pipeline step
(`cluster-apps/mini/network/netbox/app/config/netbox_oidc_groups.py`), which
touches NetBox's User model. A NetBox upgrade can break it: NetBox 4.5 removed
`is_staff`, and every SSO login crashed until #2617. So, for a NetBox version
bump (Renovate) or any change to that file or the OIDC settings:
1. Read the release notes between the two versions for User-model and
   authentication changes before merging.
2. After the rollout, sign in through pocket-id once, as a member of `admins`,
   and confirm you land as a superuser.
3. If login fails, sign in with a local admin account and revert.

## Backups and break-glass

- **NetBox's database** is backed up by CNPG, like every database in
  `postgres17`.
- **A nightly encrypted export (`network/netbox-export`, 09:30 UTC)** writes a `pg_dump` and a JSON bundle of
  the inventory, MACs included, to the NAS and B2. The bundle is the break-glass
  inventory when NetBox is down. Restore steps are in `ansible/netbox/README.md`.
