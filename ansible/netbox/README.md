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

Monitoring: a healthchecks.io check (`netbox_export_ping_url` in Doppler `HEALTHCHECKS`; period 1 day, grace 2h; Discord only) pings at start, success and failure.

## MACs from a router lease export

`task netbox:import-macs FILE=<lease export>` previews; add `APPLY=true` to write. FILE is a MikroTik `/ip dhcp-server lease export terse` (plain `export` also works; `print detail` is refused), kept local: never commit, paste or print it.

- **Matching:** each lease is matched to the NetBox IP with that address, then to the interface the IP is on (device or VM).
- **What it writes:** the MAC is created on that interface and made its primary, only when the interface has no primary MAC and the MAC isn't already in NetBox. It never replaces, moves or deletes, and tags what it creates `mac-import`.
- **Skipped:** an interface that leases with different MACs point at (e.g. a stale lease for an alias address) is skipped for a hand fix.
- **Not in NetBox:** leases with no NetBox IP are listed by address and comment.
- **Output:** names, addresses and counts only, never a MAC.
