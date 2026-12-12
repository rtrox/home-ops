# Ansible

Configuration for the non-Kubernetes machines: the Raspberry Pi / Orange Pi boxes that run DNS (`ns1`, `ns2`, `ns3`, `ns4`) and the mDNS reflector (`avahi`). Everything here runs as Docker containers managed by systemd units, so each role mostly templates a `.service` file and enables it.

## Hosts

| Host             | Address     | Group   | Notes                                        |
| ---------------- | ----------- | ------- | -------------------------------------------- |
| `ns1.rtrox.io`   | 172.30.99.1 | `dns`   | Blocky + keepalived `MASTER`, Tailscale      |
| `ns2.rtrox.io`   | 172.30.99.2 | `dns`   | Blocky + keepalived `BACKUP`, Tailscale      |
| `avahi.rtrox.io` | 172.30.99.3 | `avahi` | VLAN interfaces (200, 300) + Avahi reflector |
| `ns3.rtrox.io`   | 172.21.99.3 | `dns_apartment_pis` (in `pis`) | Apartment resolver Pi: Blocky + Valkey + keepalived `MASTER` (VIP 172.21.99.10), Knot secondary, Kea HA primary (passive) |
| `ns4.rtrox.io`   | 172.21.99.4 | `dns_apartment_pis` (in `pis`) | Apartment resolver Pi: Blocky + keepalived `BACKUP`, Knot secondary, Kea HA standby (passive) |
| `dns-a1.rtrox.io` | 172.21.99.1 | `dns_apartment` (in `vms`) | Apartment resolver (Proxmox VM): Blocky + Valkey, no keepalived |
| `knot-primary.rtrox.io` | 172.21.99.5 | `dns_primary` (in `vms`) | Hidden Knot primary of the internal zone (Proxmox VM): `knot` role (primary mode), no public DNS record |
| `pve.rtrox.io`   | 172.21.1.21 | `proxmox` | Proxmox VE host, run with `proxmox.yaml` (see [docs/proxmox](../docs/proxmox/README.md)) |

## Setup

The hosts come from NetBox: [`inventory/netbox.yaml`](../inventory/netbox.yaml) is an `nb_inventory` config and `ansible.cfg` points at it (see [docs/NETBOX.md](../docs/NETBOX.md), "Ansible inventory from NetBox"). To add or change a host for Ansible, edit NetBox; keep [`inventory/hosts.yaml`](../inventory/hosts.yaml) in step too (Terraform still reads it) and check with `task netbox:inventory-diff`. Hosts in the `unmanaged` group need DNS but run no plays, and the plays exclude them. A NetBox failure fails the run, and `preflight.yaml` (first in every playbook) stops it if a group the plays target is empty, a host is both `offline` and in a role group, a role-group host has no `ansible_host`, or the inventory isn't NetBox's. The `ansible:*` tasks run ansible-core through `uv` (pins in `netbox/requirements.txt`). When NetBox is down, `OFFLINE=true` (e.g. `task ansible:check HOST=ns2.rtrox.io OFFLINE=true`; also `1` or `yes`) uses `inventory/.netbox-snapshot.yaml`, which each NetBox-backed `check`, `apply` and `upgrade` refreshes; it prints the snapshot's age. `HOST=all` fails the pre-flight (it includes offline and unmanaged hosts); use `HOST='all:!unmanaged:!offline'`. Don't use `--start-at-task`: it skips the pre-flight (`--tags` is fine). Before running anything you need:

- **The SSH user** is `rtrox` everywhere (committed in `inventory/group_vars/all.yaml`), except a host whose NetBox local context sets `ssh_user` (the NAS; see docs/NETBOX.md). The `admin-user` role creates it with a locked password, passwordless sudo and the GitHub keys. On a brand-new host, bootstrap once as its original user: `task ansible:apply HOST=<host> -- -e ansible_user=<user>`.

- **Doppler**: `doppler login`; the tasks read `ansible/prd` (including `NETBOX_INVENTORY_TOKEN`) and `hosts-at-home/prd`.

The `geerlingguy.docker` role is installed from Galaxy, not vendored:

```sh
ansible-galaxy role install geerlingguy.docker
ansible-galaxy collection install community.general
```

SSH access is by key only (`secure-ssh` disables password auth), and the `ansible_user` needs passwordless sudo, since every play runs with `become: true`.

## NetBox fact play

`ansible/netbox/facts.yaml` records each host's serial, platform, device type, OS, kernel, CPU, memory and (when NetBox has none) primary MAC in NetBox, through the controller, with its own read/limited-write token. It targets `all:!offline:!unmanaged` and is not part of `site.yaml`. Run `task netbox:facts-check`, then `task netbox:facts` (not `task ansible:*`); details in [netbox/README.md](netbox/README.md) and [docs/NETBOX.md](../docs/NETBOX.md).

## TrueNAS

`nas.rtrox.io` has its own playbook, `truenas.yaml`, with the `truenas` role: the admin user's GitHub keys and key-only SSH, all through `midclt` (TrueNAS owns its OS; the `truenas` Terraform stack owns its configuration). Not in `site.yaml`. The UI bootstrap, the NetBox role and tag, and the root-login caveat are in [roles/truenas/README.md](roles/truenas/README.md).

```sh
task ansible:truenas-check
task ansible:truenas-apply
```

## Proxmox

`pve.rtrox.io` has its own playbook, `proxmox.yaml`, with the `proxmox` role. It is kept out of
`site.yaml`. The group vars set its SSH user and the
admin account name, both `rtrox` (see Setup).

```sh
task ansible:proxmox-check -- -e proxmox_ssh_harden=true   # dry run
task ansible:proxmox-apply
```

The role also pins `nas.rtrox.io` in `/etc/hosts` (`proxmox_static_hosts`, address from the inventory): the `truenas-nfs` storage mounts from it, and the host's resolvers are the apartment Pis, which can be down at boot (`task ansible:proxmox-apply -- --tags static-hosts` runs just that, plus the config check).

It also sets the host's resolvers through `pvesh set /nodes/<node>/dns` (`proxmox_dns_servers` in `inventory/group_vars/proxmox.yaml`, tag `dns`): the apartment's keepalived VIP, then ns3 and ns4's own addresses, all from the inventory (an ns3 or ns4 that isn't active in NetBox fails the whole proxmox play, not only the `dns` tag), search domain `rtrox.io`. Not dns-a1: it is a VM on this host, so that would be circular. The task refuses a list that isn't three distinct IPv4 addresses or contains dns-a1 or 1.1.1.1, and (installing `bind9-dnsutils`; `proxmox_dns_skip_soa_check: true` skips it) checks each answers the zone's SOA before switching; it changes only when the current setting differs. Leaving `proxmox_dns_servers` empty skips the task but does not revert; to roll back run `pvesh set /nodes/<node>/dns --dns1 1.1.1.1 --search rtrox.io` on the host (and `--delete dns2,dns3`). Check, then apply: `task ansible:proxmox-check -- --tags dns`, `task ansible:proxmox-apply -- --tags dns`.

On a fresh host, connect as root once with `-e proxmox_ssh_harden=false`, confirm the admin user
can log in by key, then run again with hardening on.

The play also keeps the Terraform PVE user's API tokens (`terraform` Administrator in
`hosts-at-home/prd`, `ci-plan` PVEAuditor in `hosts-at-home/ci`, `ci-apply` in
`hosts-at-home/ci-apply`), each stored under `PVE_TERRAFORM_API_TOKEN`. `ci-apply` uses the custom
role `TerraformCIApply` (privileges listed in `roles/proxmox/defaults/main.yaml`), created or
updated by `tasks/terraform-role.yaml` and never deleted.

## Apartment DNS (`dns-a1`)

`dns-a1` is a Proxmox VM (Debian 13) in the `dns_apartment` group, with its own play in `site.yaml`: `admin-user`, `secure-ssh`, `geerlingguy.docker`, `node-exporter`, `valkey`, `blocky`, plus `qemu-guest-agent`. It skips the Pi-only roles and keepalived. Its per-site settings are in `inventory/group_vars/dns_apartment.yaml` (Valkey on its own address, the apartment router for client-name lookups). `dns-a2` will be Blocky in mini and connect to the Valkey on dns-a1. The house Pis (`dns`) keep their own Valkey behind the keepalived VIP and are untouched by this play.

```sh
task ansible:check HOST=dns-a1.rtrox.io   # dry run first
task ansible:apply HOST=dns-a1.rtrox.io
```

Verify (the API is on port 80):

```sh
dig @172.21.99.1 example.com
dig @172.21.99.1 doubleclick.net                    # a blocked name answers 0.0.0.0
curl http://172.21.99.1/api/blocking/status
curl 'http://172.21.99.1/api/blocking/disable?duration=10m'   # pauses blocking (shared through Valkey)
```

### One Blocky config

Blocky's upstreams (DoH to Cloudflare and Quad9, with their IPs as bootstrap resolvers), blocklists, allowlists, client groups and caching live once in [`cluster-apps/components/blocky/00-shared.yaml`](../cluster-apps/components/blocky/00-shared.yaml). The `blocky` role copies it to `/etc/blocky/00-shared.yaml` and renders the per-host settings (ports, Valkey address, query log, `clientLookup`, Prometheus) from `roles/blocky/templates/host.yaml.j2` to `/etc/blocky/10-host.yaml`. Blocky runs with `--config /etc/blocky` and merges every YAML file in the folder in alphabetical order (mappings merge, lists are replaced, so keep each key in one file). The same file is rendered into mini's ConfigMap for dns-a2 (`cluster-apps/components/blocky`, a Kustomize component, since Flux only reads files below a Kustomization's path). Editing the shared file means re-applying every resolver (one at a time).

## Knot primary (`knot-primary`)

`knot-primary` is a Proxmox VM (Debian 13, 1 vCPU / 1 GiB) in the `dns_primary` group: the hidden primary of the internal `rtrox.io` zone. Its play in `site.yaml`: `admin-user`, `secure-ssh`, `geerlingguy.docker` (only for `node-exporter`), `node-exporter`, `knot` (`knot_mode: primary`), plus `qemu-guest-agent` (the Terraform VM already has the agent enabled; without it in the guest, Proxmox can't see memory use and shows ~99%).

Knot is the native CZ.NIC package, not Docker: Debian 13 ships 3.4.6, which lacks `zonefile-skip` (3.5+), so the role adds CZ.NIC's apt repo (key checked by sha256, fingerprint in `defaults/main.yaml`) and pins `knot_version` (3.6.2) with an apt preference. The zone is `rtrox.io`, unsigned; the zone file holds only SOA + NS (names of the future secondaries), everything else is written over RFC 2136 and kept in Knot's journal (`journal-content: all`, `zonefile-sync: -1`, `zonefile-load: difference-no-serial`, `serial-policy: unixtime`, `zonefile-skip` for the dynamic types). On every load the file's SOA/NS are diffed in and the serial becomes unixtime; RFC 2136 records of types not in `knot_zonefile_skip` (NS delegations, HINFO, URI) vanish on a restart, so delegations go in the zone file (`templates/zone.j2`).

It also serves the apartment's reverse zones, `20.172.in-addr.arpa` to `23.172.in-addr.arpa` (`knot_reverse_zones`, from `dns_apartment_reverse_zones` in `inventory/group_vars/all.yaml`, one per VLAN /16 in `inventory/sites.yaml`), set up the same way: a zone file each with SOA and NS (dns-a1, ns3, ns4: `knot_reverse_zone_ns`), the same journal settings (a 16M cap each), serial policy and `zonefile-skip` (which includes DHCID, Kea's records). The play checks that every apartment VLAN is a /16, that each DHCP pool lies in one reverse zone, and that each secondary carries `rtrox.io` and all the reverse zones or none. Who writes which name: [docs/INTERNAL_DNS.md](../docs/INTERNAL_DNS.md#who-writes-what).

Keys: `KNOT_TSIG` (Doppler `ansible/prd`, JSON `{<name>: {name, algorithm, secret}}` for `external-dns`, `transfer`, `tf-apply`, `tf-plan`, `kea-ddns`); the play fails if it is missing, malformed or lacks one of the five (apply the `foundation` stack before the first run that needs `kea-ddns`). `knot.conf` is `0640 root:knot`. ACLs (all keyed, with addresses):

| Key | Rights | From |
| --- | --- | --- |
| `external-dns` | update, transfer | mini's nodes 172.21.31.1-3 (pod traffic leaving the cluster is SNATed to node IPs: Cilium `bpf.masquerade`, native routing only for 10.244.0.0/16) |
| `tf-apply` | query, update | the CI runner 172.21.1.30 (`knot_tf_apply_addresses`; add the laptop there if the dns stack is applied by hand). `query` is redundant: a signed query is allowed by any ACL entry whose key and address match (Knot skips the action check for queries), and NOTAUTH comes only when none matches |
| `tf-plan` | query | the runner (it needs an entry, since it only reads) |
| `transfer` | transfer of `rtrox.io` | dns-a1 172.21.99.1, ns1 172.30.99.1, ns2 172.30.99.2, ns3 172.21.99.3, ns4 172.21.99.4, mini's nodes |
| `transfer` (ACL `transfer-reverse`) | transfer of the reverse zones | the secondaries that carry them: dns-a1, ns3, ns4, mini's nodes (`knot_reverse_transfer_addresses`); never ns1/ns2 |
| `tf-apply`, `external-dns` (ACLs `tf-apply-read`, `external-dns-read`, first on `rtrox.io`) | query only: their signed reads. Without them a signed query would hit the deny below (Knot skips the action filter and `update-owner` for queries) and get NOTAUTH, failing every dns-provider refresh | `knot_tf_apply_addresses`, `knot_external_dns_addresses` |
| `external-dns`, `tf-apply` (ACL `apt-not-static`, next on `rtrox.io`, `deny: on`) | no update at or below `apt.rtrox.io` (`update-owner-match: sub-or-equal`). Knot uses the first matching entry of a zone's list, and an update rule matches only if every record in the update does, so an update mixing `apt.rtrox.io` names with others skips it; external-dns excludes the domain (`--exclude-domains=apt.rtrox.io`) and the dns stack writes nothing there | any address |
| `kea-ddns` (ACL `kea-ddns-forward`, on `rtrox.io`) | update only: names strictly below `apt.rtrox.io` (`update-owner: name`, `update-owner-match: sub`), types A, AAAA, DHCID, TXT, ANY | ns3, ns4 (`knot_kea_ddns_addresses`, the `dns_apartment_pis` group) |
| `kea-ddns` (ACL `kea-ddns-reverse`, on the reverse zones) | update only: names strictly below the /24s of the apartment's DHCP pools (`knot_kea_ddns_reverse_names`, from `vlans.<v>.dhcp` in sites.yaml: `250-252.2x.172.in-addr.arpa` today), types PTR, DHCID, TXT, ANY | ns3, ns4 |

Knot checks `update-type` and the owner against every record in an update's update section, so one record outside the rule refuses the whole update. ANY is in both type lists because Kea 3.0 removes a released name with an RFC 2136 "delete all RRsets" (class ANY, type ANY); it can only delete, and only names the owner rule allows.

The Kea side of these ACLs (zone apexes as D2's domains, generated names only, DDNS only for pool addresses, updates from the hosts' own addresses) is in the `kea` role: see [Kea DHCP](#kea-dhcp-ns3-ns4). Once the house gets its own per-site names, tighten `knot_kea_ddns_forward_names` from `apt.rtrox.io.` to exactly them (the deny `apt-not-static` uses the same list).

Unsigned queries are answered (normal Knot); there is no host firewall on the VM (the repo has no input-firewall pattern), so reach is limited by the network. NOTIFY: `knot_notify_remotes` lists the six secondaries (dns-a1, ns1, ns2, ns3, ns4 at port 8053, derived from the inventory; mini's at its LoadBalancer IP 172.19.32.203, port 53), each with the zones it carries (its `knot_secondary_zones`; `knot_mini_secondary_zones` for mini's); a zone NOTIFYs only the remotes that carry it. Each remote carries the `transfer` key, and each secondary's notify ACL allows only 172.21.99.5 with that key.

Addresses (mini nodes, runner, dns-a1, ns1, ns2, ns3, ns4) are derived from the inventory in the role defaults, so a move to the house follows `address`; override the `knot_*_addresses` vars to change them. `knotc` will warn about missing glue for the apex NS names (ns1, ns2, dns-a1): they have no A records until the `dns` stack writes them, which is expected.

```sh
task ansible:knot-check   # dry run (limit dns_primary)
task ansible:knot-apply
```

Verify: `kdig @172.21.99.5 SOA rtrox.io` answers; an AXFR without a key is refused (`kdig @172.21.99.5 AXFR rtrox.io`); a signed query with `tf-plan` from the runner answers (NOTAUTH if no ACL entry matches its key and address); after the first load the serial is the current unixtime, not 1796000000. If the primary is rebuilt, re-apply the `dns` stack at once (external-dns refills its records within a minute). **Rebuilding the primary:** set `knot_notify_remotes: []` (e.g. `-e '{"knot_notify_remotes": []}'`) until the `dns` stack has re-applied, or the unixtime serial lets the near-empty zone wipe the secondaries (they would also poll at the SOA refresh, 1h, so re-applying the stack promptly matters either way). A TSIG key rotation: re-run this play.

## Knot secondaries (`dns-a1`, `ns1`, `ns2`, `ns3`, `ns4`, and mini)

`dns-a1` (`dns_apartment` play), ns1/ns2 (`dns` play) and ns3/ns4 (`dns_apartment_pis` play) run the `knot` role with `knot_mode: secondary`, after `blocky`. The role never touches Blocky, keepalived or Docker. What it does there:

- **Install**: the same CZ.NIC repo and pinned 3.6.2, with the apt suite taken from the host's codename (`knot_version` ends in `~<codename>`). CZ.NIC builds 3.6.2 for bookworm and trixie on amd64 and arm64 (checked in its Packages files), which covers dns-a1 (trixie, amd64), ns1 (Raspberry Pi 5, Debian 12, arm64), ns2 (Orange Pi 5 Pro, Armbian on bookworm, arm64) and ns3/ns4 (Raspberry Pi 4B, Raspberry Pi OS trixie, arm64); any other codename or architecture stops the role. The package starts Knot on install, but its packaged default config has `listen` commented out and Knot 3.6.2 has no built-in listen address, so that start binds nothing and port 53 stays Blocky's; the role then writes its own config and restarts Knot. The architecture check uses `dpkg --print-architecture` (the userland), not the kernel's.
- **Port**: Knot listens on 127.0.0.1 and the host's own address, **port 8053** (`knot_secondary_port`); Blocky keeps :53. Not 5353: that is mDNS, which avahi-daemon or systemd-resolved may hold on 0.0.0.0. Nothing else may hold port 8053 there: the role checks `ss` and the key before installing anything (also in `--check` on a fresh host) and fails with the offender's name. Blocky forwards `rtrox.io` to 127.0.0.1:8053 plus a second secondary at the same site, queried in parallel (`blocky_conditional_mapping`, set in `inventory/group_vars/dns.yaml`, `dns_apartment.yaml` and `dns_apartment_pis.yaml`): ns1 and ns2 use each other's host address on 8053, as do ns3 and ns4, dns-a1 uses mini's 172.19.32.203. Never a secondary at another site. Knot is authoritative, so there is no fallback to public resolvers. On dns-a1, ns3 and ns4 the mapping covers every zone the local Knot carries (`knot_secondary_zones`: `rtrox.io` and the apartment's reverse zones); ns3/ns4 use the same upstreams for all, dns-a1 too, through `blocky_knot_reverse_upstreams` (set it to loopback only if mini's secondary ever stops carrying them: Blocky would pass on mini's REFUSED); ns1/ns2 map `rtrox.io` only. dns-a2 forwards the same zones to 172.19.32.203 and dns-a1's 172.21.99.1:8053 (`cluster-apps/mini/network/blocky`).
- **Zones**: `knot_secondary_zones` (default `rtrox.io` only). The `dns_apartment` and `dns_apartment_pis` group_vars add the apartment's reverse zones (`20-23.172.in-addr.arpa`); the primary reads the same variable for its per-zone NOTIFY list and transfer ACL, so set it in the inventory, not with `-e` on one play. Mini's secondary lists the same zones in its ExternalSecret; `knot_mini_secondary_zones` on the primary is that copy: change both together.
- **Transfer**: from 172.21.99.5:53 (the inventory's primary) with the `transfer` key, `KNOT_TRANSFER_TSIG` from Doppler `ansible/prd` (`{name, algorithm, secret}`; the play fails if missing, malformed or not named `transfer`; `no_log`). The remote pins `via:` to the host's own address, so the primary's transfer ACL (which lists dns-a1, ns1, ns2, ns3, ns4 by those addresses) matches even with the keepalived VIP on the interface. ns1/ns2 reach the primary over ZeroTier routing: if that NATs their source address, the ACL won't match and AXFR is refused (check live).
- **NOTIFY**: accepted only from 172.21.99.5, signed with `transfer`. No update or transfer ACL; zones are unsigned.
- **Storage** (Pi flash): no zone file is read or written (`zonefile-load: none`, `zonefile-sync: -1`). The journal holds the whole zone (`journal-content: all`, so a restart serves the last copy immediately, even with the primary down; `changes` would leave the zone empty until the next transfer), capped at `journal-max-usage: 8M` (LMDB map 64M, sparse), and each update writes only a small changeset. Logs go to journald, which is in RAM on the Pis.

In mini, `cluster-apps/mini/network/knot-secondary` is the sixth secondary: the same config shape from an ExternalSecret (`KNOT_TRANSFER_TSIG` in `k8s-at-home/min-ci`, rendering fails on a bad key instead of writing an empty one), port 5353 in the pod, an emptyDir (it re-transfers on a restart; no PVC), LoadBalancer 172.19.32.203:53 limited to the primary, mini's nodes and pods, and a ClusterIP for in-cluster clients. Its transfers leave the cluster SNATed to a node IP (in the primary's transfer ACL); the primary's NOTIFY arrives with its own address (Cilium DSR keeps the source), which is what its notify ACL allows.

```sh
task ansible:check HOST=dns-a1.rtrox.io   # then apply, then ns1, ns2, ns3, ns4; one at a time
task ansible:apply HOST=dns-a1.rtrox.io
```

**Order**: (1) apply `knot-primary` first (`task ansible:knot-check`, `task ansible:knot-apply`; it gets the transfer ACL and notify list, and its restart is the only change), then confirm the dns stack's signed reads still pass: the next `terraform-apply` run refreshes the `dns_*` records without NOTAUTH (dispatch one with the owner's approval if none is due; a NOTAUTH means revert the primary's config; details and an optional by-hand check in [docs/INTERNAL_DNS.md](../docs/INTERNAL_DNS.md#after-a-knot-primary-config-change)), (2) dns-a1, then ns1, then ns2, then ns3, then ns4 (each: check, apply), (3) merge the Flux change for mini's secondary. A new secondary (ns3 and ns4 when they were added) can only transfer once the primary's ACL lists it, so run `task ansible:knot-apply` before it; until then its Knot has no zone and Blocky answers SERVFAIL for `rtrox.io` there. Applying the primary first only sends NOTIFYs to hosts that don't listen yet (they log a refused NOTIFY). The same order holds for a new zone (the reverse zones): the primary must serve it before a secondary asks, or that secondary's Knot logs refused transfers and its Blocky answers SERVFAIL for the zone until it retries. **Apply ns3 and ns4 back to back** when either gains a zone (the reverse zones): each one's Blocky asks the other's Knot in parallel and passes on a REFUSED, so between the two applies ns3's Blocky can answer REFUSED for apartment PTRs (PTR lookups only; `rtrox.io` is unaffected).

Verify on each secondary: `kdig @<host address> -p 8053 SOA rtrox.io` has the primary's serial (`kdig @172.21.99.5 SOA rtrox.io`); `kdig @<host> -p 8053 AXFR rtrox.io` without a key, or signed with a wrong key, is refused (a secondary has no transfer ACL); after a test change on the primary the serial moves on all of them within seconds (NOTIFY), not an hour. Blackbox probes the six secondaries' SOAs and `KnotSecondarySerialLag` (warning) fires when one trails the primary for 30 minutes.

## Kea DHCP (ns3, ns4)

The `kea` role (its own play, the last one in `site.yaml`, issue #2556 section D) runs Kea 3.0, ISC's long-term release, as native packages from ISC's Cloudsmith repo (key checked by sha256, fingerprint in `defaults/main.yaml`), pinned to `kea_version` with an apt preference (priority 1001). unattended-upgrades never installs from ISC's origin and `task ansible:upgrade` can't move a 1001 pin, so the two HA peers stay on the same version until both are re-applied; no extra hold list is needed. ISC builds 3.0.x for trixie on arm64 and amd64; any other codename or architecture stops the role.

What runs, both units from the packages (`isc-kea-dhcp4-server`, `isc-kea-dhcp-ddns-server`, with a `RestartSec=5s` override):

- **kea-dhcp4**: `raw` sockets bound as `eth0/<host address>`, so it takes broadcasts from the trusted VLAN (its own segment) and unicast from the router's relay for the other VLANs, and never answers twice through the keepalived VIP on the same NIC. Leases in memfile, `/var/lib/kea/kea-leases4.csv` (the only directory Kea 3.0 allows), compacted by kea-lfc hourly. Logs to stdout, so journald (RAM). Hooks `libdhcp_lease_cmds` and `libdhcp_ha`.
- **HA hot-standby**: ns3 primary, ns4 standby (`kea_ha_primary` in the group_vars), peers by their own addresses, `http://<address>:8000/`. Kea 3.0 deprecates kea-ctrl-agent: each kea-dhcp4 opens its own HTTP control socket on its address with basic auth (`kea-ha` / `KEA_HA_PASSWORD`), and the peers send HA commands there. **Why single-threaded** (the owner's decision, Dec 2026): 3.0's default HA transport is a dedicated multi-threaded listener (`http-dedicated-listener`), but in Kea 3.0.5 that listener never checks basic auth (its auth config is left empty in the source, `src/lib/config/cmd_response_creator.h`), so any host on the trusted VLAN could send it lease updates. The control socket does check it. HA multi-threading needs the dedicated listener, so it is off, and Kea's core multi-threading with it (Kea warns when core MT runs with single-threaded HA). A home network's lease rate is far below what single-threaded Kea handles. Revisit if a later Kea checks auth on the dedicated listener. Plain HTTP on the trusted VLAN: TLS would need a CA and a certificate per peer. That socket accepts every command (`config-set`, `lease4-*`, `shutdown`) from whoever has the password, and the password crosses the network in each heartbeat, so a **host firewall** guards it too: nftables, its own table `inet kea` (input chain, policy accept) dropping tcp/8000 from everything but the partner's address and loopback; nothing else on the host is filtered (DNS, SSH and Docker are untouched). `/etc/kea-firewall.nft`, loaded at boot by `kea-firewall.service` (kea-dhcp4 `Requires` it and starts after it, so it doesn't start if the firewall failed; a rule change `reload`s the unit (`ExecReload` loads the idempotent rules file again), so it doesn't bounce kea-dhcp4. Debian's `nftables.service` isn't enabled by the role, since its default config flushes the whole ruleset, Docker's included; if something does start, reload or stop it, it flushes our table too, so a drop-in (`nftables.service.d/20-kea.conf`: `ExecStartPost`, `ExecReload`, `ExecStopPost`) loads `inet kea` again straight after). Check it with `sudo nft list table inet kea`. A local unix socket (`/run/kea/kea4-ctrl-socket`) serves checks on the host.
- **kea-dhcp-ddns (D2)**: takes kea-dhcp4's name changes on 127.0.0.1:53001 and sends them, signed with `kea-ddns` (`KEA_DDNS_TSIG`), to the Knot primary 172.21.99.5:53. Its domains are the zone apexes (`rtrox.io.`, `20.172.in-addr.arpa.` to `23.172.in-addr.arpa.`). Names go under a per-VLAN suffix, `<vlan>.apt.rtrox.io` (each subnet's `ddns-qualifying-suffix`); see **Naming** below. DDNS is off globally and per subnet and on per pool, so only pool addresses get updates (a reservation outside a pool gets none; its PTR is the `dns` stack's). D2 has no source-address setting: the play checks that the route to the primary leaves from the host's own address (Knot's ACL lists 172.21.99.3/.4, not the VIP).
- **Naming**: every name is `<label>.<vlan>.apt.rtrox.io` (Knot lets `kea-ddns` write anything strictly below `apt.rtrox.io`, `knot_kea_ddns_forward_names`, so per-VLAN names need no Knot change). VLANs in `kea_ddns_keep_hostnames` (group_vars: `[trusted, iot]`) keep the client's own name: `ddns-replace-client-name: when-not-present` plus the `libdhcp_ddns_tuning` hook (open source since Kea 2.7, in ISC's `isc-kea-hooks` package), whose per-subnet `hostname-expr` takes the FQDN option's (81) name, else the Host Name option's (12), and keeps only its **first label**, if it is a valid DNS label (lower-cased); an empty or invalid label gets the generated `dhcp-<address>` (the address from the client's requested address, option 50, on a new lease, or ciaddr on a renewal; Kea's own generated names use the lease address). So a client's FQDN is never used as is: `laptop.example.com.` becomes `laptop.trusted.apt.rtrox.io`. A client that sends no name gets `dhcp-<address>.<vlan>.apt.rtrox.io`. The other VLANs (guest, management) always get the generated name (`always`). `ddns-conflict-resolution-mode: check-with-dhcid` (Kea's default, set explicitly): a name held by one client (its DHCID record) can't be taken over by another, so the first device to register a label keeps it; a second device sending the same label gets no DNS name until the first lease expires. The hook parses its subnet expressions only when kea-dhcp4 starts, not under `kea-dhcp4 -t`, so the role checks each one first: it writes a throwaway config (no secrets) in which each expression is a client class's `template-test` (the same parser), runs `kea-dhcp4 -t` on it and prints its errors. **The hook fails open**: if evaluating an expression fails at run time, it logs an error and leaves Kea's own name, which for a client that sent an FQDN is that FQDN (sanitised); Knot's ACL still confines it to below `apt.rtrox.io`, and a name outside it is refused (that client gets no DNS name).
- **Subnets**: one per VLAN named in `kea_serve_vlans` (`inventory/group_vars/dns_apartment_pis.yaml`), from that VLAN in `inventory/sites.yaml`: `cidr`, the `dhcp` pool, `router`, `dns_servers`, `lease_time`. The subnet id is the VLAN id, so it never changes. **Empty by default: passive**, Kea runs and HA pairs up, but with no subnet it answers nobody and can't race the router's DHCP server.

The play checks everything before it writes (also in `--check`): the two secrets, each served VLAN's fields, the HA peers, the route to the primary, that nothing else holds ports 8000, 53001 or 67/udp (Kea refuses to start without 67: `service-sockets-require-all`), and, once any VLAN is served, that the NIC's active connection is the `static-network` profile and that profile's `ipv4.method` is `manual` (the revert recipe keeps the connection's name, so the name alone proves nothing) and that the kernel holds the host's address as a permanent one, not a lease (`ip -j addr`: not `dynamic`, no finite `valid_life_time`; the profile is loaded without being activated, so it can say manual while the NIC still has a lease; a DHCP server never gets its own address from DHCP). Each config is written only if `kea-dhcp4 -t` / `kea-dhcp-ddns -t` accepts it; they are `0640 _kea:_kea` (the package's statoverride), written `no_log` and with `diff: false`, so a rejected config's `-t` output is hidden too: re-run with `-e kea_debug_keep_candidate=true` to leave it at `/etc/kea/<daemon>.conf.candidate` (root 0600, it holds the secrets), run `sudo kea-dhcp4 -t` (or `kea-dhcp-ddns -t`) on it on the host, then delete it. The live config is never replaced by a rejected one.

After the writes the role flushes the handlers (restarting only what changed) and checks, before the play moves on: `kea-firewall`, kea-dhcp-ddns and kea-dhcp4 are `active`, both daemons answer `status-get` on their unix sockets with `result` 0, and `nft list table inet kea` holds the partner, loopback and drop rules. Kea has its own play, **the last one in `site.yaml`** (`serial: 1`, `max_fail_percentage: 0`, `order: reverse_sorted`), so each host is configured, restarted and checked before the other peer is touched, and a failure on the first host stops the run with the second still serving. It must stay last: with `serial`, a host failure makes ansible-core break the loop over *plays* (`break_play`), so every later play in the file would be skipped (checked on ansible-core 2.22). The `dns_apartment_pis` play above has no `serial`. `reverse_sorted` takes the hosts in reverse name order, so a group target (`HOST=dns_apartment_pis`) does ns4 (standby) before ns3 (primary). (`--list-hosts` prints a set and says nothing about the order.) The order doesn't rest on names alone: on the HA primary, `tasks/preflight.yaml` (before anything is written; not in `--check`) **fails** unless the standby is verified in this run (`kea_verified`, set at the end of `tasks/verify.yaml`) whenever the standby is in the run, so a group run can never restart the primary first, or after a standby that failed or was unreachable. Only when the standby isn't in the run at all (a `--limit` to the primary alone) does the primary proceed, with a warning. A `--limit`/`HOST=` of one Pi works as before.

**Removing the role** means deleting `/etc/systemd/system/nftables.service.d/20-kea.conf` too: its `ExecStartPost` has no `-` prefix, so once `/etc/kea-firewall.nft` is gone `nftables.service` would fail to start.

**Socket-bind retries**: kea-dhcp4 retries a failed bind of its DHCP sockets for 60 x 5 s (`service-sockets-max-retries`), about 5 minutes, and `service-sockets-require-all` makes it give up if one can't be bound. So Kea can pass the play's checks (`verify.yaml` waits only about 15 s) and still fail minutes later if a socket (e.g. the NIC's address not up yet) never binds; systemd then restarts it every 5 s. After an apply that restarts Kea, look at `journalctl -u isc-kea-dhcp4-server` again after five minutes.

**Both peers must be in the inventory**: the HA config names both, so the role fails (before writing anything) unless `dns_apartment_pis` holds exactly two hosts. NetBox's inventory puts only active, `ansible-managed` hosts in role groups, so while one Pi is offline in NetBox Kea can't be re-applied on the other. That fails safe: the running Kea keeps its config. Set the Pi active again (or apply before marking it offline).

**Reservations from NetBox** (`kea_reservations_from_netbox`, off by default): at apply time the controller reads the IP addresses tagged `dhcp-reservation` and their interfaces' primary MACs from `https://netbox.rtrox.io` with the view-only `NETBOX_KEA_TOKEN`. Only `active` IPs are read (`status=active`), and each one's interface's parent device or VM is fetched by id: a parent that isn't `active` (discovery creates `planned` devices) fails the play, as does an IP with no interface, an interface with no primary MAC, or an address or MAC tagged twice. If NetBox can't be read the play fails too, always before writing anything, so Kea keeps its last-applied config (nothing at boot needs NetBox).

**The guard** (`tasks/guard.yaml`): NetBox doesn't enforce the tag, so the play also fails if a tagged address is core infrastructure, printing the address, host and reason, never a MAC. What is guarded doesn't depend on a host's NetBox status (the inventory's role groups hold only active hosts):
- every host tagged `ansible-managed` (whatever its status, so an offline Pi keeps its address), every host whose NetBox role is in `kea_guard_roles`, and the hosts in `kea_guard_hosts` (`nas.rtrox.io`): their `address`, `ansible_host` and `app_address` (the NAS's app address);
- every Proxmox guest (the `vms` group: `is_virtual` in NetBox cluster `pve`), tagged or not: their `address`, `ansible_host` and `app_address`; and a reservation whose parent VM is in cluster `pve` fails the play too;
- every host's keepalived VIPs (group_vars);
- whole infrastructure subnets from sites.yaml, every site (`kea_guard_subnets`): `network-services` (DNS, DHCP and the VIPs), `servers` (NAS, Proxmox, VMs), `mini-nodes`, `network-gear`, `mini-kvms`, `nas-kvms`. The IoT client ranges (`home-automation`, `printers-scanners`, `streaming`, `printers-3d`, `cameras`) are not guarded: those devices are what reservations are for;
- every LoadBalancer pool (live and `moves_to`);
- every VLAN's `router`, and each served VLAN's `dns_servers`.

A source that comes back empty (no guarded host, no Proxmox guest, a `kea_guard_hosts` name the inventory lacks, a guarded host with no address, a `kea_guard_subnets` name no site has, no LoadBalancer pool, a VLAN of the site with no router) fails the play rather than guarding less. The NetBox inventory has no `purpose`, `moves_to` or `extra_addresses` host vars and no VIP hosts, so the guard reads none of them; the infrastructure subnets cover those addresses. Only reservations inside a served VLAN are rendered. MACs exist only in NetBox and on the hosts.

```sh
task ansible:check HOST=ns4.rtrox.io   # then apply; then ns3
task ansible:apply HOST=ns4.rtrox.io
```

**Order**: standby first (ns4), then the primary (ns3), each check then apply, so the primary keeps serving while the standby restarts. Check HA between hosts, on each:

```sh
echo '{ "command": "status-get" }' | sudo socat - UNIX-CONNECT:/run/kea/kea4-ctrl-socket | python3 -m json.tool
```

`arguments.high-availability[0].ha-servers`: `local.state` is `hot-standby` on both once paired (`waiting`/`syncing` right after a restart), and `remote.last-state` names the partner's. A `partner-down` or `communication-recovery` that persists means the peers can't reach each other's port 8000 or the passwords differ (both hosts read the same `KEA_HA_PASSWORD`, so re-apply the one that's behind).

**Switching a VLAN on** (one at a time, guest first, then IoT, management, trusted; issue #2556): add it to `kea_serve_vlans`, apply ns4 then ns3, check HA, then on the router point that VLAN's DHCP relay at 172.21.99.3 and 172.21.99.4 and disable the router's own DHCP server for it (keep it configured as the fallback). Trusted needs no relay: Kea is on that segment. Shorten the router's lease time a day ahead so clients move quickly. A VLAN's `dns_servers` in sites.yaml is what Kea hands out.

## Stork agent (ns3, ns4)

The `stork-agent` role (issue #2556 section E) runs ISC's Stork agent beside Kea, for the Stork server in mini and for Prometheus. It is in the Kea play, right after `kea`, so it follows Kea's order (ns4, then ns3, `serial: 1`) and a failure on ns4 stops the run before ns3. It never changes Kea's config and never restarts Kea. `stork_agent_enabled: false` skips the role (it removes nothing).

- **Package**: `isc-stork-agent` 2.6.1 (the stable series, the same version as the server) from ISC's Cloudsmith Stork repo, key checked by sha256 (fingerprint in `defaults/main.yaml`), held by an apt preference (`isc-stork-*`, version `2.6.1.*`, priority 1001). ISC stamps each architecture's build differently, so the exact version per architecture is in `stork_agent_package_versions` (trixie arm64 and amd64); any other codename or architecture stops the role. Bump it with the server.
- **Kea**: nothing to configure. Stork 2.6 talks to Kea 3.0 daemons directly: it finds kea-dhcp4 and kea-dhcp-ddns in the process list, reads their configs (`/etc/kea`, `0640 _kea:_kea`) and uses their control sockets in config order, the unix socket first (`/run/kea/kea4-ctrl-socket`, `0770 _kea:_kea`; Kea 3.0.5 relaxes its umask for it), the HTTP one (`<address>:8000`, basic auth with the user it reads from Kea's config, `kea-ha`) only if that fails. The agent's user is in `_kea` for that (the package's postinst adds it; the role makes sure). That group also lets it read Kea's configs, the HA password and the DDNS key included, and the lease file: the agent is as trusted as Kea's own tools.
- **Listening** (`/etc/stork/agent.env`, no secrets): gRPC for the server on `<host address>:8080`, never the VIP; the Kea exporter on `<host address>:9547`; the BIND 9 exporter, which always starts with it, on `127.0.0.1:9119`. `STORK_AGENT_SERVER_URL` is left out on purpose: with it the agent registers again at every start and exits if the server refuses, taking the exporter down with it.
- **Registration** (agent token, once per host): when the host has no agent certificate (`/var/lib/stork-agent/certs/cert.pem`), the role runs `stork-agent register --non-interactive` as the `stork-agent` user with `stork_agent_server_url` (`https://stork.rtrox.io`, group_vars) and the host's address and port. The server signs the agent's CSR and lists the machine as unauthorized. The play prints the agent token (`/var/lib/stork-agent/tokens/agent-token.txt`, the certificate's fingerprint, not a secret): in the Stork UI (Services, Machines, Unauthorized) authorize ns3 and ns4 when their tokens match, then turn machine registration off in the server's settings. A failed registration (server not up yet) only warns (`stork_agent_registration_required: true` makes it fail): the agent then runs as an exporter only (`STORK_AGENT_LISTEN_PROMETHEUS_ONLY`, since without a certificate it can't start its gRPC server), and the next apply tries again. To register again (new key, new authorization), delete the certificate on the host first. No Doppler key: nothing shared.
- **Firewall**: its own nftables table `inet stork` (input chain, policy accept), the same pattern as `inet kea`: tcp/8080 and tcp/9547 accepted from loopback and mini's nodes (hosts in NetBox's `mini-nodes` subnet, 172.21.31.1-3 today: the server's and Prometheus's pods are SNATed to them), dropped from everything else; nothing else filtered. `/etc/stork-agent-firewall.nft`, loaded by `stork-agent-firewall.service` (the agent `Requires` it and starts after it; a rule change reloads the unit, so the agent isn't bounced), and `nftables.service.d/30-stork-agent.conf` loads it again whenever `nftables.service` flushes the ruleset. Check it with `sudo nft list table inet stork`. **Removing the role** means deleting that drop-in too (its `ExecStartPost` has no `-`).
- **Checks**: before writing, that mini's node addresses are there, the listeners are the host's own address (not the VIP), Kea is installed and nothing else holds 8080, 9547 or 9119. After the restart: `stork-agent-firewall` and `isc-stork-agent` are `active`, the exporter answers on the host's address with `storkagent_promkeaexporter_monitored_dhcp4_daemons_total` at 1 or more (kea-dhcp4 answered `statistic-get-all`) and a `kea_dhcp4_packets_received_total` series, the listeners are on the host's address only (gRPC once registered), and `inet stork` holds the loopback, mini and drop rules for both ports.
- **Prometheus**: the `stork-agent` ScrapeConfig in `cluster-apps/mini/observability/scrape-configs` scrapes `ns3.rtrox.io:9547` and `ns4.rtrox.io:9547` (`kea_dhcp4_*`, per subnet and pool once a VLAN is served).

```sh
curl -s http://172.21.99.4:9547/metrics | grep -E '^(storkagent_|kea_dhcp4_packets)'   # on the host
```

## Running

From the repo root, via [Task](../.taskfiles/README.md#ansible-tasks):

```sh
task ansible:syntax                     # syntax-check the playbook
task ansible:check HOST=ns2.rtrox.io    # dry run, showing file diffs
task ansible:apply HOST=ns2.rtrox.io    # apply
task ansible:upgrade HOST=ns2.rtrox.io  # OS upgrade + reboot (add -- --check for a dry run)
```

`HOST` can be a single host or a group (`dns`). Tasks always run with `--forks 1`, so a group is applied one host at a time. Extra flags go after `--`, e.g. `task ansible:check HOST=dns -- -v`.

`ansible:upgrade` runs `upgrade.yaml`: one host at a time, and on DNS hosts it first checks that the other name server is answering, then `apt dist-upgrade`, reboots if packages changed or a reboot is pending (`/var/run/reboot-required`), and waits until the host answers DNS again. It stops at the first host that fails, so a bad upgrade on one name server never reaches the other.

Apply one DNS server at a time. Restarting Docker (any `daemon.json` change does it) briefly takes DNS down on that host, and keepalived only covers for it if the other one is healthy.

## Playbook layout (`site.yaml`)

1. **All hosts**: `journald`, `armbian`, `raspberry-pi`, `auto-upgrade`, `secure-ssh`, `geerlingguy.docker`, `raspi-monitor`, `node-exporter`, then hostname, UTC timezone and common packages. `dns_apartment_pis` (ns3, ns4: Raspberry Pi 4B on Raspberry Pi OS trixie for now, ns4 later an Orange Pi 5 Max on Armbian with eMMC; children of `pis`) also gets `low-write`, after `node-exporter`.
2. **`dns`**: `valkey`, `blocky`, `alloy`, `keepalived`, `tailscaled`, `knot` (secondary, last, with `force_handlers`: a Knot failure skips nothing and drops no pending Blocky or keepalived handler).
   dns-a1 (`dns_apartment` play) runs `alloy` too, so its Blocky query log reaches Loki as `{host="dns-a1"}`; its address is in the `loki-lan` Service source ranges.
3. **`dns_apartment_pis`** (ns3, ns4): `valkey`, `blocky`, `alloy`, `keepalived`, `knot` (secondary, with `force_handlers`), then, in a following `serial: 1` play, `kea` and `stork-agent`; like `dns` without `tailscaled`. Settings in `inventory/group_vars/dns_apartment_pis.yaml`: both Blockys use ns3's Valkey, keepalived holds the apartment VIP 172.21.99.10 (IPv4 only), passwords `VALKEY_APARTMENT_PIS_PASSWORD`, `KEEPALIVED_APARTMENT_PASSWORD` and `KEA_HA_PASSWORD`, plus `KEA_DDNS_TSIG`. Apply one at a time (see [Kea DHCP](#kea-dhcp-ns3-ns4) for the order when Kea's config changes).
4. **`dns_apartment`** (dns-a1): `admin-user`, `secure-ssh`, `geerlingguy.docker`, `node-exporter`, `valkey`, `blocky`, `knot` (secondary), then `qemu-guest-agent` and a few packages.
5. **`dns_primary`** (knot-primary): `admin-user`, `secure-ssh`, `geerlingguy.docker`, `node-exporter`, `knot` (primary mode), then `qemu-guest-agent`.
6. **`avahi`**: `vlans`, `avahi`.
7. **`runners`** (runner.rtrox.io): `admin-user`, `secure-ssh`, `geerlingguy.docker`, `github-runner`, plus `qemu-guest-agent`. The role needs `GITHUB_RUNNER_APP`, `CI_DOPPLER_TF_READ` and `CI_DOPPLER_HOSTS_READ` from `hosts-at-home/prd` (the `task ansible:*` wrapper provides them).

## Roles

| Role             | In `site.yaml` | What it does                                                                                       |
| ---------------- | -------------- | -------------------------------------------------------------------------------------------------- |
| `journald`       | yes            | Keeps the systemd journal in RAM (`Storage=volatile`, capped at 128M) to spare SD cards. Docker logs to journald (`site.yaml`), so container output stays in RAM too; read it with `docker logs` or `journalctl CONTAINER_NAME=<name>`. Logs don't survive a reboot |
| `armbian`        | yes            | On Armbian hosts, keeps apt on the stable repo (`apt.armbian.com`) instead of the nightly `beta.armbian.com` |
| `raspberry-pi`   | yes            | On Raspberry Pis, appends `cgroup_enable=memory cgroup_memory=1` to `/boot/firmware/cmdline.txt` (the Pi 5 firmware itself adds `cgroup_disable=memory`, so Docker memory limits weren't enforced). Keeps the original as `cmdline.txt.bak` and marks a reboot as pending; `task ansible:upgrade` then reboots safely |
| `auto-upgrade`   | yes            | Daily `unattended-upgrades` from Debian (main, security, updates) and Docker on every host, plus the Raspberry Pi repo on Pis and the Armbian repo on Armbian hosts (detected per host), rebooting right after an upgrade that requires it. On `dns` and `dns_apartment_pis` hosts, the run is skipped unless the other DNS server of the pair answers (`/usr/local/sbin/dns-peer-check`, an `ExecCondition`; skips are logged in `journalctl -u apt-daily-upgrade`). Each host gets its own 30-minute slot starting 09:00 UTC (by position in the sorted inventory: avahi 09:00, ns1 10:30, ns2 11:00, ns3 11:30, ns4 12:00; ns1 to ns4 move 30 minutes later once the NAS is tagged `ansible-managed`, since `nas` sorts before them), so name servers never upgrade or reboot together. Override with `auto_upgrade_slot` / `auto_upgrade_base_time` |
| `secure-ssh`     | yes            | Syncs `authorized_keys` from `github.com/<user>.keys` and/or `ssh_public_keys`, then disables password auth (refuses to if no keys ended up in the file) |
| `raspi-monitor`  | yes (opt-in)   | Enables I2C (Raspberry Pi or Orange Pi) and runs the OLED status display container. Off unless `raspi_monitor_enabled: true` is set for the host; when off, it stops and disables any existing unit |
| `node-exporter`  | yes            | Prometheus node-exporter container                                                                 |
| `low-write`      | `dns_apartment_pis` only | Keeps eMMC writes low: asserts Armbian's ramlog and zram are enabled, swap is zram only, root is ext4 `noatime,commit=600` (the play fails on drift), enables `tmp.mount` if `/tmp` isn't tmpfs, and installs `mmc-utils` plus a daily timer that writes the eMMC's life-time estimates and pre-EOL flag to node-exporter's textfile directory (`emmc_*` metrics; a no-op without an eMMC; alerts in `observability/scrape-configs`) |
| `valkey`         | yes (`dns`, `dns_apartment`, `dns_apartment_pis`) | Valkey container used as Blocky's shared cache. At the house it runs on both DNS hosts, but both Blockys use ns1's (ns3's in the apartment pair), by its own address (a connection through the VIP can outlive a failover and go dead); ns2's is unused. No persistence, password required |
| `blocky`         | yes            | Blocky DNS container (config: the shared `cluster-apps/components/blocky/00-shared.yaml` plus a per-host file), frees port 53 from systemd-resolved, pins `/etc/resolv.conf`. Syncs its cache and blocking state with the other DNS host through Valkey (optional: DNS keeps working without it) |
| `alloy`          | yes (`dns`, `dns_apartment`, `dns_apartment_pis`) | Grafana Alloy container that ships the host's journal (in RAM on the Pis, on disk on dns-a1) to Loki on Mini (`loki-lan`, 172.19.32.200), including Blocky's per-query JSON lines as `stream="dns-query"`. Reads the journal from `alloy_journal_dirs` (`/run/log/journal`; dns-a1 also `/var/log/journal`, since it has no `journald` role). Writes nothing to disk: positions on a tmpfs, unsent logs in memory only. In Grafana: `{host="ns1"}` for host logs, `{stream="dns-query"} \| json` for queries |
| `keepalived`     | yes            | VRRP virtual IP shared between ns1/ns2 (v4 and v6, kept in sync) and between ns3/ns4 (172.21.99.10, v4 only). A host gives up the VIP when its local DNS server stops accepting connections on port 53 (`chk_dns`, ~6s to detect), so the peer takes over; tested at ~5s of VIP downtime when Blocky stops on the holder |
| `kea`            | `dns_apartment_pis` only | Kea 3.0 DHCPv4 + DHCP-DDNS (native ISC package, pinned), HA hot-standby (ns3 primary, ns4 standby), memfile leases, DDNS into Knot with `kea-ddns`. Passive until a VLAN is in `kea_serve_vlans`. See "Kea DHCP" |
| `stork-agent`    | `dns_apartment_pis` only (Kea play) | ISC Stork agent 2.6 (native ISC package, pinned) beside Kea: serves the Stork server in mini over gRPC on `<address>:8080` and exports Kea's statistics on `<address>:9547`, both firewalled to mini's nodes and loopback (`inet stork`). Registers once with an agent token. Never touches Kea. See "Stork agent" |
| `knot`           | yes (`dns_primary`, `dns`, `dns_apartment`, `dns_apartment_pis`) | Knot DNS (native CZ.NIC package, pinned) for the internal zone. `knot_mode: primary` is the hidden primary (TSIG keys from `KNOT_TSIG`, ACLs, journal-backed zone); `secondary` (dns-a1, ns1, ns2, ns3, ns4) transfers it with `KNOT_TRANSFER_TSIG`, on port 8053. See "Knot primary" and "Knot secondaries" |
| `static-network` | `dns_apartment_pis` only | Writes a NetworkManager keyfile `static-<interface>` (interface: the default-route one; `/etc/NetworkManager/system-connections/`, root 0600, stable UUID, autoconnect priority 100, no interface name, bound to the NIC by `ethernet.mac-address` read from facts at run time and never in the repo or the output, so a rename like eth0 to end0 can't fall back to DHCP) and registers it with `nmcli connection load` (not `community.general.nmcli`, which stores `ifname: '*'` literally and sets no MAC on ethernet) with the host's `address` and its VLAN's `cidr` prefix and `router` from `inventory/sites.yaml`, DHCP's DNS ignored (host resolvers stay the `blocky` role's `resolv.conf`; IPv6 method unchanged, though its stable-privacy addresses change once when the new profile first activates, since they derive from the profile's UUID; nothing pins a v6 address on these hosts). It leaves NetworkManager's in-memory auto-default "Wired connection 1" (a file in `/run`, priority -999, DHCP) alone, and **never activates anything**, so applying over SSH can't drop the link; the static profile wins at the next reboot or `nmcli connection up static-<interface>` (NetworkManager keeps the active connection across a service restart). It refuses to write unless the running address, prefix and default route already equal the inventory's. It first requires the device to be managed and connected, and afterwards checks (read-only) that NetworkManager loaded the profile from `/etc`, with a MAC and no interface name, that NetworkManager lists it as available on the NIC (its MAC matches), and that no other persistent ethernet profile for the interface has priority at or above ours. Revert over SSH: `nmcli connection modify static-<interface> ipv4.method auto ipv4.addresses '' ipv4.gateway ''`, then reboot. Deleting the profile is console-only: after the reboot it is the active connection and the auto-default is gone. Never re-activate the connection on a live keepalived host without restarting keepalived afterwards (NetworkManager can drop the VIP on activation). Reusable: put it in another play's `roles` (the host needs `site`, `vlan` and `address`); `static_network_interface` picks another NIC |
| `tailscaled`     | yes            | Tailscale daemon container (pinned by digest; Renovate updates it)                                 |
| `vlans`          | yes            | 802.1q VLAN interfaces via NetworkManager                                                          |
| `avahi`          | yes            | Avahi mDNS reflector container (masks the host's own avahi-daemon)                                 |
| `github-runner`  | yes (`runners`) | Ephemeral just-in-time GitHub Actions runner for home-ops. A systemd service loops: mint a JIT config through the `rtrox-home-ops-runner` GitHub App, `docker run --rm` the pinned official runner image for exactly one job, repeat. The App key (`/etc/github-runner/app.json`) stays on the host; only the read-only Doppler CI tokens (`job.env`) enter job containers. Both files are root-only 0600. Jobs run on their own Docker network (`github-runner-jobs`), firewalled in `DOCKER-USER`: DNS (the runner's resolvers, dns-a1 and dns-a2 from the inventory, plus whatever `resolv.conf` lists; Blocky's default `ads` blocking and 30m negative cache now apply to the runner, so a CI connection to 0.0.0.0 means the host is on a blocklist), pve.rtrox.io:8006, mini's envoy-internal:443 (pocket-id; every app on that gateway), nas.rtrox.io:443 (the TrueNAS API), the NAS ingress on its app address:443 (Garage's admin API for the garage provider; also s3.nas and kopia.nas), the Knot primary on port 53 (udp and tcp; the dns stack's RFC 2136 writes and signed reads) and HTTPS to the internet only, the rest of the private ranges rejected. Each job container is capped at 3h, and the loop backs off (up to 10 min) on GitHub failures |

Role variables and their defaults live in each role's `defaults/main.yaml`.

## Secrets

Secrets are in Doppler `hosts-at-home/prd` (set by hand) and `ansible/prd` (generated by the `dns` Terraform stack; rotate one from the laptop by planning with `-replace=random_password.<name>`, `-out=<absolute scratchpad path>` and the five `-exclude=` flags of the dns stack README's laptop recipe (Knot refuses the laptop's signed reads), applying that plan file with `task tf:apply STACK=dns -- <path>`, deleting it, and re-running Ansible, one host at a time; dns-a2 in mini switches by itself within an hour). The `task ansible:*` tasks run under `doppler run`, and the inventory or a role reads them with `lookup('env', ...)`. A play run without it fails on the empty value.

| Doppler key | Used by |
| --- | --- |
| `VALKEY_HOUSE_PASSWORD` (`ansible/prd`) | `valkey`, `blocky` on ns1 and ns2 |
| `VALKEY_APARTMENT_PASSWORD` (`ansible/prd`) | `valkey`, `blocky` on dns-a1; dns-a2 reads the same value as `BLOCKY_APARTMENT` in `k8s-at-home/min-ci` |
| `KEEPALIVED_HOUSE_PASSWORD` (`ansible/prd`) | `keepalived` (8 characters: all VRRP uses) |
| `KNOT_TSIG` (`ansible/prd`) | `knot` (primary); `KNOT_TRANSFER_TSIG` is for the secondary mode, later |
| `KEA_DDNS_TSIG` (`ansible/prd`, from `foundation`) | `kea` (kea-dhcp-ddns on ns3/ns4): the `kea-ddns` key alone, `{name, algorithm, secret}` |
| `KEA_HA_PASSWORD` (`ansible/prd`) | `kea`: basic auth (user `kea-ha`) on kea-dhcp4's HTTP control socket, which the HA peers use |
| `NETBOX_KEA_TOKEN` (`ansible/prd`, from the `netbox` stack) | `kea`, only with `kea_reservations_from_netbox: true`: view-only, sent as `Authorization: Bearer` |
| `GITHUB_RUNNER_APP`, `CI_DOPPLER_TF_READ`, `CI_DOPPLER_HOSTS_READ` | `github-runner` |

## Linting

`ansible/` is covered by the repo's yamllint config (`.github/lint/.yamllint.yaml`). It runs in pre-commit and CI.
