# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml==6.0.2", "jsonschema==4.23.0"]
# ///
"""Validate inventory/sites.yaml and inventory/hosts.yaml.

Run with `task inventory:check`. Checks the JSON Schemas in schema/, then the
sheet's own rules: each address inside its VLAN's CIDR and its subnet, DHCP DNS
servers valid IPv4, a router (inside the VLAN) on every VLAN that declares DHCP
options, no
duplicate addresses or names (reserved LoadBalancer addresses and moves_to
destinations included), every site block inside the supernet, every host has a site and a vlan that exist,
no host or reserved address in a /24 that a DHCP pool touches or that a subnet with
`kea_reservations: true` covers (Kea owns those PTRs),
and the static copies of the apartment's reverse-zone list (cluster-apps) equal the list
derived from sites.yaml (the same derivation as dns_apartment_reverse_zones in group_vars/all.yaml).
Since #2920 phase C2 the live source of dns_apartment_reverse_zones is NetBox (the netbox_ipam
lookup), not sites.yaml; `task inventory:parity` keeps the two in step until this check moves to
NetBox (phases C3/C5).
Exits non-zero on any error. Warnings (a router outside a VLAN that has no DHCP options) don't fail.
"""

from __future__ import annotations

import ipaddress as ip
import json
import re
import sys
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
errors: list[str] = []
# (address, owner, moves_to address or None) for every reserved LoadBalancer address,
# filled by check_sites and claimed alongside the hosts' addresses.
reserved_claims: list[tuple[ip.IPv4Address, str, ip.IPv4Address | None]] = []
# (a /24 a VLAN's DHCP pool touches, or one a subnet with `kea_reservations: true`
# covers, and its label), filled by check_sites.
# Kea's DDNS key may write any PTR in these /24s (Knot ACL kea-ddns-reverse,
# issue #2556), so no claimed address may sit in one.
pool_nets: list[tuple[ip.IPv4Network, str]] = []
warnings: list[str] = []


def err(msg: str) -> None:
    errors.append(msg)


def load(name: str):
    return yaml.safe_load((HERE / name).read_text())


def validate_schema(doc, schema_name: str, label: str) -> bool:
    schema = json.loads((HERE / "schema" / schema_name).read_text())
    found = sorted(Draft202012Validator(schema).iter_errors(doc), key=lambda e: list(e.absolute_path))
    for e in found:
        path = "/".join(str(p) for p in e.absolute_path) or "<root>"
        err(f"{label}: {path}: {e.message}")
    return not found


def net(value: str, where: str):
    try:
        return ip.ip_network(value, strict=True)
    except ValueError as e:
        err(f"{where}: bad CIDR {value!r}: {e}")
        return None


def addr(value: str, where: str):
    try:
        return ip.ip_address(value)
    except ValueError as e:
        err(f"{where}: bad address {value!r}: {e}")
        return None


def overlapping(items: list[tuple[str, ip.IPv4Network]], what: str) -> None:
    for i, (na, a) in enumerate(items):
        for nb, b in items[i + 1 :]:
            if a.overlaps(b):
                err(f"{what}: {na} ({a}) overlaps {nb} ({b})")


def check_sites(sites: dict, supernet_cidr: str) -> dict:
    """Returns {site: {vlan: (network, {subnet: network})}} for the host checks."""
    parsed: dict = {}
    blocks = []
    supernet = net(supernet_cidr, "supernet")
    for sname, site in sites.items():
        block = net(site["block"], f"sites.{sname}.block")
        if block:
            blocks.append((sname, block))
            if supernet and not block.subnet_of(supernet):
                err(f"sites.{sname}.block: {block} is outside the supernet {supernet}")
        he = site.get("ipv6", {}).get("he_prefix")
        he_net = net(he, f"sites.{sname}.ipv6.he_prefix") if he else None
        parsed[sname] = {}
        vlan_nets, ids = [], {}
        for vname, vlan in site.get("vlans", {}).items():
            where = f"sites.{sname}.vlans.{vname}"
            vnet = net(vlan["cidr"], f"{where}.cidr")
            if not vnet:
                continue
            if block and not vnet.subnet_of(block):
                err(f"{where}: {vnet} is outside the site block {block}")
            if vlan["id"] in ids:
                err(f"{where}: VLAN id {vlan['id']} already used by {ids[vlan['id']]}")
            ids[vlan["id"]] = vname
            vlan_nets.append((vname, vnet))
            if "router" in vlan:
                r = addr(vlan["router"], f"{where}.router")
                if r and r not in vnet:
                    # An error once the VLAN declares DHCP options (Kea reads the router
                    # with them); otherwise a warning (an address still to confirm).
                    if "dns_servers" in vlan or "lease_time" in vlan:
                        err(f"{where}.router: {r} is outside {vnet}")
                    else:
                        warnings.append(f"{where}.router: {r} is outside {vnet} (confirm it on the router)")
            elif "dns_servers" in vlan or "lease_time" in vlan:
                err(f"{where}: dns_servers/lease_time need a router")
            if "dhcp" in vlan:
                s = addr(vlan["dhcp"]["start"], f"{where}.dhcp.start")
                e = addr(vlan["dhcp"]["end"], f"{where}.dhcp.end")
                for label, a in (("start", s), ("end", e)):
                    if a and a not in vnet:
                        err(f"{where}.dhcp.{label}: {a} is outside {vnet}")
                if s and e and s > e:
                    err(f"{where}.dhcp: start {s} is after end {e}")
                elif s and e:
                    first = ip.ip_network(f"{s}/24", strict=False)
                    last = ip.ip_network(f"{e}/24", strict=False)
                    n = first
                    while True:
                        pool_nets.append((n, f"{where}.dhcp"))
                        if n == last:
                            break
                        n = ip.ip_network(f"{n.broadcast_address + 1}/24")
            for i, d in enumerate(vlan.get("dns_servers", [])):
                a = addr(d, f"{where}.dns_servers[{i}]")  # lease_time's range is the schema's
                if a and a.version != 4:
                    err(f"{where}.dns_servers[{i}]: {a} is not IPv4")
            if "ipv6" in vlan:
                v6 = net(vlan["ipv6"], f"{where}.ipv6")
                if v6 and he_net and not v6.subnet_of(he_net):
                    err(f"{where}.ipv6: {v6} is outside {he_net}")
            subnets = []
            for subname, sub in vlan.get("subnets", {}).items():
                snet = net(sub["cidr"], f"{where}.subnets.{subname}.cidr")
                if not snet:
                    continue
                if not snet.subnet_of(vnet):
                    err(f"{where}.subnets.{subname}: {snet} is outside the VLAN {vnet}")
                subnets.append((subname, snet))
                if sub.get("kea_reservations"):
                    # Reservations of named devices (Kea publishes their NetBox names):
                    # their PTRs are Kea's too, so the whole /24s count like a pool's.
                    sl = f"{where}.subnets.{subname}"
                    if "dhcp" not in vlan:
                        err(f"{sl}: kea_reservations needs the VLAN to declare dhcp (Kea serves it)")
                    elif snet.prefixlen < 16:
                        err(f"{sl}: kea_reservations needs a subnet no larger than a /16, got {snet}")
                    else:
                        parent = snet if snet.prefixlen <= 24 else snet.supernet(new_prefix=24)
                        for n24 in parent.subnets(new_prefix=24):
                            if any(n24 == p for p, lbl in pool_nets if lbl == f"{where}.dhcp"):
                                err(f"{sl}: {n24} is also a /24 of the DHCP pool (reservation subnets sit outside it)")
                            pool_nets.append((n24, f"{sl} (kea_reservations)"))
            overlapping(subnets, f"{where}.subnets")
            parsed[sname][vname] = (vnet, dict(subnets))
        overlapping(vlan_nets, f"sites.{sname}.vlans")
        for vname in site.get("firewall", {}):
            if vname not in site.get("vlans", {}):
                err(f"sites.{sname}.firewall.{vname}: no such VLAN")
        pods = []
        for cname, c in site.get("clusters", {}).items():
            n = net(c["pod_cidr"], f"sites.{sname}.clusters.{cname}.pod_cidr")
            if n:
                pods.append((f"{sname}/{cname}", n))
        parsed.setdefault("_pods", []).extend(pods)
        for pname, pool in site.get("loadbalancer_pools", {}).items():
            where = f"sites.{sname}.loadbalancer_pools.{pname}"
            p = net(pool["cidr"], f"{where}.cidr")
            m = net(pool["moves_to"], f"{where}.moves_to") if "moves_to" in pool else None
            if m and p and m.overlaps(p):
                err(f"{where}: moves_to {m} overlaps the current pool {p}")
            for rname, r in pool.get("reserved", {}).items():
                rl = f"{where}.reserved.{rname}"
                ra = addr(r["address"], f"{rl}.address")
                if ra and p and ra not in p:
                    err(f"{rl}: {ra} is outside the pool {p}")
                rm = None
                if "moves_to" in r:
                    rm = addr(r["moves_to"], f"{rl}.moves_to")
                    if rm and not m:
                        err(f"{rl}: moves_to is set but the pool has no moves_to")
                    elif rm and m and rm not in m:
                        err(f"{rl}: moves_to {rm} is outside the pool's moves_to {m}")
                    elif rm and ra and int(rm) - int(m.network_address) != int(ra) - int(p.network_address):
                        err(f"{rl}: moves_to {rm} does not keep the host number of {ra}")
                if ra:
                    reserved_claims.append((ra, f"{sname}/{pname}/{rname}", rm))
    overlapping(blocks, "site blocks")
    overlapping(parsed.pop("_pods", []), "cluster pod CIDRs")
    return parsed


def flatten_hosts(doc: dict) -> dict:
    hosts: dict = {}
    groups = doc["all"]["children"]
    for gname, group in groups.items():
        for child in (group.get("children") or {}):
            if child not in groups:
                err(f"hosts: group {gname} lists unknown child group {child!r}")
    for gname, group in groups.items():
        for hname, h in (group.get("hosts") or {}).items():
            if hname in hosts:
                err(f"hosts: {hname} is defined in more than one group ({hosts[hname][0]}, {gname})")
            hosts[hname] = (gname, h or {})
    return hosts


# Names Terraform adds by hand, not from a dns_name: the dns stack's
# internal_extra_hosts (ztnet) and knot-primary (the proxmox stack's, by
# inventory name, terraform/stacks/proxmox/dns.tf).
DNS_HAND_ADDED_NAMES = {"knot-primary.rtrox.io", "ztnet.rtrox.io", "ztnet.zt.rtrox.io"}


def check_hosts(hosts: dict, parsed: dict) -> None:
    seen_addr: dict[ip.IPv4Address, str] = {}
    seen_dns: dict[str, str] = {}
    seen_bmc: dict[str, str] = {}  # <label>-bmc.rtrox.io -> the host that owns it
    moves: list[tuple[ip.IPv4Address, str]] = []

    def where_is(site, vlan, label):
        if site not in parsed:
            err(f"{label}: unknown site {site!r}")
            return None
        if vlan not in parsed[site]:
            err(f"{label}: site {site!r} has no VLAN {vlan!r}")
            return None
        return parsed[site][vlan]

    def claim(a: ip.IPv4Address, owner: str) -> None:
        if a in seen_addr:
            err(f"duplicate address {a}: {seen_addr[a]} and {owner}")
        seen_addr[a] = owner
        # A static address in a pool's /24 would have its PTR written by Kea
        # (the kea-ddns key may update every name there), not the dns stack.
        for pnet, plabel in pool_nets:
            if a in pnet:
                err(f"{owner}: {a} is in {pnet}, a /24 that {plabel} touches (Kea writes its PTRs; issue #2556)")

    for hname, (gname, h) in sorted(hosts.items()):
        label = f"hosts.{hname}"
        found = where_is(h.get("site"), h.get("vlan"), label)
        dns = h.get("dns_name")
        if dns:
            if dns in seen_dns:
                err(f"duplicate DNS name {dns}: {seen_dns[dns]} and {hname}")
            seen_dns[dns] = hname
        if "address" in h and "ansible_host" in h and h["address"] != h["ansible_host"]:
            err(f"{label}: ansible_host {h['ansible_host']} differs from address {h['address']}")
        if "address" in h:
            a = addr(h["address"], f"{label}.address")
            if a and found:
                vnet, subnets = found
                if a not in vnet:
                    err(f"{label}: {a} is outside VLAN {h['vlan']} ({vnet})")
                if "subnet" in h:
                    if h["subnet"] not in subnets:
                        err(f"{label}: VLAN {h['vlan']} has no subnet {h['subnet']!r}")
                    elif a not in subnets[h["subnet"]]:
                        err(f"{label}: {a} is outside subnet {h['subnet']} ({subnets[h['subnet']]})")
            if a:
                claim(a, hname)
        elif "subnet" in h:
            err(f"{label}: subnet is set but address is not")
        # A second address on the host's own interface (an alias, e.g. the
        # NAS's apps address): same VLAN and subnet rules as `address`.
        if "app_address" in h:
            al = f"{label}.app_address"
            if "address" not in h:
                err(f"{al}: app_address is set but address is not")
            a = addr(h["app_address"], al)
            if a and found:
                vnet, subnets = found
                if a not in vnet:
                    err(f"{al}: {a} is outside VLAN {h['vlan']} ({vnet})")
                if h.get("subnet") in subnets and a not in subnets[h["subnet"]]:
                    err(f"{al}: {a} is outside subnet {h['subnet']} ({subnets[h['subnet']]})")
            if a:
                claim(a, f"{hname} (app_address)")
        # The BMC's address (the dns stack writes <label>-bmc.rtrox.io from it):
        # on the host's own site, inside a declared subnet of some VLAN there.
        if "bmc_address" in h:
            bl = f"{label}.bmc_address"
            a = addr(h["bmc_address"], bl)
            if not dns or not dns.endswith(".rtrox.io"):
                err(f"{bl}: needs an rtrox.io dns_name to name the BMC after")
            else:
                bname = f"{dns.split('.')[0]}-bmc.rtrox.io"
                if bname in seen_bmc:
                    err(f"{bl}: {bname} is also the BMC name of {seen_bmc[bname]} (the dns stack keys records by it)")
                seen_bmc[bname] = hname
            if a and h.get("site") in parsed:
                if not any(a in sn for _, subs in parsed[h["site"]].values() for sn in subs.values()):
                    err(f"{bl}: {a} is in no declared subnet of site {h['site']}")
                claim(a, f"{hname} (bmc_address)")
        for i, extra in enumerate(h.get("extra_addresses", [])):
            xl = f"{label}.extra_addresses[{i}]"
            x = where_is(h["site"], extra["vlan"], xl)
            a = addr(extra["address"], xl)
            if a and x and a not in x[0]:
                err(f"{xl}: {a} is outside VLAN {extra['vlan']} ({x[0]})")
            if a:
                claim(a, f"{hname} ({extra['vlan']})")
        if "moves_to" in h:
            m = h["moves_to"]
            ml = f"{label}.moves_to"
            x = where_is(m["site"], m["vlan"], ml)
            a = addr(m["address"], ml)
            if a and x and a not in x[0]:
                err(f"{ml}: {a} is outside VLAN {m['vlan']} ({x[0]})")
            if a:
                moves.append((a, hname))
            # So does the BMC's address: the house needs its own.
            if ("bmc_address" in h) != ("bmc_address" in m):
                err(f"{ml}: bmc_address must be set on both the host and its moves_to, or neither")
            if "bmc_address" in m:
                a = addr(m["bmc_address"], f"{ml}.bmc_address")
                # The BMC sits on another VLAN than the host (management), so
                # it need only lie in some VLAN of the destination site.
                if a and m["site"] in parsed and not any(a in v[0] for v in parsed[m["site"]].values()):
                    err(f"{ml}.bmc_address: {a} is outside every VLAN of site {m['site']}")
                if a:
                    moves.append((a, f"{hname} (bmc_address)"))
            # The alias moves with the host, or the move silently drops it.
            if ("app_address" in h) != ("app_address" in m):
                err(f"{ml}: app_address must be set on both the host and its moves_to, or neither")
            if "app_address" in m:
                a = addr(m["app_address"], f"{ml}.app_address")
                if a and x and a not in x[0]:
                    err(f"{ml}.app_address: {a} is outside VLAN {m['vlan']} ({x[0]})")
                if a:
                    moves.append((a, f"{hname} (app_address)"))

    # A BMC name may not be another host's dns_name (compared after the loop, so
    # host order doesn't matter) or one of the hand-added names above
    # (DNS_HAND_ADDED_NAMES).
    for bname, owner in sorted(seen_bmc.items()):
        if bname in seen_dns:
            err(f"{owner}.bmc_address: {bname} is already the dns_name of {seen_dns[bname]}")
        if bname in DNS_HAND_ADDED_NAMES:
            err(f"{owner}.bmc_address: {bname} is a name the dns stack adds by hand")

    # Reserved LoadBalancer addresses share the address space with the hosts.
    for ra, owner, rm in reserved_claims:
        claim(ra, owner)
        if rm:
            moves.append((rm, owner))
    # Destination addresses aren't claimed (they're free until the move), but
    # they must not collide with each other or with any current address.
    seen_moves: dict[ip.IPv4Address, str] = {}
    for a, owner in moves:
        if a in seen_moves:
            err(f"duplicate moves_to address {a}: {seen_moves[a]} and {owner}")
        seen_moves[a] = owner
        if a in seen_addr:
            err(f"{owner}.moves_to: {a} is already used by {seen_addr[a]}")


# The static copies of dns_apartment_reverse_zones that Ansible can't template:
# (file relative to the repo root, a regex with one group per zone, who reads it).
# A fifth apartment VLAN that misses one gives flaky REFUSED answers on that zone.
REVERSE_ZONE_COPIES = [
    (
        "cluster-apps/mini/network/knot-secondary/app/externalsecret.yaml",
        r"^\s*- domain: (\d+\.\d+\.in-addr\.arpa)\s*$",
        "mini's knot-secondary",
    ),
]


def derived_reverse_zones(sites: dict) -> set[str]:
    """One zone per apartment VLAN /16, as dns_apartment_reverse_zones derives it."""
    zones = set()
    for vlan in sites.get("apartment", {}).get("vlans", {}).values():
        o = vlan["cidr"].split("/")[0].split(".")
        zones.add(f"{o[1]}.{o[0]}.in-addr.arpa")
    return zones


def check_reverse_zone_copies(sites: dict, texts: dict[str, str]) -> None:
    """texts: {file: contents} for REVERSE_ZONE_COPIES; a missing file is an error."""
    want = derived_reverse_zones(sites)
    for rel, pattern, who in REVERSE_ZONE_COPIES:
        if rel not in texts:
            err(f"{rel}: not found (the reverse-zone list of {who})")
            continue
        have = set(re.findall(pattern, texts[rel], re.M))
        if have != want:
            err(
                f"{rel}: {who} lists {sorted(have)} but sites.yaml derives {sorted(want)} "
                f"(missing {sorted(want - have)}, extra {sorted(have - want)}); "
                "update the static list with dns_apartment_reverse_zones"
            )


# NixOS hosts whose network config is in the flake, not cloud-init or
# Ansible: the inventory host and the file that repeats its address.
NIX_HOST_FILES = {"devvm.rtrox.io": "nix/hosts/devvm/default.nix"}


def check_nix_hosts(hosts: dict) -> None:
    """The flake's address for each NixOS host must match the inventory's."""
    for name, rel in NIX_HOST_FILES.items():
        if name not in hosts:
            continue
        path = REPO / rel
        if not path.is_file():
            err(f"{name}: {rel} is missing")
            continue
        found = re.findall(r'^\s*address\s*=\s*"([0-9.]+)";', path.read_text(), re.MULTILINE)
        want = hosts[name][1].get("address")
        if len(found) != 1:
            err(f"{name}: expected one `address = \"...\";` in {rel}, found {len(found)}")
        elif found[0] != want:
            err(f"{name}: {rel} has address {found[0]}, the inventory has {want}")


def main() -> int:
    sites_doc, hosts_doc = load("sites.yaml"), load("hosts.yaml")
    ok = validate_schema(sites_doc, "sites.schema.json", "sites.yaml")
    ok = validate_schema(hosts_doc, "hosts.schema.json", "hosts.yaml") and ok
    if ok:
        parsed = check_sites(sites_doc["sites"], sites_doc["supernet"])
        flat = flatten_hosts(hosts_doc)
        check_hosts(flat, parsed)
        check_nix_hosts(flat)
        check_reverse_zone_copies(
            sites_doc["sites"],
            {rel: (REPO / rel).read_text() for rel, _, _ in REVERSE_ZONE_COPIES if (REPO / rel).is_file()},
        )
    for w in warnings:
        print(f"warning: {w}")
    for e in errors:
        print(f"error: {e}")
    if errors:
        print(f"inventory check failed: {len(errors)} error(s)")
        return 1
    print("inventory check passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
