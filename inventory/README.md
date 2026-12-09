# Inventory

Source of truth for addressing, replacing the "Home Network VLANs & Addresses" spreadsheet.

- [`sites.yaml`](sites.yaml): sites (house, apartment, and the two free blocks), their VLANs, subnets, DHCP ranges (and, where known, a VLAN's DHCP options `dns_servers` and `lease_time` in seconds, read by Kea; the router must sit inside such a VLAN), IPv6 prefixes, cluster pod ranges, LoadBalancer pools and firewall rules.
- [`hosts.yaml`](hosts.yaml): hosts in Ansible's YAML inventory format. Every host has `site` and `vlan` (keys into `sites.yaml`), and where known `address`, `subnet` and `dns_name`. `app_address` is a second address on the same interface (an alias, e.g. the NAS's address for its apps), checked like `address`. A host with both `app_address` and `moves_to` must set `app_address` in `moves_to` too (an error otherwise). Hosts in the `unmanaged` group need DNS but don't run Ansible plays; plays targeting `all` exclude it.
- [`schema/`](schema): JSON Schemas for both files.
- [`check.py`](check.py): the validator. Beyond the schemas it enforces that each address is inside its VLAN's CIDR and its subnet, that subnets sit inside their VLAN and don't overlap, that every site block lies inside the `supernet`, that each reserved LoadBalancer address (and its `moves_to`) is inside its pool, and that addresses, `moves_to` destinations and DNS names are unique.

```sh
task inventory:check
```

CI runs the same check on every PR that touches `inventory/`. Warnings (a router outside its VLAN, which is a known TODO) don't fail it.

`group_vars/` is committed. The SSH user is `rtrox` on every host (`all.yaml`).

`TODO` comments mark values the sheet got wrong or didn't have; they are open questions, not decisions.

## NetBox sync

[NetBox](https://netbox.rtrox.io) is becoming the source of truth (issue #2573); until the consumers move, these YAML files stay it, and `ansible/netbox/` copies them into NetBox, one way.

- **What goes where:** `supernet` is an Aggregate (RIR "RFC 1918"). Each site is a Site (`permanent` and `temporary` are active, a `free` block planned) plus its `block` as a container Prefix. Each VLAN is a site-scoped VLAN plus its `cidr` as a Prefix linked to it; `subnets` and IPv6 prefixes are Prefixes, `dhcp` an IP Range (tag `dhcp`), `router` an IP address (tag `gateway`). Each host with an `address` is a Device (placeholder Manufacturer and DeviceType "Generic"/"generic", a role from its first inventory group, status offline for the `offline` group), or a VirtualMachine in Cluster `pve` for the `vms` group, with one interface (`eth0`, or `static_network_interface` if set), its address (and `app_address`, `extra_addresses`) assigned and the first set as primary IPv4. `dns-vip` and `dns-vip-apartment` are bare IP addresses with role `vip`. `ansible_host`, `moves_to` and the group vars stay out.
- **Additive:** it creates and updates, never deletes. Everything it manages has the tag `inventory-sync`; the last step lists tagged objects that are no longer in the YAML, for you to delete by hand.
- **MACs:** only ever entered in the NetBox UI. The sync never creates, edits or references MAC address objects and never sets an interface's MAC. No MAC, SSID or WAN address goes in this repo.
- **Run it** (needs the NetBox API token in Doppler `tf-at-home/prd`, `NETBOX_WRITE_TOKEN`; laptop only):

```sh
task netbox:render      # the desired state as JSON, nothing secret
task netbox:test        # unit tests (also part of task inventory:check)
task netbox:sync-check  # --check --diff against NetBox
task netbox:sync        # apply
```

On a fresh NetBox, `sync-check` can't resolve objects that don't exist yet (the interfaces of new devices): run `sync` once, then check mode is a clean diff.
