# netbox

NetBox's own configuration, as code (#2573): what the tooling around NetBox
relies on, and who may write to it. Not the inventory itself (devices, addresses
and so on belong to the owner in the UI, to `task netbox:sync`, to the
`proxmox` and `network` stacks for the VMs they create, or to the
`clusters/mini` stack for mini's nodes, see
[docs/NETBOX.md](../../../docs/NETBOX.md)).

**Laptop-only** (`laptop-only` tag): CI never plans or applies it, its state has
its own passphrase (`TOFU_STATE_PASSPHRASE_LAPTOP`), and that state holds the API
tokens it mints.

```sh
task tf:plan STACK=netbox -- -out=<absolute scratchpad path>
task tf:apply STACK=netbox -- <same path>
```

## What it manages

| File | Resources |
| --- | --- |
| `tags.tf`, `imports.tf` | the tags `managed-by-terraform`, `ansible-managed`, `inventory-sync`, `mac-import`, `gateway`, `dhcp`, `dhcp-reservation`, `discovered`, `discovery-ignore`, `network-collector`, `swos`, `routeros`, `discovered-cable`; names and slugs match the ones the sync and the MAC importer already created |
| `custom_fields.tf` | `os_version`, `kernel` (text; devices and VMs), `cpu_model` (text), `memory_mb` (integer), `facts_updated` (datetime); devices only; `discovered_last_seen` (datetime, devices, group "Discovery"); `seen_interfaces` (multiobject, interfaces) and `discovered_cable_misses` (integer, cables) for the network collector; the device role `discovered` that drafts get |
| `inventory_fields.tf` | the inventory's YAML-only data (#2920, phase A, schema only, group "Inventory"): prefix fields `kea_reservations` (boolean, default false), `purpose` (text) and `subnet_name` (text, the subnet's inventory key; added in phase B); VLAN fields `dhcp_dns_servers` (JSON list of IPs), `dhcp_lease_time` (integer, seconds) and `dhcp_router` (text); `moves_to` (text; devices, IP addresses, prefixes); the IPAM role `loadbalancer` for mini's pool prefix. NetBox's built-in IP role `vip` needs nothing, and the house `supernet` and HE prefix already exist as an aggregate and a container prefix. Readers per field: [docs/NETBOX.md](../../../docs/NETBOX.md#inventory-fields-2920) |
| `cloud.tf` | the cloud scaffolding the `network` stack writes the ZTNet droplet into: site `digitalocean`, cluster type `cloud`, cluster `digitalocean-sfo3`, device role `ztnet` (`vm_role`). The `network` stack looks them up by name and creates none; this stack reads nothing from it |
| `users.tf` | a user, a group, object permissions and a v2 API token for each writer below, and the token's Doppler secret |
| `kea_webhooks.tf` | the Kea reservation sync's trigger (#2886): a webhook per Kea peer (`http://<address>:8091/`, ns3 and ns4 from `inventory/hosts.yaml`, the port from the kea role's defaults) and an event rule each, on create, update and delete of IP addresses, interfaces, MAC addresses, devices, VMs and VM interfaces; the shared signing secret (`random_password`), written to `ansible/prd` `KEA_SYNC_WEBHOOK_SECRET` for the Kea role. The body carries no object data (event, model, time), since the listener ignores it |

| User | Permissions | Token written to |
| --- | --- | --- |
| `netbox-export` | view on the 15 object types the nightly export reads | `k8s-at-home/min` `NETBOX_EXPORT_TOKEN` |
| `ansible-facts` | view on dcim, ipam and virtualization models and tags; change on devices, VMs and interfaces; add on MAC addresses, platforms, manufacturers and device types; nothing on ipam | `tf-at-home/prd` `NETBOX_FACTS_TOKEN` (laptop only: it can steer the NetBox inventory) |
| `netbox-discovery` | view on dcim, ipam and virtualization models and tags; add on devices (status `planned`, role `discovered`), interfaces, IP addresses and MAC addresses (each only on a device with role `discovered`); change on interfaces of `discovered` devices and on devices (last-seen); no delete, no change on ipam or VMs. **Gap:** the device change is unconstrained (last-seen on promoted devices needs it), so this token can change any device's role, tags, status or primary IP, as the fact play's can; hence laptop-only | `tf-at-home/prd` `NETBOX_DISCOVERY_TOKEN` (laptop tasks only) |
| `netbox-discovery-cluster` | the same as `netbox-discovery`, except that the device change is constrained to role `discovered` and status `planned`: it can change only drafts, and NetBox refuses (403, rolled back) a change that moves one out of the constraint, such as status `active` (NetBox 4.7.7 `netbox/api/viewsets/__init__.py` `perform_update` then `mixins.py` `_validate_objects`). No last-seen on promoted devices | `k8s-at-home/min` `NETBOX_DISCOVERY_TOKEN` (the nightly `network/netbox-discovery` CronJob; the cluster can read it) |
| `netbox-network` | the network collector (`task netbox:network`): view on dcim, ipam, virtualization, tags, cables and custom fields; change on devices only with the tag `network-collector` and a role in `network_device_roles` (`unmanaged`, `discovered`); add on platforms, manufacturers and device types; add and change on interfaces of those same devices only (never a host's); add, change and delete on cables tagged `discovered-cable` only. Nothing on ipam or VMs, so it can't steer the Ansible inventory beyond those few devices | `tf-at-home/prd` `NETBOX_NETWORK_TOKEN` (laptop tasks only) |
| `netbox-reserve` | `task netbox:reserve`: view on devices, interfaces, MACs, tags, IP addresses, prefixes and VMs; add and change IP addresses only inside the subnets flagged `kea_reservations` in `inventory/sites.yaml` (read by the stack); delete IP addresses only there (tagged `dhcp-reservation`) or with status `dhcp` (old router leases); change devices with status `active` and role `unmanaged` whose primary IPv4 is empty, `dhcp` or inside a reservation subnet (it can change any field of them, not only the primary IP: NetBox permissions can't restrict fields); IP add/change also requires an active `unmanaged` device. Empty constraint lists are refused by a precondition | `tf-at-home/prd` `NETBOX_RESERVE_TOKEN` (laptop only). Verified against NetBox 4.7.7 source: `net_host_contained` is registered on `IPAddressField` (ipam/fields.py), and the dicts of a constraint list are ORed |
| `network-stack` | the `network` stack's apply: view on the 12 types its provider reads (sites, clusters and cluster types, device roles, platforms, VMs, VM interfaces, IP addresses, prefixes (the apartment's ULA), tags, tenants, custom field definitions); add, change and delete on one VM only: name `ztnet.rtrox.io`, cluster `digitalocean-sfo3`, role `ztnet` (so it can't create a VM in another role, which would put it in another Ansible group, or another name), on that VM's interfaces, and on IP addresses assigned to those interfaces. Setting the primary IP is a change to the VM. Nothing else: no devices, no roles, no scaffolding. **Limit:** it can set `dns_name`, tags and status on its own IP, which DNS and Kea tooling read from NetBox: when they read NetBox, they must filter this cluster | `tf-at-home/prd` and `tf-at-home/ci-apply` `NETBOX_NETWORK_STACK_TOKEN` |
| `network-stack-plan` | the same view permissions, nothing else | `tf-at-home/ci` `NETBOX_NETWORK_STACK_TOKEN` (same key name, so the stack's `provider_keys` finds it in every config) |
| `proxmox-stack` | the `proxmox` stack's apply (#2917): view on the 13 types its provider reads (sites, clusters and cluster types, device roles, platforms, devices (the pve node), VMs, VM interfaces, MAC addresses, IP addresses, tags, tenants, custom field definitions); add, change and delete on VMs in cluster `pve` whose role is one of the inventory's `vms` child groups (`pve_vm_roles`, read from `inventory/hosts.yaml`: `devvms`, `dns_primary`, `runners`), on those VMs' interfaces, and on IP and MAC addresses assigned to those interfaces. Setting the primary IP is a change to the VM, the primary MAC a change to the interface. Nothing else: no devices, roles, clusters or scaffolding. A VM in a new `vms` group needs this stack applied first, or the proxmox apply gets a 403. **Limit:** like `network-stack`, it can set `dns_name`, tags and status on those IPs | `tf-at-home/prd` and `tf-at-home/ci-apply` `NETBOX_PROXMOX_STACK_TOKEN` |
| `proxmox-stack-plan` | the same view permissions, nothing else | `tf-at-home/ci` `NETBOX_PROXMOX_STACK_TOKEN` (same key name) |
| `mini-stack` | the `clusters/mini` stack's apply (its `netbox.tf`, mini's nodes): view on the 12 types its provider reads (sites, device roles, device types, manufacturers, platforms, devices, interfaces, IP addresses, prefixes (the nodes' site and prefix length, #2920 phase C4), tags, tenants, custom field definitions); add, change and delete on devices whose name is one of mini's nodes (`mini_node_names`: the hosts of `inventory/hosts.yaml` in the `mini-nodes` subnet, node01-03.mini.rtrox.io; that stack itself reads them from `topf.yaml`), on those devices' interfaces, and on IP addresses assigned to those interfaces. Setting the primary IP is a change to the device. Nothing else: no MACs, roles, device types or scaffolding. A new node needs this stack applied first, or the mini apply gets a 403. **Limit:** NetBox can't restrict fields, so it can change any field of those three devices (role, status, the local config context the knot role reads), and `dns_name`, tags and status on their IPs; the `clusters/mini` stack ignores the fields it doesn't own | `tf-at-home/prd` and `tf-at-home/ci-apply` `NETBOX_MINI_STACK_TOKEN` |
| `mini-stack-plan` | the same view permissions, nothing else | `tf-at-home/ci` `NETBOX_MINI_STACK_TOKEN` (same key name) |
| `truenas-stack` | the `truenas` stack's plans and applies (its `netbox.tf`, the NAS's apps address, #2920 phase C4): view only, constrained to the device named `nas.rtrox.io` (`truenas_nas_device`) and the IP addresses on its interfaces, the two lists its data sources read. No write user: the stack only reads NetBox, so prd, ci-apply and ci hold the same token. Renaming the NAS in NetBox needs this stack and the truenas stack's `netbox.tf` changed together | `tf-at-home/prd`, `tf-at-home/ci-apply` and `tf-at-home/ci` `NETBOX_TRUENAS_STACK_TOKEN` (the same token in all three) |
| `kea` | view on the sites, devices, interfaces, MACs, VLANs, prefixes, ranges, IP addresses, VMs, VM interfaces and tags reservations come from | `ansible/prd` `NETBOX_KEA_TOKEN` |
| `kea-sync` | the Kea reservation sync on the Pis (#2886): view on IP addresses, interfaces, MAC addresses, devices, VMs, VM interfaces and tags, nothing else (no prefixes, ranges, VLANs or sites). The Kea role copies it to ns3/ns4 root-only, so the Pis hold this narrower token, not `NETBOX_KEA_TOKEN`. It needs no view on clusters or device roles: the sync reads a VM's `cluster.name` and a device's `role.slug` from the nested objects, which NetBox renders from the parent without a permission check (NetBox 4.7.7 `netbox/api/serializers/base.py`: only input, `to_internal_value`, is restricted by user; the viewset restricts the top-level queryset). If a later NetBox hides them, the sync fails closed (a VM with no cluster is a problem; an unknown role passes only the role check, and the tag and name checks still apply) | `ansible/prd` `NETBOX_KEA_SYNC_TOKEN` |
| `ansible-inventory` | view on the inventory models, tags and config contexts | `ansible/prd` `NETBOX_INVENTORY_TOKEN` |

Each token is a plain string (`nbt_<key>.<secret>`), written once at creation. The
users' passwords are random, kept only in the encrypted state, and never used:
the accounts exist for their tokens. The tokens for `ansible/prd` and
`k8s-at-home/min` go through the write tokens foundation makes
(`doppler_writes`); those for `tf-at-home` go through the default Doppler
provider, the owner's token, because `tf-at-home` has no write token.

The `generic` manufacturer and device type that a discovery draft gets are
seeded by `task netbox:sync` and not managed here.

The `network-stack` and `proxmox-stack` constraints are applied by NetBox on add
and on change (`_validate_objects` after `perform_create` and `perform_update`,
NetBox v4.7.7 `netbox/api/viewsets/mixins.py`). The IP and MAC constraints'
`vminterface` is the related_query_name of `VMInterface.ip_addresses` and
`VMInterface.mac_addresses` (v4.7.7 `virtualization/models/virtualmachines.py`).
The `mini-stack` constraints work the same way; its IP constraint's `interface`
is the related_query_name of `Interface.ip_addresses` (v4.7.7
`dcim/models/device_components.py`).

## Provider

`e-breuninger/netbox` 6.0.1 (a complete rewrite from 5.x). Its documented NetBox
support is 4.6.8 to 4.6.10; 4.7 is untested upstream, so the provider logs a
non-blocking warning at startup against NetBox 4.7.x. `netbox_token` supports v2
tokens (the default, `version = 2`; the secret is returned on creation only).
Credentials: the admin token `NETBOX_WRITE_TOKEN` (`tf-at-home/prd`) as
`NETBOX_API_TOKEN`; the server URL is the `netbox_url` global in
`terraform/terramate.tm.hcl`. When NetBox moves to a Pi, only that URL changes.

## Before the first plan

1. **The owner's admin token must exist:** `NETBOX_WRITE_TOKEN` in
   `tf-at-home/prd`, a token of a superuser with write access (it creates
   users, permissions and tokens). `TOFU_STATE_PASSPHRASE_LAPTOP` must exist too.
2. **Tag ids: done for the first apply.** `existing_tag_ids` in `imports.tf`
   already holds the ids of `dhcp`, `gateway`, `inventory-sync` and `mac-import`
   (read from NetBox); `managed-by-terraform` and `ansible-managed` don't exist
   and are created. The colours match NetBox's. The descriptions are the
   scripts' own and weren't compared with NetBox's, so the first plan may show
   an in-place description change on an imported tag.
3. **`NETBOX_EXPORT_TOKEN`** in `k8s-at-home/min` is created by the first apply,
   or overwritten if one exists (a hand-made one); the export picks the new one
   up when its ExternalSecret refreshes. Delete any hand-made token in NetBox
   afterwards.
4. **Check the plan before applying:** every imported tag must show no change
   to `name` or `slug` (colour or description changes only). Tags and custom
   fields have `prevent_destroy`.

## Rotating a token

```sh
task tf:plan STACK=netbox -- -replace='netbox_token.writer["ansible-facts"]' -out=<absolute scratchpad path>
task tf:apply STACK=netbox -- <same path>
```

The plan shows the token and its Doppler secret changing; the old token is
revoked at once, so run the consumer after the apply (the export's ExternalSecret
refreshes itself; for `ansible-facts`, the next `task ansible:*` reads Doppler).
Use `netbox-export` the same way. The tokens have no expiry and no
allowed IPs; rotation is by `-replace` only.

**The Kea webhook secret** rotates the same way,
`-replace=random_password.kea_sync_webhook`: the apply updates both webhooks and
`KEA_SYNC_WEBHOOK_SECRET`; then apply Kea (ns4, then ns3) so the listeners read
it. Until then the listeners refuse NetBox's hooks (403), and the hourly drift
check still brings changes in.

## Notes

- `inventory_read_types` in `users.tf` lists the dcim, ipam and virtualization
  models by hand. A future reader of another model (config contexts, platforms
  beyond view) needs it added there.
- Doppler writes go to configs other stacks and the cluster read; a plan shows
  the secret as changed without its value.
