# Inventory

Source of truth for addressing, replacing the "Home Network VLANs & Addresses" spreadsheet.

- [`sites.yaml`](sites.yaml): sites (house, apartment, and the two free blocks), their VLANs, subnets, DHCP ranges (and, where known, a VLAN's DHCP options `dns_servers` and `lease_time` in seconds, read by Kea; the router must sit inside such a VLAN), IPv6 prefixes, cluster pod ranges, LoadBalancer pools and firewall rules.
- [`hosts.yaml`](hosts.yaml): hosts in Ansible's YAML inventory format. Every host has `site` and `vlan` (keys into `sites.yaml`), and where known `address`, `subnet` and `dns_name`. `app_address` is a second address on the same interface (an alias, e.g. the NAS's address for its apps), checked like `address`. A host with both `app_address` and `moves_to` must set `app_address` in `moves_to` too (an error otherwise). Hosts in the `unmanaged` group need DNS but don't run Ansible plays; plays targeting `all` exclude it.
- [`netbox.yaml`](netbox.yaml): not data, an Ansible inventory plugin config that reads the same hosts from NetBox (#2573). **Ansible uses it** (`ansible.cfg`, the `ansible:*` tasks); `hosts.yaml` stays for Terraform and `task inventory:check`, so keep it in step; `task netbox:inventory-diff` compares them ([docs/NETBOX.md](../docs/NETBOX.md), "Ansible inventory from NetBox"). It sits here so `group_vars/` and the `sites.yaml` lookups work for it too. **Always pass a file with `-i`**, never `-i inventory/` (the whole directory would load both `hosts.yaml` and `netbox.yaml` and merge them), and never hosts.yaml to a play: `ansible/preflight.yaml` refuses it. Use `task ansible:*`. `.netbox-snapshot.yaml` (generated, gitignored) is the offline copy.
- [`schema/`](schema): JSON Schemas for both files.
- [`check.py`](check.py): the validator. Beyond the schemas it enforces that each address is inside its VLAN's CIDR and its subnet, that subnets sit inside their VLAN and don't overlap, that every site block lies inside the `supernet`, that each reserved LoadBalancer address (and its `moves_to`) is inside its pool, that addresses, `moves_to` destinations and DNS names are unique, and that no host address (`address`, `app_address`, `extra_addresses`) or reserved address sits in a /24 that a VLAN's `dhcp` pool touches: Kea's DDNS key may write every PTR there (issue #2556), so a static host there would get its PTR from Kea. `tests/` has its unit tests (run by `task inventory:check`).

```sh
task inventory:check
```

CI runs the same check on every PR that touches `inventory/`. Warnings (a router outside its VLAN, for an address still to confirm) don't fail it.

`group_vars/` is committed. The SSH user is `rtrox` on every host (`all.yaml`).

`TODO` comments mark values the sheet got wrong or didn't have; they are open questions, not decisions.
