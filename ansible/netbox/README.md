# NetBox seed

NetBox is the network's source of truth (issue #2573). `sync.yaml` seeds it once from [`inventory/sites.yaml`](../../inventory/sites.yaml) and `hosts.yaml`; after that the owner edits NetBox and the YAML leaves git.

- **Create-only:** it reads what NetBox has, then creates only the objects that are missing. It never modifies or deletes an existing object (tags, descriptions, device type, interface type, primary IPs: all stay as they are; the one fill-in is a synced device whose primary IPv4 is still empty, e.g. after a run that failed before that step), so edits made in NetBox survive every run. Everything it creates has the tag `inventory-sync`. The last step is a read-only warning, by name and field name, listing tagged objects whose status, description, address, DNS name, VLAN id or prefix differ from the YAML, or that are no longer in it.
- **What goes where:** `supernet` is an Aggregate (RIR "RFC 1918"). Each site is a Site (`permanent` and `temporary` are active, a `free` block planned) plus its `block` as a container Prefix. Each VLAN is a site-scoped VLAN plus its `cidr` as a Prefix linked to it; `subnets` and IPv6 prefixes are Prefixes, `dhcp` an IP Range (tag `dhcp`), `router` an IP address (tag `gateway`; skipped with a warning if it is outside its VLAN). Each host with an `address` is a Device (placeholder Manufacturer and DeviceType "generic", a role from its first inventory group, status offline for the `offline` group), with one interface (`eth0`, or `static_network_interface` if set), its address (and `app_address`, `extra_addresses`) assigned and the first set as primary IPv4 where none is set yet (never replacing one, never on untagged objects). `dns-vip` and `dns-vip-apartment` are bare IP addresses with role VIP. Each LoadBalancer pool is a bare Prefix (no VLAN); its role, `moves_to` and reserved addresses are the seed's, below. `ansible_host`, `moves_to` and the group vars stay out.
- **No VMs:** hosts in the `vms` group (Proxmox VMs) are skipped, except for their role and the Cluster `pve` (type `proxmox`): the `proxmox` Terraform stack registers each VM with its interface, MAC, IP and primary IP, and deletes them on destroy (#2917). The sync neither reads nor creates VMs.
- **No mini nodes:** hosts in the `mini-nodes` subnet (node01-03.mini) are skipped too, except for their role (`unmanaged`) and the `generic` device type: the `clusters/mini` Terraform stack registers each node's device, interface, IP and primary IP (`netbox.tf`).
- **References are slugs:** sites, roles, the manufacturer, the cluster type and the RIR are referred to by slug, so the collection's name-to-slug rule can't miss them (the unit tests check it).
- **MACs:** only ever entered in the NetBox UI. The sync never creates, edits or references MAC address objects and never sets an interface's MAC. No MAC, SSID or WAN address goes in this repo.
- **Run it** (laptop only; needs the NetBox API token in Doppler `tf-at-home/prd`, key `NETBOX_WRITE_TOKEN`, which the task reads alone):

```sh
task netbox:render      # the desired state as JSON, nothing secret
task netbox:test        # unit tests (also part of task inventory:check)
task netbox:sync-check  # lists what it would create, changes nothing
task netbox:sync        # creates the missing objects
```

The #2920 inventory fields (prefix, VLAN, pool and host fields on objects that exist) are not the sync's: `task netbox:seed-inventory-check` previews and `task netbox:seed-inventory CONFIRM=yes` writes them once (`seed_inventory.py`; refused after the freeze, `inventory/.frozen`), and `task inventory:parity` (`inventory_parity.py`, read-only) compares them; see [docs/NETBOX.md](../../docs/NETBOX.md#seeding-the-fields-phase-b).

Files: `inventory_to_netbox.py` (YAML to desired state), `netbox_keys.py` and `filter_plugins/` (what exists, what is missing, the report), `sync.yaml`, `requirements.*` (the pinned collection and Python packages).

## Fact play

`facts.yaml` records what each host observes about itself, with the `ansible-facts` NetBox user (view on the inventory models; change on devices, VMs and interfaces; add on platforms, manufacturers, device types and device-interface MACs; no delete, no ipam writes). Run it from the laptop:

```sh
task netbox:facts-check   # --check --diff: names the fields it would change per host
task netbox:facts         # writes them
```

- **Controller-side writes:** hosts only gather facts (`hardware`, `network`); every NetBox call is `delegate_to: localhost` with `NETBOX_FACTS_TOKEN` (Doppler `tf-at-home/prd`, laptop only). The inventory is the same as the `ansible:*` tasks' (`inventory/netbox.yaml`, so the task also exposes `NETBOX_INVENTORY_TOKEN`); hosts in `offline` or `unmanaged` are skipped.
- **Partial PATCHes:** a GET, then a PATCH of only the fields that differ (`netbox_facts.py` and `filter_plugins/netbox_facts_filter.py` compute it; the netbox.netbox modules send whole objects and replace tag lists, so only `uri` is used). A second run is a no-op.
- **Physical devices:** `serial` (DMI, or the Pi's device tree), `platform` (created if missing), `device_type` only while it is the seed's `generic` (manufacturer and type created if missing, once per run before the per-host writes, so hosts sharing a model don't race; VMs and hypervisor DMI vendors never get one; DMI placeholders like "To Be Filled By O.E.M." are ignored), custom fields `os_version`, `kernel`, `cpu_model`, `memory_mb`, `facts_updated` (stamped only when another fact changed). The primary MAC is set only when the interface holding the primary IP has none (MAC object tagged `ansible-managed`); a different one is reported as `MAC differs on <host> <iface>`, never replaced, a MAC is also reported and left when the interface already has MAC objects without a primary, when the MAC exists on another NetBox object, or when the interface is a bridge or bond (pve's `vmbr0`: its NIC's MAC comes from the router import or the UI). A failed write stops the host with the HTTP status and the response's field names.
- **TrueNAS:** the probe also reads `/etc/version` where `midclt` exists, so the platform is `TrueNAS <train>` (slug `truenas-25-04`; builds before 25.04 keep "SCALE": `truenas-scale-22-12`) and `os_version` reads `TrueNAS 25.04.2.1`, not Debian. The play's `become` needs the NAS admin user to have sudo (see `roles/truenas/README.md`).
- **VMs:** `os_version`, `kernel` and `facts_updated`. `vcpus` or `memory` differing from NetBox (memory beyond 15%, since the guest sees a little less) is reported only; no MAC is written.
- **Matching:** the NetBox object is found by the inventory hostname; the host's interface is the one whose IPv4 equals NetBox's primary IP.
- **Output safety:** tasks are `no_log` and `diff: false`; the report lines carry host and field names only. A failing NetBox call therefore shows as "censored".
- **Tests:** `tests/test_netbox_facts.py` (part of `task netbox:test`).

## Discovery

`discovery.py` (`task netbox:discover-check`, `task netbox:discover`) drafts devices for hosts the network sees and NetBox doesn't know, with the `netbox-discovery` user (view on the inventory models; add on devices, interfaces, IPs and MACs only as drafts, role `discovered`; change on devices and draft interfaces; no VMs, no delete). Sources: RouterOS 7 REST (`/rest/ip/dhcp-server/lease`, `/rest/ip/arp`, user `netbox-ro`, password `ROUTEROS_NETBOX_RO`), routers from `ROUTEROS_HOSTS` (default the apartment router; routers aren't NetBox devices); Kea leases are a stub (#2670).

- **New MAC and new IP**, inside a prefix NetBox knows: a device with status `planned`, tag `discovered`, role `discovered`, type `generic`, interface `eth0` with the MAC (primary) and the IP (status `dhcp`). The site and the mask come from the IP's VLAN-level prefix (the least specific prefix that has a VLAN, the /16: not the role /24s and /23s inside it, and never a `container`); with none, the address is skipped (`skip-unknown-prefix`). NetBox 4.7 returns `scope_type`/`scope_id` on prefixes, which is what is read. Named after the DHCP hostname (sanitized; `-disc-<last octet>` on a collision), else `disc-<a>-<b>-<c>-<d>`.
- **Known MAC** on a device interface: only `discovered_last_seen` is stamped, on that device (a MAC on a VM interface is skipped). Nothing else is ever changed, so a promoted device is untouched. `discovery-ignore` devices are skipped. An unknown MAC on an IP NetBox already has is skipped (fill the MAC with `task netbox:import-macs`).
- **Excluded VLANs:** addresses in the `guest` VLAN's prefixes never get a draft (`skip-excluded-vlan`; `--exclude-vlan NAME` or `DISCOVERY_EXCLUDE_VLANS`, comma list, default `guest`, empty for none). Known MACs there still get last-seen. Locally administered (private) MACs are kept on purpose: phones use one per network, and on a trusted VLAN the owner may want them as devices; tag the junk `discovery-ignore`.
- **Interrupted runs:** a draft is made in the order device, interface, MAC, IP (the IP is created already assigned to the interface; discovery never sets a primary IP). The next run finishes it: a draft with a MAC gets its missing IP and primary MAC, and a draft without one (same name) is reused, not duplicated.
- **Stale draft IP:** an unknown MAC on an address that only a `discovered` draft holds (a reused pool address) is reported as `stale-draft-ip` with the draft's name and nothing is changed: delete or ignore the old draft in NetBox.
- **Check mode** also looks up the role, device type and tag (read only), so a missing one fails there. A missing `discovered_last_seen` field prints a warning.
- **`discovered_last_seen` belongs to discovery:** no Terraform stack may manage it on a device (an apply would reset it; VMs are excluded anyway).
- **TLS:** set `ROUTEROS_TLS_FINGERPRINT` (SHA-256 of the router's self-signed certificate) to pin it; without it the certificate must verify normally. Never an unchecked connection.
- **Output** is counts by kind and device names; never a MAC, IP or token.
- **Tests:** `tests/test_discovery.py` (part of `task netbox:test`).

## Inventory from NetBox

[`inventory/netbox.yaml`](../../inventory/netbox.yaml) is an `nb_inventory` config that rebuilds `inventory/hosts.yaml`'s groups and host vars from NetBox, read with the view-only `NETBOX_INVENTORY_TOKEN` (Doppler `ansible/prd`). `ansible.cfg`, the `ansible:*` tasks and the fact play read it; hosts.yaml stays for Terraform and the inventory checks.

```sh
task netbox:inventory-test   # the config through the real plugin, against a fake NetBox (no network)
task netbox:inventory-diff   # NetBox against hosts.yaml: hosts, groups, every host var incl. group_vars; exit 1 on differences (`task inventory:parity` is the gate for the YAML readers; this one stays until phase C5)
task netbox:inventory-snapshot  # save the inventory for OFFLINE=true runs (inventory/.netbox-snapshot.yaml, 0600, gitignored)
```

`inventory_snapshot.py` writes the snapshot (host vars by allowlist, no group vars, strings tagged `!unsafe`; runs the pre-flight's checks from `ansible/preflight_groups.yaml` and keeps the old file if they fail; `tests/test_inventory_snapshot.py`, and `tests/test_ansible_checks.py` through real ansible). `ansible:check`, `apply` and `upgrade` refresh it before each run; `OFFLINE=true` uses it when NetBox is down. See docs/NETBOX.md.

`inventory_diff.py` is the comparer (standard library; `tests/test_inventory_diff.py`). The mapping, the comparer's rules and the data NetBox still needs are in [docs/NETBOX.md](../../docs/NETBOX.md), "Ansible inventory from NetBox".

## Backup and restore

The `network/netbox-export` CronJob (`cluster-apps/mini/network/netbox-export`, 09:30 UTC daily) is the standalone, off-site copy of NetBox. It sits on top of CNPG's whole-cluster Barman backups and the media PVC's Volsync. Each run writes to `nas.rtrox.io:/mnt/rusty/backups/netbox/<YYYY-MM-DD>/` and to B2 (`netbox/<YYYY-MM-DD>/` in `k8s-mini-rtrox-io-secrets-backup`, Object Lock compliance 90 days):

- `netbox.dump.pq.age`: a `pg_dump -Fc` of the `netbox` database only.
- `netbox-inventory.json.pq.age`: the break-glass inventory, a JSON bundle of the core API listings (sites, regions, vlans, vlan-groups, prefixes, ip-ranges, ip-addresses, devices, device-roles, interfaces, mac-addresses, virtual-machines, vm-interfaces, clusters, tags) under a `meta` object (export time, NetBox version). The tooling that reads it when NetBox is down comes later (#2573); until then it is plain JSON after decryption.
- `manifest.txt`: file names, sizes, sha256 of each ciphertext, object counts per kind. No values.

Both files are age-encrypted to the post-quantum recipients (`AGE_PQ_RECIPIENTS`, the same as the Doppler export), so any of those identities opens them. Do this on the laptop, in a directory outside the repo:

```sh
age -d -i <identity-file> -o netbox.dump netbox.dump.pq.age
age -d -i <identity-file> -o netbox-inventory.json netbox-inventory.json.pq.age
sha256sum netbox.dump.pq.age netbox-inventory.json.pq.age
```

Compare the two sha256 values with `manifest.txt`.

Restore the database into a fresh, empty one (never over a live NetBox), then point a NetBox at it:

```sh
createdb -h <host> -U <owner> netbox_restore
pg_restore -h <host> -U <owner> -d netbox_restore --no-owner --role=<owner> netbox.dump
```

`--no-owner` makes every object belong to the restoring role. A NetBox of the same version or newer then runs its migrations on start. The dump holds everything NetBox keeps in Postgres, including the API token hashes, so treat the plaintext like a secret and delete it afterwards. Uploaded media (image attachments) is on the PVC, which Volsync backs up.

Monitoring: a healthchecks.io check (`netbox_export_ping_url` in Doppler `HEALTHCHECKS`; period 1 day, grace 1h; Discord and email) pings at start, success and failure.

## MACs from a router lease export

`task netbox:import-macs FILE=<lease export>` previews; add `APPLY=true` to write. FILE is a MikroTik `/ip dhcp-server lease export terse` (plain `export` also works; `print detail` is refused), kept local: never commit, paste or print it.

- **Matching:** each lease is matched to the NetBox IP with that address, then to the interface the IP is on (device or VM).
- **What it writes:** the MAC is created on that interface and made its primary, only when the interface has no primary MAC and the MAC isn't already in NetBox. It never replaces, moves or deletes, and tags what it creates `mac-import`.
- **Skipped:** an interface that leases with different MACs point at (e.g. a stale lease for an alias address) is skipped for a hand fix.
- **Not in NetBox:** leases with no NetBox IP are listed by address and comment.
- **Output:** names, addresses and counts only, never a MAC.
