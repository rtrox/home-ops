# Internal DNS: cold start

The internal `rtrox.io` zone has a hidden Knot primary (`knot-primary`,
172.21.99.5) and five Knot secondaries: ns1 and ns2 (172.30.99.1/.2:8053), ns3
and ns4 (172.21.99.3/.4:8053), and `knot-secondary` in mini (LoadBalancer
172.19.32.203). dns-a1 (a Proxmox VM) was a sixth until it was retired
2026-12-17 (#2847). This page lists the
zones and who writes them, then the power-up order after a full power loss.

## Zones and who serves them

| Zone | Primary | Secondaries | Blocky forwards it on |
| --- | --- | --- | --- |
| `rtrox.io` | knot-primary | ns1, ns2, ns3, ns4, mini's `knot-secondary` | ns1, ns2, ns3, ns4 (each to the secondaries at its own site) |
| `20.172.in-addr.arpa` to `23.172.in-addr.arpa` (the apartment's VLANs: management, trusted, iot, guest) | knot-primary | ns3, ns4, mini's `knot-secondary` (the apartment's only) | ns3, ns4 (each to the secondaries at its own site; never ns1/ns2) |

The reverse zones are one per apartment VLAN /16 in NetBox (the VLAN's own IPv4
prefix, read by the `netbox_ipam` lookup into `dns_apartment_reverse_zones` in
`inventory/group_vars/all.yaml`; phase C2 of #2920, before which it was
`inventory/sites.yaml`). They're set
up like `rtrox.io` on the primary (journal-backed, SOA and NS in the zone file,
unixtime serial, the same `zonefile-skip`). A secondary carries the zones in its
`knot_secondary_zones` (group_vars of `dns_apartment_pis`);
mini's lists them in its ExternalSecret (and the primary's copy of that list
is `knot_mini_secondary_zones`). The primary NOTIFYs and allows transfers per
zone, only to the secondaries that carry it. Blackbox probes
`21.172.in-addr.arpa`'s SOA on the primary and the four secondaries (standing
in for all four zones), and `KnotSecondaryReverseSerialLag` fires when one
trails the primary for 30m. Blocky's mapping of
a zone overrides its built-in NXDOMAIN for private reverse zones; until a
secondary has a reverse zone, PTR lookups in that range answer SERVFAIL there.
Apply ns3 and ns4 back to back when they gain a zone: each one's Blocky also
asks the other's Knot and passes on its REFUSED, so in between ns3 can answer
REFUSED for apartment PTRs (PTR only; `rtrox.io` is unaffected).
The house's reverse zones come with the move.

## Who writes what

Each name has one writer. How far that is enforced differs per writer (Knot's
ACLs are in `ansible/roles/knot`):

- **Kea is confined by Knot:** the `kea-ddns` key can update only the names
  below, and Knot refuses any update with a record outside them.
- **Terraform and external-dns are kept out of `apt.rtrox.io`** by two things
  together: the deny ACL `apt-not-static` (keys `external-dns` and `tf-apply`,
  ahead of their allows on `rtrox.io`) refuses an update whose records are all
  at or below `apt.rtrox.io`, and `external-dns-internal` runs with
  `--exclude-domains=apt.rtrox.io`. The gap: Knot matches an update rule only
  when every record in the update matches it, so an update that mixes
  `apt.rtrox.io` names with others skips the deny and is allowed. external-dns
  never sends one (the exclusion), and the dns stack has no names there; Knot
  alone would not stop either.
- **Signed reads come before the deny:** `tf-apply-read` and
  `external-dns-read` (`action: query`, each key from its own addresses) are
  the first entries on `rtrox.io`. Knot checks a signed normal query as action
  "query", skips the action filter for queries and checks `update-owner` only
  for updates, so a signed query would otherwise match the deny (key matches,
  no address) and get NOTAUTH. The hashicorp/dns provider signs its reads, so
  every refresh of `dns`, `truenas` and `clusters/mini` would fail. Updates and
  transfers (action `transfer`, external-dns's AXFR listing) don't match
  `action: query`, so they still meet the deny and then the keys' own allows.
- **Terraform and external-dns are not separated from each other by Knot:**
  their names are disjoint by convention (README of the `dns` stack).

- **Forward names in `rtrox.io`:**
  - static names (inventory hosts and their BMCs, `<host>-bmc` from `bmc_address`, the apex, mail and verification records;
    later NetBox): the `dns` Terraform stack (key `tf-apply`), plus `truenas`
    (`*.nas`), `clusters/mini` (`mini.rtrox.io`) and `proxmox` (the VMs:
    runner, knot-primary, devvm, every host of the inventory's `vms` groups;
    #2919);
  - route hostnames, `min-int`/`min-ext` and the `k8s.*` registry TXTs:
    `external-dns-internal` (key `external-dns`);
  - dynamic DHCP clients: Kea DHCP-DDNS on ns3/ns4 (key `kea-ddns`, the
    `kea` Ansible role; it writes for the VLANs in `kea_serve_vlans`: guest,
    iot and management since December 2026), only names strictly below `apt.rtrox.io`, types A,
    AAAA, DHCID, TXT (and its delete-all of a name). Names are per VLAN,
    `<label>.<vlan>.apt.rtrox.io`: every VLAN keeps the first label of the
    client's own name (a client's FQDN is never used as is); a client that
    sends none gets `dhcp-<address>`. A device with a Kea reservation in a
    `kea_reservations` subnet (a NetBox prefix with the flag set: the iot
    device-class subnets)
    gets its NetBox name's first label instead, so devices that send the same
    name (the Sonos) stay distinct. Kea's `check-with-dhcid`
    conflict resolution keeps one client from taking a name another holds.
    The ddns-tuning hook that trims the name fails open (an evaluation error
    leaves the client's sanitised FQDN); Knot's ACL is the backstop that keeps
    even that below `apt.rtrox.io`.
- **Reverse names (`20-23.172.in-addr.arpa`):**
  - the /24s of the DHCP pools (each apartment VLAN's `dhcp`-tagged IP range
    in NetBox, `172.2x.250-252.*` today) and of the subnets flagged
    `kea_reservations` (NetBox prefixes; the iot device-class subnets,
    `172.22.10-15.*`), both read by the knot role through the `netbox_ipam`
    lookup's `site_vlans` (phase C3 of #2920, before which it was
    `inventory/sites.yaml`): Kea (key
    `kea-ddns`), only names below those /24s, types PTR, DHCID, TXT (and its delete-all of a name);
  - the static hosts' PTRs (ns3, ns4, mini's nodes, pve, the NAS): the `dns`
    stack (`internal_reverse.tf`); the VMs' (runner, knot-primary, devvm): the
    `proxmox` stack (`dns.tf`, #2919). Both use key `tf-apply`, which
    may update only PTR records at exactly those names (ACL
    `tf-apply-reverse`, `update-owner-match: equal`). The Knot role derives
    the list from the NetBox inventory (each host's primary IP and its
    `dns_name`; phase C3 of #2920) by the stack's rule
    (`filter_plugins/knot.py`); the stack itself still reads the frozen
    `inventory/hosts.yaml` until phase C4, which parity keeps equal to NetBox.
    The role fails if a name falls in a pool's
    or a reservation subnet's /24; a name the stack has and the ACL lacks gets NOTAUTH on apply, so
    apply the Knot role first when a static host is added. Until phase C4
    (the list from NetBox, the stack from the frozen `hosts.yaml`), when a
    host is removed or moved, apply the dns stack first and only then the
    Knot role: the role would drop the name from `tf-apply-reverse` and the
    stack's PTR update or destroy would get NOTAUTH;
  - nothing else: a static address with no `rtrox.io` `dns_name` (the
    NAS's apps address, the VIPs) gets no PTR.

So Kea must never send a reverse update for an address outside those /24s (a
static host, a reservation elsewhere): Knot would refuse it, and Kea would log
a failed update. The `kea` role turns DDNS off globally and per subnet and on
per pool, and per subnet only when it holds a reservation outside the pool; its
guard fails a reservation that is in neither the pool nor a `kea_reservations`
subnet. The other way round, `task inventory:check` fails if any inventory or
reserved address sits in a /24 that a DHCP pool touches or a `kea_reservations`
subnet covers, since Kea could write that address's PTR. The `dns` stack's
static PTRs skip the same /24s.

The resolver addresses are hard-coded in several places (Talos, CoreDNS,
Blocky, the Knot ACLs, the probes, LoadBalancer source ranges). Before moving
any of these hosts (phase 8), find every copy with:

```bash
git grep -nE '172\.(21\.99\.(3|4|5|10)|19\.32\.(53|203)|30\.99\.(1|2|10))\b' -- . ':!.archive'
```

The runner's resolvers are derived, not literal: `vm_dns_internal` in
`terraform/stacks/proxmox/vms.tf` and `github_runner_dns_servers` in
`ansible/roles/github-runner/defaults/main.yaml` name dns-vip-apartment, ns3
and ns4 from the inventory. At the move, re-point them in both files.

The Talos static host entries
(`clusters/mini/talos/control-plane/16-static-hosts.yaml`) hard-code the NAS's
and the nodes' addresses, which the grep above doesn't match: update them when
either moves.
The Proxmox host pins `nas.rtrox.io` the same way, but from the inventory
(`proxmox_static_hosts` in the Ansible `proxmox` role), so a re-run picks up a
new address.

Router and DHCP settings that hand these addresses to clients are outside the
repo.

## Cold start after a full power loss

Blocky and CoreDNS have no public fallback for `rtrox.io`: until a Knot server
holds the zone, internal names fail there (NXDOMAIN or SERVFAIL). One
exception resolves publicly: the Talos nodes use the apartment VIP
(172.21.99.10), then 1.1.1.1, so they fall back to 1.1.1.1 while the VIP is
down (the Pis are standalone hardware, so no circularity). That gives the public record, or
NXDOMAIN for a name that is internal only (after the public cleanup, most of
them). The names the nodes themselves need don't depend on either: static host
entries (`clusters/mini/talos/control-plane/16-static-hosts.yaml`) answer
`nas.rtrox.io` (the NFS mounts) and the cluster endpoint `mini.rtrox.io`, and
hostDNS's `resolveMemberNames` answers the node names (once discovery, via
discovery.talos.dev, has members; nothing on the nodes needs them by name). The laptop's kubeconfig
also uses `mini.rtrox.io`: with mini and the Proxmox host both down, use a
node address (talosctl already does).

The CI runner VM uses the apartment DNS VIP, ns3 and ns4 only
(`vm_dns_internal` in the proxmox stack, `github_runner_dns_servers` in the
`github-runner` role), with no public fallback, since a public answer for an
internal name is NXDOMAIN. CI plans of `clusters/mini-services`, `truenas`,
`clusters/mini` and `proxmox` need one of them to resolve `auth`, `nas`, `pve`
and `garage-admin.nas`; the Pis don't depend on mini or pve.

### What depends on what

- The Proxmox host resolves through the apartment Pis (172.21.99.10, .3 and .4)
  and finds the NAS (its `truenas-nfs` backup storage) through a static
  `/etc/hosts` entry, so the NAS needs no DNS.
- knot-primary is a Proxmox VM (`on_boot`), so it comes back with
  the Proxmox host. The host has no UPS and doesn't power on by itself after a
  power cut: press its power button.
- The primary keeps the zone in its journal, so it serves the zone as soon as
  Knot starts. It needs no other host.
- ns1, ns2, ns3 and ns4 keep their own copy of the zone in Knot's journal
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
- ns3 and ns4 (apartment Pis) depend on neither Proxmox nor mini: they serve
  their journal copy as soon as Knot starts, and Blocky on each forwards
  `rtrox.io` to its own Knot and the other's. They share ns3's Valkey, and
  keepalived moves the apartment VIP 172.21.99.10 between them.
- `knot-secondary` in mini uses an emptyDir. After a pod restart it has no zone
  until its first AXFR from knot-primary succeeds, and its readiness probe keeps
  it out of the LoadBalancer until then. The transfer itself takes well under a
  second, so the pod is normally Ready within seconds of Knot starting. If the
  primary isn't answering yet (a full power loss), the pod has no SOA to take a
  retry timer from, so Knot retries the bootstrap with a growing backoff. Once
  the primary is back it can take a while to catch up; restarting the pod
  retries at once.
- mini's CoreDNS forwards `rtrox.io` to knot-secondary (172.19.32.203), then
  ns3 and ns4 (172.21.99.3/.4:8053), in that order. It fails over on SERVFAIL or
  REFUSED. So pods get internal names once either one has the zone.
- dns-a2 (Blocky in mini) was retired 2026-12-16 and dns-a1 2026-12-17 (#2847).
- The Talos nodes use the apartment VIP, then 1.1.1.1, with static entries for
  `nas.rtrox.io` and `mini.rtrox.io`.
- `external-dns-internal` and CI plans and applies of `dns`, `truenas` and
  `clusters/mini` (the `dns` provider) need the primary. They block while it is
  down.

### Power-up order

1. The resolver Pis, ns3 and ns4 (and ns1 and ns2 at their own site). They need
   nothing but the network (the switches, keepalived's VRRP over L2, the router
   for Blocky's public upstreams): no VM, no NAS, no cluster. They serve their journal copy of the zone as soon as Knot
   starts, and keepalived brings up the apartment VIP.
2. Network gear and the router (the switches). Anything that needs DHCP waits
   for Kea on ns3/ns4, which doesn't need the router's own server.
3. Everything else, in any order. In particular:
   - The Proxmox host, by hand (see above). knot-primary boots with it and serves
     the zone from its journal; the secondaries refresh from it when it is back.
   - The NAS, then mini's nodes. The NAS goes first for the NFS mounts, not for
     DNS: the nodes find it and the cluster endpoint through static host
     entries.
   - In mini, knot-secondary starts and transfers the zone from the primary
     (seconds if the primary is up; longer if it isn't yet, see above). Until it
     does, CoreDNS falls back to ns3/ns4's Knot secondaries (`:8053`).
   - `external-dns-internal` and the apps that need internal names catch up on
     their own. Restart a pod only if it cached a failed lookup.

ns1, ns2, ns3 and ns4 don't depend on this order beyond step 1.

### What still works meanwhile

- Names outside `rtrox.io`, through Blocky's DoH upstreams (and 1.1.1.1 for
  the nodes).
- `cluster.local` names, served by CoreDNS.
- Access by IP.

### After a Knot primary config change

Check that the dns stack's signed reads still pass. After `knot-apply`, watch
the next `terraform-apply` run that plans the `dns` stack and confirm that the
refresh of its `dns_*` records succeeds (that run reads with `tf-apply` from the
runner). If none is due, run `gh workflow run terraform-apply.yaml` with the
owner's approval: it plans every `ci-apply` stack, and a dispatch gates every
stack, so nothing applies without approval. A NOTAUTH on refresh means the read
ACLs (`tf-apply-read`) are wrong: revert the primary's config and re-run
`knot-apply`.

Optional, by hand on the runner (the `tf-apply` key is allowed only from
there) and with the owner's own Doppler login: the runner's tokens read only
the `ci` configs, so the `ci-apply` copy of the key is out of their reach (the
`prd` copy is the same key). Keep the secret off the screen and off argv: write
the key to a 0600 file in the format kdig's `-k` takes
(`algorithm:name:secret`, the same as `-y`), query, then destroy the file.

```bash
umask 077
{ printf 'hmac-sha256:tf-apply:'; doppler secrets get DNS_UPDATE_KEYSECRET -p tf-at-home -c prd --plain; } > ./tf-apply.tsig
kdig -k ./tf-apply.tsig @172.21.99.5 +norecurse rtrox.io SOA | grep 'status:'
shred -u ./tf-apply.tsig
```

`status: NOERROR` is right; `NOTAUTH` means no ACL entry lets `tf-apply` read.

### Check that the zone is loaded

```bash
kdig @172.21.99.5 rtrox.io SOA            # the primary
kdig @172.30.99.1 -p 8053 rtrox.io SOA    # ns1 (and .2 for ns2)
kdig @172.21.99.3 -p 8053 rtrox.io SOA    # ns3 (and .4 for ns4)
kdig @172.19.32.203 rtrox.io SOA          # knot-secondary (from an allowed host)
task dns:check-internal-zone              # every name and type of the public zone is present
task dns:check-internal-names             # the names built from the inventory (hosts, apex, *.nas, mini), exact addresses
kdig @172.21.99.3 -p 8053 21.172.in-addr.arpa SOA   # a reverse zone (ns3, ns4, mini only)
```

`task dns:check-internal-zone` checks ns3 and ns4 by default, so it fails
until both have been applied (`task ansible:knot-apply` first, then each
host); until then, pass `SERVER=` to check the others.

The serials should match the primary's. The `KnotSecondarySerialLag` alert fires
when one trails by 30 minutes.

Open: a fallback is not decided (#2520).
