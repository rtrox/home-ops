# Internal DNS: address copies and cold start

The internal `rtrox.io` zone has a hidden Knot primary (`knot-primary`) and four
Knot secondaries (dns-a1, ns1, ns2, and `knot-secondary` in mini). This page
lists every hard-coded copy of the DNS addresses, for the phase 8 move back to
the house, and the power-up order after a full power loss.

Open: a fallback is not decided (#2520).

## Addresses

| Name | Address | Where it is defined |
| --- | --- | --- |
| dns-a1 (Proxmox VM) | 172.21.99.1; its Knot on :8053 | `inventory/hosts.yaml` (`dns_apartment`) |
| knot-primary (Proxmox VM) | 172.21.99.5 (:53) | `inventory/hosts.yaml` (`dns_primary`) |
| knot-secondary (mini LoadBalancer) | 172.19.32.203 (:53) | `cluster-apps/mini/network/knot-secondary/app/helmrelease.yaml`, recorded in `inventory/sites.yaml` |
| dns-a2 (Blocky in mini, LoadBalancer) | 172.19.32.53 | `cluster-apps/mini/network/blocky/app/helmrelease.yaml`, recorded in `inventory/sites.yaml` |
| ns1, ns2 (house Pis) | 172.30.99.1, 172.30.99.2 (Knot on :8053) | `inventory/hosts.yaml` (`dns`) |
| keepalived VIP | 172.30.99.10 | `inventory/hosts.yaml` (`dns-vip`), `inventory/group_vars/dns.yaml` |

## Hard-coded copies

"Derived" means the value is read from the inventory when the file is rendered
or generated. "Hand" means someone must edit it. Line numbers are from
2026-12-05; grep the address to find them again. Prose in READMEs and comments
that only explain a value is not listed, except where noted.

### dns-a1 (172.21.99.1, :8053)

| File | Use | Source |
| --- | --- | --- |
| `clusters/mini/talos/control-plane/03-dns.yaml:8` | The nodes' first resolver (then 1.1.1.1) | Hand |
| `cluster-apps/mini/kube-system/coredns/app/values.yaml:67` (`:8053`) | CoreDNS `rtrox.io` forward, second upstream | Hand |
| `cluster-apps/mini/network/blocky/app/externalsecret.yaml:44` (`:8053`) | dns-a2's Blocky `rtrox.io` upstream | Hand |
| `cluster-apps/mini/network/blocky/app/externalsecret.yaml:48` (`:6379`) | dns-a2's Valkey (shared blocking state) | Hand |
| `cluster-apps/mini/network/knot-secondary/app/helmrelease.yaml:141` | LoadBalancer source range for dns-a1 | Hand |
| `cluster-apps/mini/observability/blackbox-exporter/app/probes.yaml:44` (:53), `:115` (:8053) | Probes of Blocky and of dns-a1's Knot | Hand |
| `.taskfiles/dns/check-internal-zone.py:59` | Default server list of `task dns:check-internal-zone` | Hand |
| `ansible/roles/knot/defaults/main.yaml` (`knot_transfer_addresses`, `knot_notify_remotes`) | Transfer ACL and NOTIFY targets of the primary | Derived (`hostvars['dns-a1.rtrox.io'].address`, `groups['dns_apartment']`) |

dns-a1's own Blocky forwards to `127.0.0.1:8053`
(`inventory/group_vars/dns_apartment.yaml`), so that file holds no copy of its
address.

### knot-primary (172.21.99.5)

| File | Use | Source |
| --- | --- | --- |
| `cluster-apps/mini/network/external-dns-internal/app/helmrelease.yaml:66` | `--rfc2136-host`, updates and AXFR listing | Hand |
| `cluster-apps/mini/network/knot-secondary/app/externalsecret.yaml:61` (`172.21.99.5@53`), `:69` | The secondary's transfer source and NOTIFY ACL | Hand |
| `cluster-apps/mini/network/knot-secondary/app/helmrelease.yaml:136` | LoadBalancer source range for the primary | Hand |
| `cluster-apps/mini/observability/blackbox-exporter/app/probes.yaml:23`, `:96` | Probes of the primary (by IP) | Hand |
| `.taskfiles/dns/check-internal-zone.py:60` | The primary it compares serials with | Hand |
| `terraform/stacks/{dns,truenas,clusters/mini}/_providers.tf` | `dns` provider `server` | Derived (Terramate generates it from `inventory/hosts.yaml`, `dns_primary_address`) |

### knot-secondary in mini (172.19.32.203)

| File | Use | Source |
| --- | --- | --- |
| `cluster-apps/mini/network/knot-secondary/app/helmrelease.yaml:130` | The pinned LoadBalancer IP | Hand |
| `cluster-apps/mini/kube-system/coredns/app/values.yaml:67` | CoreDNS `rtrox.io` forward, first upstream | Hand |
| `cluster-apps/mini/network/blocky/app/externalsecret.yaml:44` | dns-a2's Blocky `rtrox.io` upstream | Hand |
| `inventory/group_vars/dns_apartment.yaml:28` | dns-a1's Blocky second upstream | Hand |
| `ansible/roles/knot/defaults/main.yaml:124` (`knot_mini_secondary_address`) | The primary's NOTIFY target | Hand |
| `cluster-apps/mini/observability/blackbox-exporter/app/probes.yaml:118` | SOA probe | Hand |
| `.taskfiles/dns/check-internal-zone.py:56`, `:342-346` | Comment and hint text only | Hand |
| `inventory/sites.yaml:184` | The record of the address, with `moves_to` | Hand |

### dns-a2 (172.19.32.53)

| File | Use | Source |
| --- | --- | --- |
| `cluster-apps/mini/network/blocky/app/helmrelease.yaml:118` | The pinned LoadBalancer IP | Hand |
| `inventory/sites.yaml:182` | The record of the address, with `moves_to` | Hand |

Nothing else in the repo hard-codes it. Clients get it from DHCP or router
settings outside this repo.

### ns1, ns2 (172.30.99.1, 172.30.99.2) and the VIP (172.30.99.10)

| File | Use | Source |
| --- | --- | --- |
| `inventory/hosts.yaml:20-33`, `:261` | The definitions | The source |
| `inventory/group_vars/dns.yaml:20` | `keepalived_vip_address` | Hand (copy of `dns-vip`) |
| `cluster-apps/base/loki/app/service-lan.yaml:18-19` | LoadBalancer source ranges for Alloy on ns1 and ns2 | Hand |
| `cluster-apps/mini/observability/blackbox-exporter/app/probes.yaml:41-43` (:53), `:116-117` (:8053) | Probes of Blocky and of the Knot secondaries; the VIP is probed on :53 only | Hand |
| `.taskfiles/dns/check-internal-zone.py:59` | Default server list | Hand |
| `ansible/roles/knot/defaults/main.yaml` (`knot_transfer_addresses`, `knot_notify_remotes`) | Transfer ACL and NOTIFY targets | Derived (`groups['dns']`) |
| `inventory/group_vars/dns.yaml:35-43` | Each Pi's second Blocky upstream is its peer | Derived (same-site `dns` member) |
| `ansible/README.md`, `docs/HARDWARE.md` | Prose tables | Hand (docs) |

Not a DNS server, but on the same checklist: the `knot_mini_nodes` addresses in
the Knot ACLs (`ansible/roles/knot/defaults/main.yaml`).

## Cold start after a full power loss

There is no public fallback for `rtrox.io`. Internal names resolve only through
the Knot zone. Until a Knot server holds the zone, internal `rtrox.io` names
fail (NXDOMAIN or SERVFAIL).

### What depends on what

- knot-primary and dns-a1 are Proxmox VMs. Both come back with the Proxmox host.
- The primary keeps the zone in its journal, so it serves the zone as soon as
  Knot starts. It needs no other host.
- dns-a1, ns1 and ns2 keep their own copy of the zone in Knot's journal
  (`journal-content: all`, `zonefile-load: none`, no zone file; see
  `ansible/roles/knot/templates/knot-secondary.conf.j2`). After a restart they
  load it from the journal and serve it, even with the primary down. They
  refresh from the primary when it is back (SOA refresh 1h, or at once on
  NOTIFY).
- The SOA expire is 2419200 s (4 weeks, `knot_zone_expire`). If a secondary
  can't reach the primary for that long, the zone expires there and it answers
  SERVFAIL for `rtrox.io` until a transfer succeeds. ns1 and ns2 are at a remote
  site, so a power loss at the apartment doesn't touch them, and they ride out a
  primary outage of up to 4 weeks.
- `knot-secondary` in mini uses an emptyDir. After a pod restart it has no zone
  until its first AXFR from knot-primary succeeds.
- mini's CoreDNS forwards `rtrox.io` to knot-secondary (172.19.32.203), then
  dns-a1 (172.21.99.1:8053), in that order. It fails over on SERVFAIL or
  REFUSED. So pods get internal names once either one has the zone.
- dns-a2 (Blocky in mini) forwards `rtrox.io` to knot-secondary and dns-a1's
  Knot, and keeps its blocking state in dns-a1's Valkey.
- The Talos nodes use dns-a1, then 1.1.1.1.
- `external-dns-internal` and CI plans and applies of `dns`, `truenas` and
  `clusters/mini` (the `dns` provider) need the primary. They block while it is
  down.

### Power-up order

1. Network gear and the router.
2. The Proxmox host. Wait for the `knot-primary` and `dns-a1` VMs to boot.
3. knot-primary serves the zone from its journal. dns-a1's Knot serves its own
   journal copy, then transfers any newer serial.
4. The NAS, then mini's nodes. Talos resolves through dns-a1, so start mini once
   dns-a1 answers.
5. In mini, knot-secondary starts and transfers the zone from the primary. Until
   it does, CoreDNS and dns-a2 fall back to dns-a1.
6. `external-dns-internal` and the apps that need internal names catch up on
   their own. Restart a pod only if it cached a failed lookup.

ns1 and ns2 don't depend on this order.

### What still works meanwhile

- Public names, through Blocky's DoH upstreams (and 1.1.1.1 for the nodes).
- `cluster.local` names, served by CoreDNS.
- Access by IP.

### Check that the zone is loaded

```bash
kdig @172.21.99.5 rtrox.io SOA            # the primary
kdig @172.21.99.1 -p 8053 rtrox.io SOA    # dns-a1
kdig @172.30.99.1 -p 8053 rtrox.io SOA    # ns1 (and .2 for ns2)
kdig @172.19.32.203 rtrox.io SOA          # knot-secondary (from an allowed host)
task dns:check-internal-zone              # every name and type of the public zone is present
```

The serials should match the primary's. The `KnotSecondarySerialLag` alert fires
when one trails by 30 minutes.

Open: a fallback is not decided (#2520).
