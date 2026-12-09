# NetBox seed

NetBox is the network's source of truth (issue #2573). `sync.yaml` seeds it once from [`inventory/sites.yaml`](../../inventory/sites.yaml) and `hosts.yaml`; after that the owner edits NetBox and the YAML leaves git.

- **Create-only:** it reads what NetBox has, then creates only the objects that are missing. It never modifies or deletes an existing object (tags, descriptions, device type, interface type, primary IPs: all stay as they are; the one fill-in is a synced device or VM whose primary IPv4 is still empty, e.g. after a run that failed before that step), so edits made in NetBox survive every run. Everything it creates has the tag `inventory-sync`. The last step is a read-only warning, by name and field name, listing tagged objects whose status, description, address, DNS name, VLAN id or prefix differ from the YAML, or that are no longer in it.
- **What goes where:** `supernet` is an Aggregate (RIR "RFC 1918"). Each site is a Site (`permanent` and `temporary` are active, a `free` block planned) plus its `block` as a container Prefix. Each VLAN is a site-scoped VLAN plus its `cidr` as a Prefix linked to it; `subnets` and IPv6 prefixes are Prefixes, `dhcp` an IP Range (tag `dhcp`), `router` an IP address (tag `gateway`; skipped with a warning if it is outside its VLAN). Each host with an `address` is a Device (placeholder Manufacturer and DeviceType "generic", a role from its first inventory group, status offline for the `offline` group), or a VirtualMachine in Cluster `pve` for the `vms` group, with one interface (`eth0`, or `static_network_interface` if set), its address (and `app_address`, `extra_addresses`) assigned and the first set as primary IPv4 where none is set yet (never replacing one, never on untagged objects). `dns-vip` and `dns-vip-apartment` are bare IP addresses with role VIP. `ansible_host`, `moves_to` and the group vars stay out.
- **References are slugs:** sites, roles, the manufacturer, the cluster type and the RIR are referred to by slug, so the collection's name-to-slug rule can't miss them (the unit tests check it).
- **MACs:** only ever entered in the NetBox UI. The sync never creates, edits or references MAC address objects and never sets an interface's MAC. No MAC, SSID or WAN address goes in this repo.
- **Run it** (laptop only; needs the NetBox API token in Doppler `tf-at-home/prd`, key `NETBOX_WRITE_TOKEN`, which the task reads alone):

```sh
task netbox:render      # the desired state as JSON, nothing secret
task netbox:test        # unit tests (also part of task inventory:check)
task netbox:sync-check  # lists what it would create, changes nothing
task netbox:sync        # creates the missing objects
```

Files: `inventory_to_netbox.py` (YAML to desired state), `netbox_keys.py` and `filter_plugins/` (what exists, what is missing, the report), `sync.yaml`, `requirements.*` (the pinned collection and Python packages).
