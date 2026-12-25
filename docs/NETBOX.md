# NetBox and the inventory: runbook

How to add, change and remove hosts while the inventory moves from
`inventory/*.yaml` into NetBox (#2573). This page tracks the migration: each
section says what to do **today** and what changes **later**. Update it in the
same PR as each migration step.

## Where things live today

| Data | Source of truth today | Read by |
| --- | --- | --- |
| Sites, VLANs, subnets, DHCP ranges | `inventory/sites.yaml` (**frozen**, #2920: edit NetBox) | Terraform stacks, `task inventory:check`; every Ansible reader, the kea and knot roles included, reads NetBox (phases C2 and C3, "The YAML is frozen" below) |
| Hosts: name, address, site, VLAN, groups | `inventory/hosts.yaml` | Terraform (`dns`, `proxmox`, ...; `truenas` reads NetBox, and `clusters/mini` reads its nodes from `topf.yaml` and their site and prefix length from NetBox, phase C4). Ansible reads NetBox now, the knot role's static PTR list included (phase C3) ("Ansible inventory from NetBox" below); **Frozen (#2920, phase C): edit NetBox, not the YAML** ("The YAML is frozen" below). |
| MAC addresses | **NetBox only** (never in git) | Kea reservations, later (#2556 section D) |
| Hardware facts (serial, model, OS) | NetBox, filled by `task netbox:facts` | People |
| Group and role variables | `inventory/group_vars/`, role defaults | Ansible |
| Resource configuration (VM shape, buckets, tokens, DNS settings) | The Terraform stack that manages it | That stack only |

- **NetBox** is at <https://netbox.rtrox.io> (pocket-id login). The YAML is
  copied into it with `task netbox:sync`. The sync is create-only: it adds what's
  missing and never modifies or deletes, so edits made in NetBox survive (see
  `ansible/netbox/README.md`). It skips the Proxmox VMs (the `vms` group): the
  `proxmox` stack registers those itself (#2917). It skips mini's nodes (the
  `mini-nodes` subnet) too: the `clusters/mini` stack registers them.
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
| VM (Proxmox) | Terraform (`proxmox` stack, `netbox.tf`, #2917) | **Terraform:** name (the inventory key), cluster `pve`, site, role (the inventory group that lists the host, as the sync derived it; one of the `vms` child groups), host device (the Proxmox node), description, vCPUs, memory, disk (from `vms.tf`), the interface `eth0`, its MAC (assigned by Proxmox, read from the VM) and primary MAC, the IP (the inventory address with its VLAN's prefix length, and `dns_name` where the inventory has one), the primary IP, and the tag `managed-by-terraform`. A UI edit of these is reverted on the next apply: change `vms.tf` or `inventory/hosts.yaml` instead. A destroy removes the NetBox entry too. **The owner, in NetBox:** status (created `active`, then never changed by the stack), config context and local config context data (host variables), comments, other tags on the VM (`ansible-managed`; the stack keeps them), and tenant, config template, VM type, owner and serial (the stack never sets them and ignores them). **The fact play:** OS and kernel (the stack also leaves the platform and every custom field alone). |
| mini's nodes (node01-03.mini, physical, managed by topf/Talos) | Terraform (`clusters/mini` stack, `netbox.tf`) | **Terraform:** name (`topf.yaml`'s `host`), site (the `mini-nodes` prefix's), description, the interface `eth0`'s name, the IP (`topf.yaml`'s `ip` with its VLAN's prefix length from NetBox, `dns_name`, description), the primary IP, and the tag `managed-by-terraform`. A UI edit of these is reverted on the next apply: change `clusters/mini/talos/topf.yaml`, the `mini-nodes` prefix or `netbox.tf` instead. Removing a node deletes its NetBox device, interface and IP, and its MAC addresses (owner-entered; restore from the NetBox export) (a gated apply). **The owner, in NetBox:** role, device type, status and interface type (created `unmanaged`, `generic`, `active`, `other`, then never changed by the stack), the local config context (`subnet`, read by the knot role; set at creation), comments, the MACs, other tags on the device (the stack keeps them), and every other field (the stack ignores all it doesn't set). **The fact play:** serial and platform. **Discovery:** `discovered_last_seen`. |
| Cloud VM (the ZTNet droplet) | Terraform (`network` stack, from `digitalocean_droplet.ztnet`) | **Terraform:** name, cluster, site, role, status, the tag `managed-by-terraform`, vCPUs, memory, disk, interface, IP and primary IP; a UI edit is reverted on the next apply, except tags, which the stack ignores. **The owner, in NetBox:** the tag `ansible-managed`, the explicit step that puts the host in the Ansible inventory's `ztnet` group and plays (without it the host is in `unmanaged`, which every play and the fact play skip). **The fact play:** platform, OS and kernel, once the host is tagged and active (the play treats any NetBox VM as a VM, not only cluster `pve`). The scaffolding it sits in (site `digitalocean`, cluster `digitalocean-sfo3`, role `ztnet`) is the `netbox` stack's; the network stack's token (`network-stack`) can write only this one VM, its interfaces and their IPs. |
| Physical host (other than mini's nodes) | The owner, in NetBox (device, interface, IP) | **The owner:** name, role, site, IP, status, config context. **The fact play:** serial, model, platform, OS, CPU and memory. It fills the MAC only when empty; after that the MAC is the owner's. |
| DHCP-only device (IoT, printers) | The owner, in NetBox | **The owner:** everything. **The MAC importer:** fill-only. |
| DNS names (internal `rtrox.io`) | Derived, by name space | **The `dns` stack:** static host names and their PTRs, from the inventory today and NetBox later. **external-dns:** Kubernetes route hostnames (its `k8s.*` registry). **Kea DDNS:** only names under `apt.rtrox.io` and the PTRs of the DHCP pool ranges, enforced by Knot's `update-owner` (#2556 section D). The name spaces never overlap. |
| Kea reservations, router config | Derived | Their Terraform stacks and Ansible roles, reading NetBox. |

**Enforcement:** each writer has its own NetBox user, with permissions limited
to what it owns. The `netbox` stack (`terraform/stacks/netbox`, laptop-only)
creates the users, groups, object permissions and API tokens, the tags and the
fact play's custom fields, and writes each token to Doppler; change a writer's
permissions there, not in the UI. Constrain a writer to the objects it owns
wherever NetBox allows (the discovery and network collector tokens do, by tag,
role, status and device); a device or interface change that is unconstrained
lets a token alter what the inventory and Kea read.
- **Terraform:** each stack that creates a machine registers it, with its own token: `proxmox-stack` adds, changes and deletes VMs in cluster `pve` whose role is one of the inventory's `vms` groups, their interfaces, and the IPs and MACs on them; `network-stack` the ZTNet droplet only; `mini-stack` the devices named like mini's nodes, their interfaces and the IPs on them, no MACs (terraform/stacks/netbox README). None changes roles or config contexts; `mini-stack` could (NetBox can't restrict fields), and the `clusters/mini` stack ignores them.
- **The fact play:** views dcim, ipam and virtualization models; changes devices, VMs and interfaces; adds MACs (on dcim interfaces only), platforms, manufacturers and device types. It can only view IPs.
- **Discovery** (`netbox-discovery`): views dcim, ipam and virtualization models; adds a device, interface, IP and MAC only as a draft (permission constraints: device status `planned` and role `discovered`; interface, IP and MAC only on a device with role `discovered`, so it can't add an address to a real host, create an active or ansible-managed device or a Kea reservation); changes draft interfaces and devices (last-seen). **Gap:** the device change is unconstrained (last-seen on promoted devices needs it), so the token could change any device's role, tags, status or primary IP, like the fact play's; it is laptop-only (`tf-at-home/prd`). No VM changes, no delete.
- **Discovery in the cluster** (`netbox-discovery-cluster`, the nightly CronJob `network/netbox-discovery`; its token is the one in `k8s-at-home/min`): the same permissions, except that the device change is constrained to role `discovered` and status `planned`. NetBox re-checks the constraints after the save, so a change that moves a draft out of them (status `active`, another role) is refused with a 403 and rolled back (NetBox 4.7.7: `perform_update` calls `_validate_objects` on the saved instance, `netbox/api/viewsets/__init__.py` and `mixins.py`). This token can't touch a promoted host, so last-seen on promoted devices is written only by laptop runs of `task netbox:discover`.
- **Reservations** (`netbox-reserve`): adds and changes IP addresses only in the `kea_reservations` subnets, deletes only there (tagged `dhcp-reservation`) or `dhcp`-status ones, changes active `unmanaged` devices whose primary IPv4 is empty, `dhcp` or inside those subnets (any field of them, not only the primary IP; laptop only); see [Reservations](#reservations).
- **Network collector** (`netbox-network`): views dcim, ipam, virtualization, tags, cables and custom fields; changes devices only when they carry the tag `network-collector` and a role `unmanaged` or `discovered`; adds platforms, manufacturers and device types; adds and changes interfaces only on those same devices (never a host's); adds, changes and deletes only cables tagged `discovered-cable`. Laptop-only. See "Network collector".
- **Importers:** add only.
- **Readers** (`netbox-export`, `kea`, `kea-sync` (the reservation sync on the Pis: IPs, interfaces, MACs, devices and VMs only), `ansible-inventory`): view only. By convention, the Kea role renders reservations only for IP addresses tagged `dhcp-reservation`, which core static hosts never carry. NetBox doesn't enforce it: the `kea` token can view every IP, and the role filters on the tag.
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

## An appliance host (TrueNAS: `nas.rtrox.io`)

Ansible does only the basics there (SSH keys, key-only SSH, facts) through
`midclt`; see `ansible/roles/truenas/README.md`. By hand: (1) in the TrueNAS UI,
create the admin user (`rtrox`, or any name given as `ssh_user` below; home under a pool, sudo without password, one SSH
key; keep `truenas_admin` as the break-glass account) and turn the SSH service on; (2) in NetBox, on the NAS device, set the **role to `truenas`**
(creating the role if needed; the role slug is the Ansible group), add the tag
`ansible-managed`, set the status `active`, and **add** `proxmox_ssh_github_username`
(and `ssh_user`, if the NAS admin account isn't `rtrox`) to the NAS's existing Local
Config Context Data, **keeping `app_address`**
(`{"app_address": "172.21.1.13", "proxmox_ssh_github_username": "<github account>", "ssh_user": "<nas admin>"}`;
replacing it breaks the github-runner role); (3) `task
ansible:truenas-check`, then `task ansible:truenas-apply`, then `task
netbox:facts-check` / `task netbox:facts` (the platform reads `TrueNAS
25.04`, not Debian). Until the tag is set the NAS stays in `unmanaged`; once set,
`auto_upgrade_slot` shifts ns1-ns4 by 30 minutes (the NAS sorts before them) and
`task netbox:inventory-diff` flags the NAS until `inventory/hosts.yaml` moves it
out of `unmanaged` (a separate change). Other plays still read its address
through `hostvars`.

## Cloud hosts (the ZTNet droplet)

`ztnet.rtrox.io` is a DigitalOcean droplet with a public address: it has no home
site, VLAN or private subnet, so it is **not in `inventory/hosts.yaml`**
(`task inventory:check` needs a site inside the private supernet and a VLAN, and
every host there gets internal DNS records, PTRs and Kea guards). It is a
NetBox **VM** written by the `network` Terraform stack, not made by hand:
`ztnet.rtrox.io` in the cluster `digitalocean-sfo3`, site `digitalocean`, role
`ztnet`, status `active`, tag `managed-by-terraform`, its public address as the
primary IP. Terraform does not set `ansible-managed`: **the owner adds that tag
in NetBox**, the explicit step that puts the VM in the Ansible inventory, before
the bootstrap. Until then it is in `unmanaged` and no play
touches it. Change the Terraform-owned fields in the stack, not in the UI.
Ansible reads it from NetBox only: `inventory/netbox.yaml` puts it in the group
named by its role slug (`ztnet`, from the `keyed_groups` role rule: tagged and
active), and not in `vms` (that group is cluster `pve` only). Its playbook is
`ansible/ztnet.yaml` (like the NAS, not in `site.yaml`; `ztnet` is not in
`preflight_required_groups`, and the playbook asserts its group has exactly one
host). Build and restore:
[ansible/roles/ztnet/README.md](../ansible/roles/ztnet/README.md).

Things to know:
- `task netbox:inventory-diff` ignores hosts in the cluster `digitalocean-sfo3`
  (`NETBOX_ONLY_CLUSTERS` in `ansible/netbox/inventory_diff.py`): it lists them as
  "expected only in netbox", and a group only they are in (`ztnet`) isn't
  reported. Any other NetBox-only host is still flagged.
- `auto_upgrade_slot` counts managed hosts by sorted name; `ztnet.rtrox.io` sorts
  after every current one, so no slot moves.
- The Kea guard sees its public address as a guarded address (it only refuses
  reservations of it; nothing else). The reservation sync on the Pis checks
  addresses with the inventory from the last Kea apply, so a new address
  reaches it at the next one.
- The `dns` stack owns its public `ztnet` record (`host_records.tf`); NetBox's IP
  and that record must agree when the droplet changes address.

## New VM (Proxmox)

The `proxmox` stack creates the VM and registers it in NetBox in the same apply
(`terraform/stacks/proxmox/netbox.tf`, #2917; see "Who owns what"). `task
netbox:sync` no longer creates VMs.

1. **Add the VM to `inventory/hosts.yaml`** under a group that is a child of
   `vms` (its play group, which becomes its NetBox role), with an address in the
   servers subnet. The host must be listed in exactly one group other than
   `all`, `pis`, `offline` and `vms` (the stack checks).
2. **A new group?** It needs a NetBox role and the `proxmox-stack` token's
   permission for it: run `task netbox:sync` (creates the role, approval
   prompt) and apply the `netbox` stack from the laptop (`pve_vm_roles` reads
   the `vms` children from hosts.yaml), both before the `proxmox` apply, or it
   fails (missing role, or a 403).
3. **Add the VM to `terraform/stacks/proxmox/vms.tf`.** The `proxmox` stack is
   `ci-apply-gated`, so the merge waits for the owner's approval in
   `tofu-apply-gated`. The apply creates the Proxmox VM, then its NetBox VM
   (cluster `pve`, role, site, the pve device, vCPUs, memory, disk, status
   `active`, tag `managed-by-terraform`), interface `eth0`, MAC and primary MAC,
   IP and primary IP.
4. **Tag it `ansible-managed` in NetBox** when it's ready for plays (the stack
   keeps tags it doesn't own), then bootstrap with Ansible as for a physical
   host. The exception is the NixOS devvm (group `devvms`, also under
   `unmanaged`): the flake in `nix/` configures it, so it never gets
   `ansible-managed`. `task netbox:facts` then records the OS and kernel on the
   VM (nothing else: its shape and MAC are Terraform's) and reports, by field
   name, any vCPU or memory difference.

**Later:** Terraform asks NetBox for the next free address in the servers
subnet (`netbox_available_ip_address`), so an address can't be claimed twice;
today the address is the inventory's.

## A device that only needs a DHCP reservation (IoT, printers, cameras)

At the apartment, Kea on ns3/ns4 serves DHCP, and its reservations come from
NetBox (on the VLANs Kea serves, the router's DHCP servers are disabled
fallbacks).

1. **Promote the device** if discovery drafted it: name, role, status `active`,
   remove the `discovered` tag. Its interface needs the right primary MAC.
2. **Reserve it:** `task netbox:reserve DEVICE=<name> CLASS=<device-class>`, then
   again with `APPLY=true` (see "Reservations" below).
3. **Nothing else:** the reservation sync puts it in Kea, usually within a
   minute (a few minutes at most, while it waits for HA to be healthy). The
   device moves at its next renewal; power-cycling it makes that immediate.

Only subnets flagged `kea_reservations: true` in `inventory/sites.yaml` take
reservations (today iot's device classes). Phones and watches with private
(random) MACs can't be reserved reliably: leave them dynamic.

To fill MACs in bulk from a router lease export: write it **outside the repo**,
run `task netbox:import-macs FILE=/absolute/path` (preview), then `APPLY=true`.
It fills only empty MACs, never replaces one, and prints no MACs. Delete the
export afterwards.

## Reservations

`task netbox:reserve DEVICE=<name> CLASS=<device-class>` does the manual steps
for one device with a primary MAC: adds an IP on its interface in the class
subnet (status `active`, tag `dhcp-reservation`, the VLAN's prefix length, e.g.
`172.22.13.11/16`), sets it as the primary IPv4, and deletes the device's stale
`dhcp`-status IPs (old router leases). `CLASS` is a subnet flagged
`kea_reservations: true` in `inventory/sites.yaml` (`home-automation`,
`printers-scanners`, `streaming`, `printers-3d`, `cameras`). Without `APPLY=true`
it previews and writes nothing; output never has a MAC.

Options: `IP=<addr>` instead of the lowest free address from `.11` up (`.1`-`.10`
stay free), `INTERFACE=<name>` when more than one interface has a primary MAC,
`REPLACE=true` to retire the device's existing reservation (it is refused
otherwise). It uses `NETBOX_RESERVE_TOKEN` (`tf-at-home/prd`, laptop only; the
`netbox-reserve` writer).

It refuses before writing: a missing, non-`active` (planned draft) or VM device;
a device with any IP that is not a `dhcp` lease or a tagged reservation in a reservation subnet (a static or core host, e.g. mini's nodes, the switches and the backup host: delete an old reservation outside those subnets by hand first); a device tagged `ansible-managed`, with a role in `kea_guard_roles` or named in
`kea_guard_hosts` (read from the Kea role's defaults); an interface with no
valid primary MAC; an unknown class or an `IP` outside its subnet (or the network
or broadcast address); an address already in NetBox at any prefix length; a duplicate device name. If setting the primary IP fails after the IP was added, the new IP is deleted again; if a later delete fails, it prints what was written and how to recover. Kea
re-runs the full guard itself before it serves the reservation: the host-level
checks (the `ansible-managed` tag, `kea_guard_roles`, `kea_guard_hosts`) live
from NetBox, and the address-level ones (guarded hosts' addresses, VIPs,
infrastructure subnets, LoadBalancer pools, routers and DNS servers) with the
inventory from the last Kea apply.

**Kea picks it up on its own** (issue #2886): NetBox's webhook starts the
reservation sync on ns3 and ns4 within seconds (after a 10 s debounce, so a
bulk edit is one run), and an hourly drift check catches a missed hook. The
sync runs the Kea role's own checks (the guard included, its address-level
part with the inventory from the last Kea apply) and keeps the last good
reservations if any fails. A changed reservation restarts kea-dhcp4 on each
Pi (standby first, only while HA is healthy); a few seconds without DHCP
answers on the primary. No Kea apply is needed; one is harmless (it writes the
same files). To check: on a Pi, `sudo journalctl -u kea-reservation-sync -n 5`,
or the `kea_reservation_sync_*` metrics; see ansible/README.md, "Reservation
sync".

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
`unmanaged`, with the `ansible-facts` token (Doppler `tf-at-home/prd`
`NETBOX_FACTS_TOKEN`, laptop only). Hosts only gather facts; the NetBox calls run on the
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

## Discovery (draft devices)

`task netbox:discover-check` (plans, writes nothing) and `task netbox:discover`
read the routers' DHCP leases and ARP table (RouterOS 7 REST, read-only user
`netbox-ro`) and compare them with NetBox. Both print counts and device names,
never MACs or IPs. Setup: `NETBOX_DISCOVERY_TOKEN`, `ROUTEROS_NETBOX_RO` and
`ROUTEROS_TLS_FINGERPRINT` (the router certificate's SHA-256) in Doppler
`tf-at-home/prd`, read by the tasks; all three must exist there (the tasks stop
if `ROUTEROS_TLS_FINGERPRINT` is missing, since `--only-secrets` requires it).

- **Nightly run:** the CronJob `network/netbox-discovery` runs `discovery.py`
  (no `--check`, `DISCOVERY_SCOPE=drafts`) at 10:30 UTC (02:30 Pacific), with the
  same three keys from `k8s-at-home/min` (its token is the drafts-only
  `netbox-discovery-cluster` one) and a healthchecks.io check (`netbox_discovery_ping_url` in
  `HEALTHCHECKS`, period 1 day, grace 2h). The script is the one file
  `cluster-apps/mini/network/netbox-discovery/app/discovery.py` (Flux can't read
  files outside an app's directory); `ansible/netbox/discovery.py`, which the
  tasks run, is a symlink to it. **When it fails:** healthchecks.io alerts; read
  the Job's log (`kubectl -n network logs job/<name>`: counts and device names
  only, never MACs or IPs). Usual causes: the router unreachable from the
  cluster, the router certificate changed (update `ROUTEROS_TLS_FINGERPRINT` in
  both Doppler configs), the RouterOS password or the NetBox token rotated and
  not yet in `k8s-at-home/min`. A failed run changes nothing that the next run
  doesn't repeat. **Last-seen on promoted devices** (status not `planned` or role
  not `discovered`) is written only by laptop runs of `task netbox:discover`
  (the full token); the CronJob counts them as `skip-promoted` and writes
  nothing to them, so their `discovered_last_seen` goes stale between laptop runs.

- **How drafts appear:** an unknown MAC on an unknown IP inside a prefix NetBox
  knows becomes a device with status `planned`, tag `discovered`, role
  `discovered`, type `generic`, an
  interface with the MAC and the IP (the site and the mask come from the IP's
  VLAN-level prefix, the least specific one that has a VLAN; a `container` or
  an address with no VLAN prefix is skipped), and the DHCP hostname as its name
  (`disc-<ip>` if none; `-disc-<last octet>` appended on a name collision). Each
  run updates its custom field `discovered_last_seen` (devices only; a MAC known on a VM is skipped). Drafts reach nothing:
  Ansible takes only active `ansible-managed` hosts, and Kea reservations need
  an active IP and parent.
- **Skipped on purpose:** the `guest` VLAN gets no drafts (`--exclude-vlan`,
  `DISCOVERY_EXCLUDE_VLANS`; known MACs there still get last-seen). Locally
  administered (private) MACs are kept: phones use one per network, and on a
  trusted VLAN you may want them as devices (tag junk `discovery-ignore`).
- **Stale drafts:** when an unknown MAC appears on an address a draft still
  holds, the summary says `stale-draft-ip: <draft name>`; nothing is changed.
  Delete or ignore the old draft. An interrupted run is resumed by the next.
  Terraform must never manage `discovered_last_seen`.
- **Promote:** edit in place. Set name, role, type (and maybe `ansible-managed`),
  set the status `active`, remove the `discovered` tag, and set the primary IP.
  Discovery then writes only `discovered_last_seen`.
- **Ignore junk:** add the tag `discovery-ignore` (never delete it, or discovery
  recreates it).
- **Field ownership:** discovery creates the device and fills `discovered_last_seen`
  and nothing else; it never changes name, role, status, site, type or tags, and
  anything on a device without the `discovered` tag besides last-seen. It can't
  delete (no permission). Kea leases are a later source (#2670).

## Network collector (MikroTik switches and RouterOS devices, #2650)

`task netbox:network-check` (plans, writes nothing) and `task netbox:network`
(`ansible/netbox/network_collector.py`, run from the laptop) read the apartment's
MikroTik gear and record it in NetBox. Both print counts and names, never MACs,
serials or addresses. A nightly CronJob in mini comes later.

**Setup.** `NETBOX_NETWORK_TOKEN` (made by the `netbox` stack),
`ROUTEROS_NETBOX_RO`, `ROUTEROS_TLS_FINGERPRINTS` and `SWOS_SNMP_COMMUNITY` in
Doppler `tf-at-home/prd`; the last three are the owner's. The pins are
`host=sha256,host=sha256`, one per RouterOS device (each has its own self-signed
certificate); `ROUTEROS_TLS_FINGERPRINT` (as discovery) still pins the router,
172.20.254.1, when the map has no entry. A RouterOS host with no pin fails
closed (it never skips verification). SNMP (UDP 161) and the RouterOS REST API
(HTTPS) must be reachable from the laptop.

**Which devices.** NetBox decides: a device that is `active`, has a primary IPv4
and carries the tag `network-collector` plus exactly one of `swos` (SNMP v2c) or
`routeros` (REST). The owner adds the tags in the UI (the `netbox` stack creates
them); a device missing one is reported and skipped. If the tag doesn't exist, or
nothing is selected, the run fails. The tag also scopes the token (below), and
the device's role must be `unmanaged` or `discovered` (or one added to
`network_device_roles` in `users.tf`), or NetBox refuses the write with a 403.

**What it reads.** SwOS over SNMP v2c: `sysDescr` (model, firmware; the parse is
best effort), the interface tables (ports, admin status, speed) and BRIDGE-MIB
`dot1dTpFdb` (the MAC table). SwOS 2.20 has no LLDP-MIB and no Q-BRIDGE, and
nothing is scraped from its web UI. RouterOS: `/system/resource`,
`/system/routerboard`, `/interface`, `/interface/ethernet` (speed),
`/ip/neighbor` and `/interface/bridge/host`. The SNMP client is a minimal
v2c GET/GETNEXT implementation in the standard library (a few hundred lines
including BER), so there is no new dependency to pin.

**Cabling.**
1. A link touching a RouterOS device comes from its `/ip/neighbor` (a port's
   LLDP rows only, when it has any: MNDP is flooded through switches, so a port
   can list a device several hops away; without LLDP a port with two neighbours
   is ambiguous).
2. A SwOS-to-SwOS link is inferred: A sees B's own MAC on port p, B sees A's on
   port q, and no other collected device's MAC is on both (a switch in between
   would be).
3. Everything else is reported (`ambiguous`), never written: one-sided
   sightings, several ports for a pair, a port in two links.

**What it writes** (one writer per field; read first, send only what differs,
skip a custom field that doesn't exist):

| Object | Fields |
| --- | --- |
| Collected device | serial (RouterOS only), platform, device type only while it is `generic`, custom fields `os_version` and `facts_updated`. Never name, role, status, site, tags, IPs or config context |
| Its interfaces | create a missing one by name (type `other`; the owner sets it); `enabled`, `speed` |
| Cables tagged `discovered-cable` | create; replace when a port's other end changed; remove after the link has been unseen for 3 consecutive runs (`--miss-limit`), counted in the cable's `discovered_cable_misses`. A cable without the tag is never touched, and a port with an untagged cable is reported. An unreachable device, or a port with an unresolved sighting, never counts as a miss. Without the counter field nothing is removed |
| A switch's edge port | `seen_interfaces` (multiobject, dcim interfaces): the interfaces of known hosts whose MAC is in that port's table. Read where a host sits with `?cf_seen_interfaces=<interface id>` |

**Host placement is recorded on the switch's own port, never on the host.** The
collector's token can change interfaces only on collected devices, because an
unconstrained interface change could null or swap a host's primary MAC (the Kea
role reads it for reservations) or rename, disable or re-VLAN a core host's port.
So the switch port lists the host interfaces seen there (`seen_interfaces`). Each
run adds what the table shows now, drops a host from its old port when it
appears on another, and keeps one that merely aged out of a quiet table. Only an
edge port counts: a port with another collected device behind it, in a link, or in
an unresolved sighting is an uplink and never records hosts; a MAC on edge ports
of two devices is skipped; three or more hosts on one edge port is reported as a
suspected unmanaged switch or AP and nothing is written for them. MACs on VM
interfaces are known owners (Terraform's): they are not recorded or counted, and
unknown MACs are not written at all: discovery (phase A) makes their drafts.

**Cable removal.** A missing MAC in a quiet switch's table is not evidence
against a link, so it counts nothing. A miss counts only when both ends were
collected and the link is contradicted: an end port is down, or an end port's
table shows another collected device but not the peer. An unreachable device or a
port with an unresolved sighting never counts.

**Errors.** A NetBox refusal (a 4xx) skips that device or link, the run goes on,
and the exit code is non-zero at the end, as it is for an unreachable device.

**Token** (`netbox-network`, in the `netbox` stack): view on dcim, ipam,
virtualization, tags, cables and custom fields; change on `dcim.device`, and add
and change on `dcim.interface`, only for devices tagged `network-collector` with
a role `unmanaged` or `discovered` (NetBox re-checks the saved object, so a
change that moves one to another role is refused and rolled back); add on
platforms, manufacturers and device types; add, change and delete on cables
tagged `discovered-cable` only. Why this can't steer Ansible: it never changes a
device outside the tag and those roles, and the inventory builds one group per
role slug that no play targets for them; it can't change a host's interface (so
no primary MAC or reservation), a VM, an IP address or a config context; it can't
touch the owner's cables. **Gap:** within the tagged devices it could still set
`ansible-managed`, a status or a primary IP; the collector never sends those
fields. The token is in `tf-at-home/prd`, which only the laptop reads.

**Not done:** Kea or DHCP data, VLAN views (SwOS has none), and anything for
hosts NetBox doesn't know.

## Decommissioning a host

**Today:**
1. **Remove the host from `inventory/hosts.yaml`** (and `vms.tf` for a VM), then
   open a PR. The merge removes its DNS records (the `dns` stack plans the
   deletes; a destroy waits for approval). For a VM, removing it from `vms.tf`
   **deletes the VM and its disks** when that gated apply is approved, so check
   that the plan names only that VM.
2. **In NetBox,** set the device's status to `decommissioning`, or delete it. The
   sync never deletes. Its next run lists the host under "no longer in the YAML"
   until you do. **A Proxmox VM needs nothing here:** the same `proxmox` apply
   that destroys it deletes its NetBox VM, interface, MAC and IP (the VMs have
   `prevent_destroy`, so lift that first, in the same PR). **Nor does a mini
   node:** remove it from `clusters/mini/talos/topf.yaml` and lower
   `local.mini_node_count` (`clusters/mini/netbox.tf`) in the same PR,
   and that stack's apply (gated, since it's a destroy) deletes its NetBox
   device, interface and IP, and its MAC addresses (owner-entered; restore
   from the NetBox export). **Until the follow-up that deletes
   `terraform/stacks/clusters/mini/netbox_imports.tf`** (right after the first
   apply), removing a node also needs its entry removed from that file: an
   import block whose target is no longer in the configuration fails the plan.
3. **Remove its DHCP reservation first:** delete the device, or at least its
   `dhcp-reservation` IP (or remove the tag), and the reservation sync drops it
   from Kea. Don't just set a reserved device to `decommissioning` or `offline`:
   a tagged IP on a non-`active` device fails the sync's checks, so Kea keeps its
   last good reservations, no other reservation change applies, and
   `KeaReservationSyncFailing` fires until it's fixed.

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

## Ansible inventory from NetBox

**Status: in use** (#2573 step 4). `ansible/ansible.cfg`, every
`task ansible:*` and `task netbox:facts*` read `inventory/netbox.yaml`. Adding or
changing a host for Ansible is now NetBox-only. `inventory/hosts.yaml` stays for
Terraform and `task inventory:check` (and Kea later), so **also keep it in step**
until they move, and run `task netbox:inventory-diff` to check the two agree.

**How a run works** (`.taskfiles/ansible/Taskfile.yaml`):

- The tasks run `ansible-playbook` through `uv run` with the pins in
  `ansible/netbox/requirements.txt` (ansible-core, pytz, pynetbox), not the one on
  PATH. `ansible.cfg`'s `collections_path` puts the `netbox.netbox` collection
  (`ansible/netbox/.collections`, installed by `netbox:_collections`) first and
  keeps `~/.ansible/collections`, so `community.general` and the
  `geerlingguy.docker` role resolve as before.
- A NetBox failure fails the run: `ansible.cfg` sets `unparsed_is_failed` and
  `any_unparsed_is_failed`, and the netbox tasks set the same by environment.
- **Pre-flight** (`ansible/preflight.yaml`, first in `site.yaml`, `upgrade.yaml`
  and `proxmox.yaml`) stops the run unless: the inventory source is `netbox.yaml`
  or the snapshot (never hosts.yaml); `pis`, `dns`, `dns_apartment_pis`,
  `dns_primary`, `runners`, `proxmox` and `vms` are not empty
  (`avahi` may be, it is offline); no host is in `offline` and a role group; every
  host in a role group has `ansible_host`; and, under `--limit`, every host the
  limit names is in a role group and not `offline` or `unmanaged` (so a `HOST=`
  that NetBox moved to offline fails instead of skipping every play); against
  the live NetBox (not the snapshot) no two devices and VMs in the inventory
  share a name (Ansible keys hosts by name and NetBox names are unique only per
  site, so a clash would overwrite a host's vars; `inventory/netbox.yaml` also
  filters out devices with role `discovered`, which the discovery token can
  create), and no inventory host is a draft (`netbox_discovered`, composed from
  the role; nb_inventory only warns when a query filter isn't in NetBox's
  schema, so the filter alone isn't trusted). It is
  `hosts: all` with `run_once`, because a limit drops the implicit localhost. The
  required groups are listed once, in `ansible/preflight_groups.yaml`, which the
  snapshot writer reads too. It names groups and hosts only.
  - It is tagged `always`, so `--tags` runs it. **`--start-at-task` skips it**
    (it starts after the pre-flight's tasks), so don't use that flag, or run
    `task ansible:check HOST=<host>` first, which runs the pre-flight through the
    Doppler and uv wrappers a bare `ansible-playbook` lacks.
  - The limit check is per role group, not per playbook: `HOST=pve.rtrox.io`
    passes it, though `site.yaml` has no play for `proxmox` (use `proxmox-apply`).
  - **`HOST=all` fails** (it names offline and unmanaged hosts). Use
    `HOST='all:!unmanaged:!offline'`.
- **Offline mode.** Every NetBox-backed `ansible:check`, `apply`, `upgrade` (and
  the `knot-` and `proxmox-` variants) first runs `task netbox:inventory-snapshot`,
  which writes `inventory/.netbox-snapshot.yaml` (mode 0600, gitignored; a
  pre-commit hook refuses `inventory/.netbox-snapshot*`). The snapshot keeps only
  the host vars the plays read (an allowlist: no serials, custom fields or config
  contexts), drops group vars (they load from `inventory/group_vars`), and tags
  every string `!unsafe`, so a `{{ }}` typed into NetBox is never templated. The
  writer runs the pre-flight's checks first; if they fail it exits non-zero and
  **keeps the old file**, so a good snapshot is never replaced by a bad one. When
  NetBox is down, run e.g. `task ansible:check HOST=ns2.rtrox.io OFFLINE=true`
  (also `OFFLINE=1` or `yes`; as an argument or an environment variable; any other
  value but false, 0, no or empty fails, never silently online): the task uses the
  snapshot, prints its age in minutes, and fails if there is none. The snapshot
  sits in `inventory/` so `group_vars/` and the remaining `sites.yaml` lookups
  (kea, knot) still work; next to it, `.netbox-snapshot-ipam.json` feeds the
  `netbox_ipam` lookup (VLANs and LoadBalancer reservations, phase C2).
  It is as new as the last good online run; if it is missing, rebuild the
  inventory from the nightly `netbox-inventory.json` export by hand
  ("Backups and break-glass").

**The config** is `inventory/netbox.yaml` (`netbox.netbox.nb_inventory`, the
collection version pinned in `ansible/netbox/requirements.yaml`), next to
hosts.yaml, so `inventory/group_vars/` and the `inventory_dir + '/sites.yaml'`
lookups work for it the same way. It reads <https://netbox.rtrox.io> with
`NETBOX_INVENTORY_TOKEN` (Doppler `ansible/prd`, the view-only
`ansible-inventory` user). What it maps:

| Inventory | From NetBox |
| --- | --- |
| Hosts | Every device and VM with a primary IP, except status `decommissioning`. Unmanaged hosts stay in (plays read the NAS's and mini nodes' vars). |
| Role groups (`dns`, `proxmox`, `runners`, ...) | The role slug, **only for hosts tagged `ansible-managed` with status `active`**. An untagged host goes in `unmanaged` whatever its role, so a new device gets no plays until it's tagged and active. |
| `unmanaged` | Hosts without the `ansible-managed` tag. |
| `offline` | Tagged hosts with any status but `active` (`offline`, `planned`, `staged`, `failed`, `inventory`), or with no role. They're in no role group, so even a play that doesn't exclude `offline` (the `dns` and `proxmox` plays) skips them. |
| `vms` | VMs in cluster `pve`. |
| `pis` | Active tagged hosts whose role is `dns`, `avahi` or `dns_apartment_pis`, the same three groups that are `pis` children in hosts.yaml. Not the platform: the fact play sets it only after a host's first run, so a new Pi would miss the bootstrap play. |
| `ansible_host`, `address` | The primary IPv4, without the prefix length. |
| `site` | The site slug. |
| `dns_name` | The primary IP's DNS name. |
| `keepalived_state`, `vlan`, `subnet`, `app_address`, `vlan_interfaces`, `proxmox_ssh_github_username` | That key of the rendered config context (the device's or VM's local context data included), one `compose` entry each. Like hosts.yaml's host vars, they win over `group_vars`. **Only these keys**: any other context key (from a site- or role-wide context, say) stays inside `netbox_config_context` and never becomes a host var, so it can't override a group var by accident. A new key needs a `compose` entry and a line here. |
| `oob_address` | The device's OOB IP (`oob_ip`), address/prefix; unset when it has none. |
| `ansible_user` | The context key `ssh_user` (a key of its own: a context key literally named `ansible_user` stays nested). Set `ssh_user` only in a device's local context data, never a site- or role-wide one, which would change the user of every host in scope. A null, empty or blank value sets nothing. Set only where the admin account isn't `rtrox` (the NAS); everyone else gets `group_vars/all.yaml`'s. |
| The plugin's own vars | Renamed `netbox_*` (`netbox_tags`, `netbox_status`, `netbox_serial`, `netbox_config_context`, ...), so none shadows a role or group var. |

- **No interface data** is read, so the inventory holds no MACs.
- **NetBox strings are data, never templates.** Ansible doesn't render `{{ }}`
  in values an inventory plugin loads from an API, by design; `ansible-inventory
  --list` writes them as `{"__ansible_unsafe": ...}`, which the comparer
  unwraps. Templated values belong in `group_vars`.
- **No cache.** Every run reads NetBox. The switch PR designs an offline mode:
  an explicit opt-in that uses a saved copy and prints its age, while normal
  runs always read NetBox fresh.

**What Ansible reads from the inventory** (group_vars and role defaults stay in
git):

| Item | Read by | Today | NetBox |
| --- | --- | --- | --- |
| Groups `dns`, `avahi`, `dns_apartment_pis`, `dns_primary`, `runners`, `proxmox` | Play targets; `groups[...]` in knot, blocky group_vars, github-runner, `site.yaml` | hosts.yaml groups | Role slug, tagged and active |
| `pis` | Common play, `upgrade.yaml` | Parent of `dns`, `avahi`, `dns_apartment_pis` | Composed from role, tag and status |
| `offline` | Every play but `dns` and `proxmox` excludes it | Child `avahi` | Tagged, status not `active` |
| `vms` | facts play (`groups['vms']`); proxmox stack (reads hosts.yaml itself) | Parent of the VM groups | Cluster `pve` |
| `unmanaged` | `auto_upgrade_slot` (all minus unmanaged, sorted), knot `knot_mini_nodes`, facts play | hosts.yaml group | No `ansible-managed` tag |
| `group_names` | `dns_pair_groups` checks in auto-upgrade and `upgrade.yaml` | | Follows the groups |
| `ansible_host` | Connection; DNS peers in auto-upgrade and `upgrade.yaml`; `dns_apartment_pis` Blocky's Valkey | Per host | Primary IPv4 |
| `address` | knot (listen, ACLs, NOTIFY list, primary), static-network, blocky group_vars, github-runner, proxmox `/etc/hosts`; read through `hostvars` for **unmanaged** hosts too (`nas.rtrox.io`, the mini nodes) | Per host | Primary IPv4 |
| `site` | blocky group_vars (same-site peers), static-network, github-runner | Per host | Site slug |
| `vlan` | static-network (ns3, ns4) | Per host | Config context (ns3, ns4) |
| `subnet` | knot `knot_mini_nodes`: unmanaged hosts whose subnet is `mini-nodes` | Per host | Config context (node01-03) |
| `keepalived_state` | keepalived | ns1-ns4 | Config context |
| `app_address` | github-runner firewall (`nas.rtrox.io`) | nas | Config context |
| `vlan_interfaces` | vlans role | avahi | Config context |
| `oob_address` | truenas role (pins the BMC static) | nas | The device's OOB IP |
| `proxmox_ssh_github_username` | proxmox role, truenas role | pve, nas | Config context |
| `ansible_user` (from the context key `ssh_user`) | Connection | nas | Config context; every other host gets `rtrox` from `group_vars/all.yaml`. Set `ssh_user` only in a device's local context data (a site- or role-wide one would change every host in scope); a context key named `ansible_user` stays nested |
| `dns_name` | The knot role (the `tf-apply-reverse` static PTR list, #2920 C3); the `dns` and `proxmox` stacks read it from hosts.yaml until C4 | Per host | The primary IP's DNS name |
| `purpose`, `moves_to`, `extra_addresses` | No play (Terraform, `inventory:check`, the seed) | Per host | Not in the inventory: description, nothing (NetBox keeps current addresses only), extra IPs |
| Group vars (`inventory/group_vars/*`) | Roles and plays | Loaded next to hosts.yaml | Loaded the same way, next to `netbox.yaml` |

**Check it:**

```sh
task netbox:inventory-test   # the config against a fake NetBox, no network
task netbox:inventory-diff   # NetBox against hosts.yaml; exit 1 on any difference
```

- **What `inventory-diff` does:** it lists both inventories with
  `ansible-inventory --list` into a private temp dir (deleted afterwards). Then
  `ansible/netbox/inventory_diff.py` prints:
  - hosts that are only in one inventory;
  - group membership differences (transitive);
  - **every host var**, group_vars included, that differs or is set on only one
    side.
- **What it skips:**
  - `netbox_*`, `purpose`, `moves_to`, `extra_addresses` and Ansible's magic vars.
  - Three vars outside the hosts where they matter: `ansible_host` on unmanaged
    hosts, `vlan` outside `dns_apartment_pis`, and `subnet` unless either side
    says `mini-nodes`.
  - `dns-vip` and `dns-vip-apartment`, which are expected only in hosts.yaml:
    they're bare IPs in NetBox, and no play reads their vars.
  - `avahi.rtrox.io`'s group membership (`--expect-group-diff`; see item 3
    below). It is printed as expected, not counted.
- **Always pass a file** to `-i`: `-i inventory/` would load both
  `hosts.yaml` and `netbox.yaml` and merge them.
- **What it never prints:** the value of a var named like a MAC, serial, token,
  password, secret or key; it prints the name only.

### Data to add in NetBox before the diff is empty

Nothing is written by this step. After the seed (`task netbox:sync`), the
diff should show only the following. A run against a fake NetBox built from
the seed's own output, through `ansible-inventory --list`, shows exactly these;
after them it shows only the avahi item in step 3. The owner adds them in the
UI: it's 9 tags and 12 values, so there is no seeding script, and the diff
confirms them.

1. **Tag `ansible-managed`** on the hosts plays run on:
   - devices: `ns1.rtrox.io`, `ns2.rtrox.io`, `avahi.rtrox.io`,
     `ns3.rtrox.io`, `ns4.rtrox.io`, `pve.rtrox.io`;
   - VMs: `runner.rtrox.io`, `knot-primary.rtrox.io`.

   Never on the unmanaged hosts.
2. **Local config context data** (the device or VM page, "Local Config Context
   Data"; values as in hosts.yaml):

   | Host | Keys |
   | --- | --- |
   | `ns1.rtrox.io` | `{"keepalived_state": "MASTER"}` |
   | `ns2.rtrox.io` | `{"keepalived_state": "BACKUP"}` |
   | `ns3.rtrox.io` | `{"keepalived_state": "MASTER", "vlan": "trusted"}` |
   | `ns4.rtrox.io` | `{"keepalived_state": "BACKUP", "vlan": "trusted"}` |
   | `avahi.rtrox.io` | `{"vlan_interfaces": [{"interface": "eth0", "vlan_id": 200}, {"interface": "eth0", "vlan_id": 300}]}` |
   | `pve.rtrox.io` | `{"proxmox_ssh_github_username": "rtrox"}` |
   | `nas.rtrox.io` | `{"app_address": "172.21.1.13"}` |
   | `node01.mini.rtrox.io`, `node02.mini.rtrox.io`, `node03.mini.rtrox.io` | `{"subnet": "mini-nodes"}` |

3. **avahi stays a known difference.** Its NetBox status is `offline`, so it's
   in `offline` but not in `avahi` or `pis`, while hosts.yaml has it in all
   three. Every play that targets those groups excludes `offline`, so nothing
   runs differently. The task passes `--expect-group-diff avahi.rtrox.io`, so
   the comparer prints the difference but still exits 0 (avahi's vars are
   still compared). Set avahi `active` in NetBox once it's rebuilt, and drop
   the flag.
4. **Unmanaged hosts stay in the inventory:**
   - the knot role reads the mini nodes' `address` and `subnet` through
     `hostvars`;
   - github-runner and the proxmox role read `nas.rtrox.io`'s `address` and
     `app_address` the same way (the NAS stops being unmanaged once it is tagged
     for the `truenas` role, but they read it through `hostvars` either way);
   - the IoT devices are in `unmanaged` too, but no play reads them.
5. **Anything else the diff shows** is drift between NetBox and hosts.yaml
   since the seed (a status, a role, a removed host): fix whichever side is
   wrong.

Later, each a separate change:
- `vlan` and `subnet` could come from NetBox's IPAM instead of config context:
  static-network reading the IP's prefix and VLAN, the knot role picking mini's
  nodes by a tag.
- `proxmox_ssh_github_username` could move to
  `inventory/group_vars/proxmox.yaml`.

### Still open after the switch

- **Done in the switch:** the `ansible:*` tasks run through `uv run`, offline mode
  and the pre-flight play exist (above), and `task netbox:facts*` pass
  `-i ../../inventory/netbox.yaml`.
- **Terraform** reads hosts.yaml itself, not through Ansible; it moves in
  step 5.

## Inventory fields (#2920)

Phase A of moving `inventory/hosts.yaml` and `sites.yaml` into NetBox: the
`netbox` stack defines the fields below (`inventory_fields.tf`, custom field
group "Inventory"), with no data. The values are seeded in phase B and the
readers switch one at a time in phase C, each only once a parity check passes.
Until then the YAML stays the source.

| Field | Object type | Type | Reader that will use it |
| --- | --- | --- | --- |
| `kea_reservations` (default false) | prefix | boolean | Kea's reservation guard, Knot's `kea-ddns-reverse` ACL /24s, the `dns` stack's static PTRs, `reserve.py`, the `netbox-reserve` token scope, `inventory/check.py` |
| `purpose` | prefix | text | humans and the readable export; the description stays free text |
| `subnet_name` (added in phase B) | prefix | text | the subnet's key in `sites.yaml` (`mini-nodes`, `streaming`, ...): Kea's guard (`kea_guard_subnets`), `reserve.py`'s classes, the `subnet == mini-nodes` selections (knot role, the `netbox` stack's token scopes), the `clusters/mini` stack's site and prefix-length lookup |
| `dhcp_dns_servers` | VLAN | JSON (a list of IPs) | the Kea DHCP settings (`dhcp-option` DNS servers) |
| `dhcp_lease_time` | VLAN | integer (seconds) | the Kea DHCP settings (valid lifetime) |
| `dhcp_router` | VLAN | text (an IP) | the Kea DHCP settings (routers option) |
| `moves_to` | device, IP address, prefix | text | the phase 8 move: the `dns` stack, `static-network`, LoadBalancer pool readers (the pool prefix and its reserved addresses) |

- `dhcp_dns_servers` is JSON, not text: the provider and NetBox both support a
  `json` field, which validates and returns a real list, so no reader splits a
  comma-separated string.
- `subnet_name` was added after phase A's first apply: NetBox had the name only
  inside the description (`"<name>: <purpose>"`). It needs one more laptop
  apply of the `netbox` stack before the seed can write it.
- `moves_to` is plain text: an address for an IP, a prefix for a prefix. On
  devices it's unused by design: the seed puts it on each IP (below), and
  parity fails if a device carries one.
- The IPAM role `loadbalancer` (stack-managed) marks mini's LoadBalancer pool
  prefix, whose reserved addresses become IP objects with status `reserved`.
- The VIPs (`dns-vip`, `dns-vip-apartment`) use NetBox's built-in IP role `vip`
  (not created by the stack). Two addresses already carry it.
- The `supernet` (172.16.0.0/12) is already an aggregate, and the HE tunnel
  prefix (`2001:470:e899::/48`) a container prefix, so no schema was added for
  them.

### Seeding the fields (phase B)

**The seed is a one-off**, run once before phase C freezes the YAML. The
general sync stays create-only. The seed (`ansible/netbox/seed_inventory.py`)
is the one path that changes existing objects, and it changes only the fields
above:

- **Prefixes:** `subnet_name`, `kea_reservations` and `purpose` on every subnet
  in `sites.yaml`. It leaves the description alone.
- **VLANs:** `dhcp_router`, `dhcp_dns_servers` (a JSON list) and
  `dhcp_lease_time` (an integer).
- **The LoadBalancer pool:** role `loadbalancer` and `moves_to` on mini's pool
  prefix. Each `reserved` address becomes an IP with status `reserved`, its
  name as the description and its `moves_to`. The seed creates that IP if it's
  missing. The bare pool prefix is the sync's to create
  (`inventory_to_netbox.py` renders it).
- **`moves_to` goes on the IPs, not the device.** Each of a host's addresses
  carries its own target, because the NAS moves three: its address,
  `app_address` and the BMC (the OOB IP). `inventory/check.py` already reads
  `moves_to` per address. The device field `moves_to` stays empty by design,
  and the parity check fails if one is set.
- **Device descriptions:** a host's `purpose` becomes the device description
  only where that's empty. A different, non-empty description is reported and
  never overwritten.
- **`extra_addresses`:** each becomes an IP on the host's primary interface,
  created if missing and tagged `inventory-sync`, as the sync renders it.
- **Terraform-owned objects** (`managed-by-terraform`) get only fields their
  stack ignores. `clusters/mini` ignores custom fields on its nodes and their
  IPs, so their `moves_to` is written. The `proxmox` stack neither sets nor
  ignores its VM IPs' custom fields, so a value written there would show as
  drift in its plan: the seed reports those fields instead of writing them. It
  never writes a Terraform object's description, and never adds an IP to one.
- **Missing objects:** a missing prefix or VLAN is reported, not created. Run
  `task netbox:sync` (create-only) first.
- **A custom field NetBox doesn't define yet** (for example `subnet_name`
  before the `netbox` stack is applied) is reported as `blocked`, and `--apply`
  then refuses to write anything, so the seed never lands half-done.
- **After the freeze:** `--apply` refuses once `inventory/.frozen` exists.
  Phase C's freeze check (the pre-commit and CI check that refuses edits to
  `inventory/*.yaml`) creates that marker. The preview still runs.
- **Confirmation:** `--apply` alone prints the change count and writes
  nothing. It writes only with `--yes`, which the task passes only with
  `CONFIRM=yes`.
- **Never:** it deletes nothing and never reads interfaces, so no MAC reaches
  its output. A second run plans nothing.

The owner's steps, from the laptop:

```sh
task tf:plan STACK=netbox
task tf:apply STACK=netbox
task netbox:sync-check
task netbox:sync
task netbox:seed-inventory-check
task netbox:seed-inventory
task netbox:seed-inventory CONFIRM=yes
task inventory:parity
```

- **The `netbox` stack apply** creates `subnet_name` (the plan should show
  exactly one create, `netbox_custom_field.inventory["subnet_name"]`). Use the
  `-out` recipe in the stack's README.
- **`sync-check` and `sync`** create what's missing first: the pool prefix, the
  `nas-bmc` subnet, and the house management gateway.
- **`seed-inventory-check`** previews with the view-only
  `NETBOX_INVENTORY_TOKEN` and writes nothing. It prints each object, the field,
  and `old -> new`, plus the IPs it would create and what it reports instead of
  writing.
- **`seed-inventory`** without `CONFIRM=yes` prints the change count with the
  write token and stops; with it, it writes.
- **`inventory:parity`** should then pass.

### Parity (the gate for phase C)

`task inventory:parity` (`ansible/netbox/inventory_parity.py`) is read-only
and runs with the view-only `NETBOX_INVENTORY_TOKEN`. It compares every value
a reader takes from the YAML with NetBox, field by field, and exits 1 on any
difference:

- **The supernet and the sites:** the supernet as an aggregate; each site's
  name, status (`active` or `planned`), block and HE prefix (container
  prefixes, scoped to the site).
- **Subnets:** each subnet's cidr, name (`subnet_name`), site, VLAN,
  `kea_reservations` and `purpose`. No other prefix may carry
  `kea_reservations` or a `subnet_name`.
- **VLANs:** each VLAN's id, its purpose (the description, which Kea reads),
  its IPv4 and IPv6 prefixes, `router`, `dns_servers`, `lease_time` and DHCP
  pool (the `dhcp`-tagged IP range, both ends' prefix lengths). The types are
  strict: `dhcp_dns_servers` must be a real list and `dhcp_lease_time` a real
  integer, not strings.
- **The LoadBalancer pool:** the prefix and its role, plus the reserved
  addresses: status, description, unassigned, and no other reserved IP in the
  pool.
- **The VIPs:** address, role `vip`, `dns_name`, unassigned.
- **Every host's device or VM:**
  - site, role, the `ansible-managed` tag against `unmanaged` membership,
    status (`offline`), and the description against `purpose`;
  - the full group set, the way `inventory_diff.py` compares it: the host's
    transitive groups in `hosts.yaml` against the groups
    `inventory/netbox.yaml` builds (role group, `unmanaged`, `offline`, `vms`,
    `pis`). The Terramate `dns_primary` global, `kea_webhooks.tf`
    (`dns_apartment_pis`) and `users.tf` (`vms` children) read groups;
  - the primary address, its prefix length and `dns_name`;
  - the VLAN, subnet and subnet name, derived from NetBox's prefix tree. The
    subnet name is checked on every host, so a selection by name
    (`mini-nodes`) picks the same hosts from either source;
  - `bmc_address` against the OOB IP;
  - `app_address` and `extra_addresses` on the primary interface, and no other
    IPv4 on the host.
- **`moves_to` on every object:** the expected targets, and none anywhere else
  (devices included). It also checks that a host's target lies in its
  `moves_to` VLAN.

**Out of scope for the gate.** `sites.yaml` holds three things NetBox can't
represent today. Parity doesn't compare them, and every run prints them as
such:

- the `clusters` block (`slot`, `pod_cidr`, `service_cidr`): phase C5, the
  NetBox-side replacement of `inventory:check`;
- the `firewall` rules: the house work (phase 8);
- a site's `permanent` versus `temporary` status, both NetBox `active`: the
  house work (phase 8), when the apartment retires.

IPv6 prefixes that exist only in NetBox (the apartment's ULA) aren't compared,
since no reader takes IPv6 from the YAML.

It reads sites, aggregates, prefixes, VLANs, IP ranges, IPs, devices and VMs,
never interfaces, so its output (object names, field names, both values) holds
no MAC. Some differences are known and accepted. The task passes them as
`--expect <object>:<field>=<value>`, which holds only while NetBox has exactly
that value (as printed after `netbox=`); any other value counts again:

- the NAS and the backup NAS have role `truenas` in NetBox, and the NAS is
  tagged `ansible-managed` there (group `truenas`), while `hosts.yaml` lists
  both under `unmanaged`;
- avahi (offline) and devvm (untagged) have the group differences
  `task netbox:inventory-diff` also expects.

These are printed as expected and not counted. A stale `--expect` gets a note.
`-- --summary` prints counts only.

**Parity passing is the gate for each phase C reader switch.** Run it before
the PR that moves a reader from the YAML to NetBox. The module is importable
(`yaml_model()`, `index()`, `compare()` are pure), so a later gate can call it
directly. Its tests and the seed's run in `task inventory:check`
(`tests/test_inventory_parity.py`, `tests/test_seed_inventory.py`). One test
reads `inventory/netbox.yaml` and fails if parity's `PI_ROLES` or `VM_CLUSTER`
(copied from its group rules) drift from it.

`inventory:parity` is the gate, and it supersedes `task netbox:inventory-diff`
for what the readers use. `inventory-diff` stays for now: it also compares
the groups and every host var Ansible resolves, group_vars included, and the
review asked that check to stay until phase C5. Phase C5 retires it.

### The YAML is frozen (phase C)

`inventory/.frozen` exists (phase C0): **`inventory/hosts.yaml` and
`inventory/sites.yaml` are frozen. Edit NetBox; `task inventory:parity` shows
any drift between the two.** Three things enforce it:

- a pre-commit hook (`inventory-frozen`, `inventory/freeze_check.py`) fails a
  commit that adds or modifies either file while `.frozen` exists in the tree
  the change starts from (HEAD, or the target branch for a PR);
- the same check runs as the first step of the "Validate Inventory" CI job on
  every PR, against the PR's range, so a skipped hook doesn't get through. CI
  runs the target branch's copy of the checker, so a PR can't edit it away (the
  PR that added it, before the target had one, used its own);
- the seed (`seed_inventory.py --apply`) refuses to run.

The one way past it is phase E's PR: it deletes `.frozen` **and both files**
together. Deleting the marker alone, deleting it while editing a file, or
deleting only the files all fail, because "frozen" comes from the base tree.
`inventory/group_vars/` is not covered (phase A2).

Laptop readers already on NetBox (phase C1): `task dns:check-internal-zone`
and `check-internal-names` read the default secondaries and the expected names
with the view-only inventory token, and `task netbox:reserve` reads the
reservation classes from the prefixes (`kea_reservations` true, the class is
`subnet_name`, matched exactly: NetBox's custom-field filter is a partial
match, so the readers compare client-side).

- **Description markers `internal_names.py` relies on** (until a field
  replaces them in a later phase): the NAS's app address is the IP on
  `nas.rtrox.io` whose description is `nas.rtrox.io app address`, and the apex
  is the one reserved IP described `envoy-external` inside a prefix with role
  `loadbalancer`. Editing either description makes `check-internal-names` fail
  loudly (it expects exactly one match) rather than check the wrong address.
- **Which hosts it reads:** devices and VMs with a primary IP, skipping role
  `discovered` drafts and statuses `decommissioning` and `planned` (not `offline`:
  avahi is offline in NetBox and the `dns` stack still writes its record),
  plus the DigitalOcean cloud scaffolding (the ZTNet droplet).
- **`users.tf`** (the `netbox` stack) still derives its `reserve_subnets`, which
  scope the `netbox-reserve` token, from the frozen `sites.yaml`. A class newly
  flagged `kea_reservations` only in NetBox gets a 403 from `task
  netbox:reserve` until that stack reads NetBox (phase C4).

Ansible readers on NetBox (phase C2): the `netbox_ipam` lookup
(`ansible/lookup_plugins/netbox_ipam.py`, logic and tests in
`ansible/netbox/netbox_ipam.py`) replaced the `lookup('file', .../sites.yaml)`
calls in:

| Variable | Where | NetBox source |
| --- | --- | --- |
| `loki_lan_address` | `inventory/group_vars/all.yaml` | the IP with status `reserved` and description `loki-lan` inside a prefix with role `loadbalancer` scoped to the site |
| `dns_apartment_reverse_zones` | `inventory/group_vars/all.yaml` | every apartment VLAN's own IPv4 prefix (on the VLAN, no `subnet_name`), in VLAN ID order |
| `stork_agent_server_address`, `github_runner_allowed_lan` (envoy-internal) | `stork-agent`, `github-runner` defaults | the reserved IP described `envoy-internal`, as for loki-lan |
| `github_runner_allowed_lan` (apartment router) | `github-runner` defaults | the apartment `management` VLAN's `dhcp_router` |
| `truenas_bmc_vlan` | `truenas` `tasks/bmc.yaml` | the host's site's `management` VLAN: prefix, `dhcp_router`, the `dhcp`-tagged IP range inside it |
| the static profile's prefix and gateway | `static-network` tasks | the host's `site`/`vlan` VLAN: prefix and `dhcp_router` (`static_network_sites_file` is gone) |
| the "apartment VLANs are /16s" check | `knot` `tasks/primary.yaml` | the same VLANs as `dns_apartment_reverse_zones` |

- **Exact matches only**, client-side: VLANs by site slug and name, reserved
  addresses by description. Exactly one match, or the task fails naming the
  object; also when NetBox is unreachable, answers with an error or a redirect
  (never followed, so the token can't go elsewhere), a listing is truncated or
  empty (all four must have entries), the router is outside the prefix or a
  VLAN has two DHCP ranges. It never falls back to the YAML.
- **Online** it reads `api_endpoint` from `inventory/netbox.yaml` with the same
  view-only `NETBOX_INVENTORY_TOKEN` (four listings, cached per worker
  process, so about once per task).
  **Offline** (`OFFLINE=true`, inventory `.netbox-snapshot.yaml`) it reads
  `inventory/.netbox-snapshot-ipam.json` (0600, gitignored), which `task
  netbox:inventory-snapshot` writes right after the inventory snapshot. It
  refuses one older than the inventory snapshot by more than 5 minutes
  (`MAX_IPAM_SNAPSHOT_LAG_SECONDS` in `netbox_ipam.py`; the error gives both
  ages), so hosts and site data never come from two runs. The `ansible:*`
  tasks run the same check before an offline play and stop if the file is
  missing or stale (`ansible:syntax` only warns: it renders no values). Any
  other inventory source fails.
- **The NAS BMC** now also needs the management VLAN's DHCP range in NetBox (a
  `dhcp`-tagged IP range): without one the play fails instead of skipping the
  range check.
- Output unchanged: every switched value, and the knot role's /16 check,
  rendered the same per host from main (the YAML) and from the branch, online
  and offline.
- Left for phase C3 (done, below): the Kea guard and reservations
  (`kea_sites_file`) and the knot role's filters and DHCP-pool checks.

Kea and Knot on NetBox (phase C3): the same lookup, with two more queries that
give the kea and knot filters the structure they had from `sites.yaml`, so the
filters (pure Python) only changed their source:

| Query | Shape | Read by |
| --- | --- | --- |
| `site_vlans`, `site=<slug>` | `{<vlan>: {id, purpose, cidr, router, dhcp: {start, end}, dns_servers, lease_time, subnets: {<subnet_name>: {cidr, purpose[, kea_reservations: true]}}}}` | `kea_site_vlans` (preflight: the served subnets, the misplaced-reservation check, the sync's `inputs.json`); the knot role's `knot_kea_ddns_site_vlans` and `knot_kea_ddns_pools` (the `kea-ddns-reverse` ACL's /24s) |
| `sites` | `{<site>: {vlans: <as site_vlans>, loadbalancer_pools: {<name>: {cidr[, moves_to]}}}}`, every site with a VLAN or a pool | Kea's guard (`kea_guard_sources`: routers, `kea_guard_subnets`, pools, served DNS servers), and through it the sync's `inputs.json` |

Field by field: `id` is the VID; `purpose` the VLAN's description; `cidr` its
one IPv4 prefix with no `subnet_name`; `router`, `dns_servers` and
`lease_time` its `dhcp_router`, `dhcp_dns_servers` (a JSON list of bare
IPv4 addresses) and `dhcp_lease_time` (a positive integer); `dhcp` the one
`dhcp`-tagged IP range inside it; `subnets` its IPv4 prefixes with a
`subnet_name` (inside the VLAN, scoped to the same site, a name at most once
per VLAN), with the prefix's `purpose` and `kea_reservations` custom fields; a
pool is a prefix with role `loadbalancer`, named by its description
(`<name> LoadBalancer pool`, else the prefix itself; the name only labels the
guard's entries), with its `moves_to`.

- **Keys follow sites.yaml**: a key is left out where the YAML had none
  (`purpose` with an empty description, `dhcp` without a range, `dns_servers`
  and `lease_time` when unset, `subnets` with none, `kea_reservations` unless
  true). Not given, because no kea or knot code reads them: the house's
  `ipv6`, the `clusters` and `firewall` blocks, the pools' `reserved` maps.
- **Order follows NetBox**: VLANs by VID, subnets and pools by object ID,
  sites by ID. Creation order is the YAML's for the seeded objects, so the
  guard's lists and the sync's `inputs.json` came out byte-identical; a
  sort by network would reorder `inputs.json`'s guard list against main
  (the YAML's subnet order isn't address order). What Knot renders doesn't
  depend on it: the `kea_reservations` /24s are sorted by address in the
  knot filter and the pools follow VIDs, so a recreated prefix can't reorder
  `kea-ddns-reverse` or restart Knot. A recreated prefix can reorder only
  `inputs.json`'s guard list (no restart; which addresses it refuses doesn't
  depend on the order).
- **One read per play**: Kea reads `sites` once (preflight) and takes its own
  site's VLANs from it; the Knot primary sets the apartment's `site_vlans` and
  its reverse zones as facts at the top of `tasks/primary.yaml`.
- **A VLAN without `dhcp_router` stops the plays** (fail closed): one at any
  site stops the Kea play (the guard reads every site's routers), one at the
  apartment stops the Knot primary's play too (and C2's readers of that
  site). Set the field before adding a VLAN's prefix to NetBox.
- **The guard can't shrink silently**: `kea_guard_expected` (kea role
  defaults) lists the sites (`house`, `apartment`), each site's guarded
  subnets and its pools (`mini`), and `kea_guard_require_moves_to` the pools'
  `moves_to`; a missing one fails the Kea play. Update them on purpose with
  NetBox (the house move, a new site).
- **The pool check** (`tasks/pools.yaml`, filter `kea_pool_conflicts`):
  `inventory/check.py`'s rule on Kea's real input. No served pool may touch
  a /24 that holds a guarded address, any inventory host's address (except
  those tagged `dhcp-reservation`) or part of a guarded network. A promoted
  discovery draft whose primary IP is a pool lease fails it: give it a
  reservation or a static address outside the pool.
- **Fails closed** on anything it can't place, rather than guard less: a VLAN
  with no site, a `loadbalancer`, `subnet_name` or `kea_reservations` prefix
  with no site, a `subnet_name` or `kea_reservations` prefix on no VLAN,
  `kea_reservations` without a `subnet_name`, a malformed DHCP field, two
  pools of a site with one name.
- **The knot role's static PTR list** (`tf-apply-reverse`) comes from the
  NetBox inventory: every inventory host's `address` and `dns_name` (the
  primary IP's), the same selector as `inventory/netbox.yaml` (drafts and
  `decommissioning` excluded). The dns stack still reads `hosts.yaml` until
  C4; parity keeps them equal. A VIP has no `dns_name` in either, so no PTR.
- **The IPAM snapshot has a schema** (`SNAPSHOT_SCHEMA`, now 2: the fields
  C3 added). A snapshot written before is refused offline, with "rerun task
  netbox:inventory-snapshot"; refresh it once while NetBox is up.
- Output unchanged: `kea-dhcp4.conf`, the reservation include files, the
  sync's `inputs.json`, `kea-dhcp-ddns.conf`, the `inet kea` table, the
  primary's `knot.conf` and zone files and the secondaries' `knot.conf`
  rendered byte-identical per host from main (the YAML) and from the branch,
  online and offline, also with `hosts.yaml` and `sites.yaml` deleted from the
  branch's copy. The guard's sets were identical too, and it refused the same
  reserved addresses on both sides.
- Still reading the YAML after C3: the Terraform stacks (C4), `task
  inventory:check` and CI's "Validate Inventory" (C5), and the seed and
  parity tools that compare the two.

Terraform stacks on NetBox (phase C4), one PR per stack, in the order
`truenas`, `clusters/mini`, `dns`, `proxmox`, `netbox`:

- **`truenas`** (first): the NAS's apps address, which backs the four `*.nas`
  internal names and the kopia, nas-ingress and nas-exporters apps, is the
  one IP on the device `nas.rtrox.io` described `nas.rtrox.io app address`
  (the same marker as `internal_names.py`), read with `data.netbox_devices`
  and `data.netbox_ip_addresses` and matched client-side. Fail closed: exactly
  one device and one such IP, active IPv4, neither the primary nor the OOB
  address, and the primary IPv4 has the `dns_name` `nas.rtrox.io`. Its token
  is the view-only `truenas-stack` (`NETBOX_TRUENAS_STACK_TOKEN`, the same in
  `tf-at-home` prd, ci-apply and ci), constrained to that device and its IPs.
  The stack no longer watches `inventory/hosts.yaml`. Accepted on "No
  changes": the address evaluated the same from NetBox and the YAML
  (172.21.1.13). Laptop recipe when NetBox is down: the stack README.
- **`clusters/mini`** (second): the node list and addresses (its NetBox
  registration in `netbox.tf` and the `mini.rtrox.io` API record) come from
  `clusters/mini/talos/topf.yaml`, not NetBox: the stack writes the nodes'
  NetBox entries, so reading them back would be circular. NetBox IPAM gives
  the rest: the one IPv4 prefix with `subnet_name` exactly `mini-nodes` that
  holds every topf address gives the devices' site, and its VLAN's own
  prefix (no `subnet_name`) the IPs' prefix length, through two
  `data.netbox_prefixes` matched client-side. The description, `dns_name`
  and the `subnet` host var are constants. Fail closed, with sanity bounds:
  exactly 3 topf nodes (`local.mini_node_count`, changed with topf), distinct
  IPv4s, exactly one such prefix (active, site-scoped, on a VLAN, /16 to /28)
  and one VLAN prefix (active, same site, /16 to /24, holding it). The
  `mini-stack` and `mini-stack-plan` tokens gained view on `ipam.prefix` (a
  laptop `netbox` apply first). The stack watches only `topf.yaml`. Expected
  plan: "No changes". A scratch plan of the old and new config gave identical
  values for all 13 resources (addresses 172.21.31.1-3, `/16`, the site).
- Still reading the YAML: `dns`, `proxmox` and `netbox` (C4; the `netbox`
  stack's `mini-stack` device names included), and the C5 checks.

## Backups and break-glass

- **NetBox's database** is backed up by CNPG, like every database in
  `postgres17`.
- **A nightly encrypted export (`network/netbox-export`, 09:30 UTC)** writes a `pg_dump` and a JSON bundle of
  the inventory, MACs included, to the NAS and B2. The bundle is the break-glass
  inventory when NetBox is down. Restore steps are in `ansible/netbox/README.md`.
