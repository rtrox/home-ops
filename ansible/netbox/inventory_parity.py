#!/usr/bin/env python3
"""Compare what the readers take from inventory/*.yaml with NetBox (#2920).

`task inventory:parity` runs this with the view-only NETBOX_INVENTORY_TOKEN.
It reads NetBox (sites, aggregates, prefixes, VLANs, IP ranges, IP addresses,
devices, VMs; never interfaces, so never a MAC) and compares, field by field,
every value a reader uses from sites.yaml and hosts.yaml:

  site.*     the supernet (an aggregate), each site's name, status (active or
             planned), block and HE prefix (container prefixes)
  subnet.*   each subnet's cidr, name (subnet_name), site, VLAN,
             kea_reservations and purpose; no other prefix may have
             kea_reservations or a subnet_name set
  vlan.*     each VLAN's id, purpose (description), cidr and IPv6 prefixes,
             router (dhcp_router), dns_servers (a JSON list), lease_time (an
             integer) and DHCP pool (IP range, both ends' prefix length)
  pool.*     each LoadBalancer pool's prefix (role loadbalancer), moves_to and
             its reserved addresses (status reserved, name as description)
  vip.*      the VIPs: address, role vip, dns_name, unassigned
  host.*     each host's device or VM: site, role, its full group set (as
             inventory/netbox.yaml builds it, against hosts.yaml's transitive
             groups), ansible-managed tag, status, description (purpose),
             primary address and prefix length, dns_name, VLAN, subnet and
             subnet name (from NetBox's prefix tree), bmc_address (the OOB
             IP), app_address and extra_addresses (on the primary interface),
             and no other IPv4 on the host
  moves_to   on the IPs (a host's addresses, the reserved addresses) and the
             pool prefixes; no other object may carry one (a device's
             moves_to field is unused by design)

Not compared, and printed as out of scope on every run: OUT_OF_SCOPE below.

Exit 1 on any difference, 0 when NetBox matches. Output is object names,
field names and the two values (addresses, names, numbers), never a MAC.
`--expect OBJECT:FIELD[=VALUE]` prints a known difference as expected without
counting it (with a VALUE, only while NetBox has that value).

Importable: `yaml_model()`, `index()` and `compare()` are pure, for the seed
(seed_inventory.py), the tests and phase C's gates. Standard library plus
PyYAML (the task runs it through uv).
"""

from __future__ import annotations

import argparse
import importlib.util
import ipaddress as ip
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
INVENTORY = REPO / "inventory"


def _load_sibling(name: str):
    """Import a module from this directory by path (python -I drops it from sys.path)."""
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


_render = _load_sibling("inventory_to_netbox")

TF_TAG = "managed-by-terraform"
MANAGED_TAG = "ansible-managed"
POOL_ROLE = "loadbalancer"
IMPLICIT_GROUPS = {"all", "ungrouped"}
# inventory/netbox.yaml's group rules, mirrored for host.groups: the Pi roles
# (`pis`) and the Proxmox cluster (`vms`).
PI_ROLES = {"dns", "avahi", "dns_apartment_pis"}
VM_CLUSTER = "pve"
# What sites.yaml holds that NetBox can't represent today: not compared, and
# printed as such on every run, with the phase that takes it over.
OUT_OF_SCOPE = [
    "sites.*.clusters (slot, pod_cidr, service_cidr): no NetBox object; phase C5 (inventory:check's NetBox-side replacement)",
    "sites.*.firewall (the per-VLAN rules): no NetBox object; the house work (phase 8)",
    "sites.*.status permanent vs temporary (both are NetBox active): the house work (phase 8, the apartment retires)",
]
VIP_ROLE = "vip"
# Masked from every printed line, as a last guard (nothing compared is a MAC).
MAC_ANY = re.compile(
    r"([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}|([0-9A-Fa-f]{4}\.){2}[0-9A-Fa-f]{4}|\b[0-9A-Fa-f]{12}\b"
)


# --- the YAML side ----------------------------------------------------------


def _plen(cidr: str) -> int:
    return ip.ip_network(cidr, strict=False).prefixlen


def yaml_model(sites: dict, hosts: dict) -> dict:
    """What the readers take from the YAML, in the shape NetBox should hold it.

    Addresses carry their VLAN's prefix length, as the sync wrote them
    (172.21.1.12/16); a reserved LoadBalancer address carries its pool's.
    `moves_to` is per address: {current host address: target host address}.
    """
    model: dict = {
        "supernet": sites.get("supernet"),
        "sites": [],
        "subnets": [],
        "vlan_prefixes": [],
        "vlans": [],
        "pools": [],
        "vips": [],
        "hosts": [],
    }
    vlan_cidr: dict[tuple[str, str], str] = {}
    for skey, s in (sites.get("sites") or {}).items():
        model["sites"].append(
            {
                "slug": skey,
                "name": s["name"],
                # NetBox has active (permanent or temporary) and planned (free);
                # the permanent/temporary distinction is out of scope (OUT_OF_SCOPE).
                "status": _render.site_status(s["status"]),
                "block": s["block"],
                "he_prefix": (s.get("ipv6") or {}).get("he_prefix"),
            }
        )
        for vkey, v in (s.get("vlans") or {}).items():
            vlan_cidr[(skey, vkey)] = v["cidr"]
            model["vlan_prefixes"].append({"site": skey, "vlan": vkey, "cidr": v["cidr"]})
            if v.get("ipv6"):
                model["vlan_prefixes"].append({"site": skey, "vlan": vkey, "cidr": v["ipv6"]})
            dhcp = v.get("dhcp")
            model["vlans"].append(
                {
                    "site": skey,
                    "name": vkey,
                    "vid": v["id"],
                    "purpose": v.get("purpose") or "",
                    "cidr": v["cidr"],
                    "router": v.get("router"),
                    "dns_servers": [str(x) for x in v["dns_servers"]] if v.get("dns_servers") else None,
                    "lease_time": int(v["lease_time"]) if v.get("lease_time") is not None else None,
                    "dhcp": (str(dhcp["start"]), str(dhcp["end"])) if dhcp else None,
                }
            )
            for sk, sub in (v.get("subnets") or {}).items():
                model["subnets"].append(
                    {
                        "site": skey,
                        "vlan": vkey,
                        "name": sk,
                        "cidr": sub["cidr"],
                        "kea_reservations": bool(sub.get("kea_reservations", False)),
                        "purpose": sub.get("purpose") or "",
                    }
                )
        for pkey, pool in (s.get("loadbalancer_pools") or {}).items():
            n = _plen(pool["cidr"])
            model["pools"].append(
                {
                    "site": skey,
                    "name": pkey,
                    "cidr": pool["cidr"],
                    "moves_to": pool.get("moves_to"),
                    "reserved": [
                        {"name": rname, "address": f"{r['address']}/{n}", "moves_to": r.get("moves_to")}
                        for rname, r in (pool.get("reserved") or {}).items()
                    ],
                }
            )

    def vlan_of(site: str, addr: str) -> str | None:
        a = ip.ip_address(addr)
        for (sk, vk), c in vlan_cidr.items():
            if sk == site and a in ip.ip_network(c):
                return vk
        return None

    def with_len(site: str, vlan: str, addr: str) -> str:
        return f"{addr}/{_plen(vlan_cidr[(site, vlan)])}"

    host_vars, direct, children = _render.walk_groups(hosts)
    offline = _render.members("offline", direct, children)
    unmanaged_all = _render.members("unmanaged", direct, children)
    unmanaged_direct = set(direct.get("unmanaged", []))

    def role_of(host: str) -> str:
        # inventory_to_netbox.py's rule: the first group that lists the host
        # itself, other than the meta groups; `unmanaged` if it's listed there.
        if host in unmanaged_direct:
            return "unmanaged"
        for g in direct:
            if g not in _render.META_GROUPS and host in direct[g]:
                return g
        return "unmanaged"

    subnet_cidr = {(s["site"], s["vlan"], s["name"]): s["cidr"] for s in model["subnets"]}

    def groups_of(host: str) -> list[str]:
        # Every group the host is in, directly or through a child group, as
        # `ansible-inventory --list` (and inventory_diff.py) sees it.
        return sorted(
            g for g in direct if g not in IMPLICIT_GROUPS and host in _render.members(g, direct, children)
        )

    for host, hv in host_vars.items():
        addr = hv.get("address")
        if not addr:
            continue
        site, vlan = hv["site"], hv["vlan"]
        if host in _render.VIP_HOSTS:
            model["vips"].append(
                {"name": host, "address": with_len(site, vlan, addr), "dns_name": hv.get("dns_name") or ""}
            )
            continue
        bmc = hv.get("bmc_address")
        bmc_vlan = vlan_of(site, bmc) if bmc else None
        moves: dict[str, str] = {}
        m = hv.get("moves_to") or {}
        if m:
            moves[str(addr)] = str(m["address"])
            if hv.get("app_address") and m.get("app_address"):
                moves[str(hv["app_address"])] = str(m["app_address"])
            if bmc and m.get("bmc_address"):
                moves[str(bmc)] = str(m["bmc_address"])
        model["hosts"].append(
            {
                "name": host,
                "site": site,
                "vlan": vlan,
                "subnet": subnet_cidr.get((site, vlan, hv["subnet"])) if hv.get("subnet") else None,
                "subnet_name": hv.get("subnet"),
                "groups": groups_of(host),
                "address": with_len(site, vlan, addr),
                "dns_name": hv.get("dns_name") or "",
                "role": role_of(host),
                "ansible_managed": host not in unmanaged_all,
                "status": "offline" if host in offline else "active",
                "purpose": hv.get("purpose") or "",
                "bmc_address": with_len(site, bmc_vlan, bmc) if bmc and bmc_vlan else (bmc and f"{bmc}/?"),
                "app_address": with_len(site, vlan, hv["app_address"]) if hv.get("app_address") else None,
                "extra_addresses": [
                    {"vlan": x["vlan"], "address": with_len(site, x["vlan"], x["address"])}
                    for x in hv.get("extra_addresses") or []
                ],
                "moves_to": moves,
                "moves_to_site": m.get("site") if m else None,
                "moves_to_vlan": m.get("vlan") if m else None,
            }
        )
    return model


def load_yaml_model(inventory: Path = INVENTORY) -> dict:
    sites, hosts = _render.load(inventory)
    return yaml_model(sites, hosts)


# --- the NetBox side --------------------------------------------------------

LISTINGS = {
    "sites": "dcim/sites/",
    "aggregates": "ipam/aggregates/",
    "prefixes": "ipam/prefixes/",
    "vlans": "ipam/vlans/",
    "ip_ranges": "ipam/ip-ranges/",
    "ip_addresses": "ipam/ip-addresses/",
    "devices": "dcim/devices/",
    "vms": "virtualization/virtual-machines/",
}


class NetBoxError(SystemExit):
    pass


class NetBox:
    """A minimal REST client. Errors print the method, path and status only."""

    def __init__(self, url: str, token: str):
        if not url.startswith("https://"):
            raise NetBoxError("NETBOX_URL must be https://")
        self.url = url.rstrip("/")
        scheme = "Bearer" if token.startswith("nbt_") else "Token"
        self.headers = {
            "Authorization": f"{scheme} {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    def request(self, method: str, path: str, body: dict | None = None) -> dict:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(f"{self.url}/api/{path}", data=data, method=method, headers=self.headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r) if r.status != 204 else {}
        except urllib.error.HTTPError as e:
            # The body can echo submitted fields; print only the status.
            raise NetBoxError(f"NetBox {method} {path.split('?')[0]}: HTTP {e.code}") from None
        except urllib.error.URLError as e:
            raise NetBoxError(f"NetBox {method} {path.split('?')[0]}: {type(e.reason).__name__}") from None

    def list(self, path: str) -> list[dict]:
        body = self.request("GET", f"{path}?{urllib.parse.urlencode({'limit': 0})}")
        results = body.get("results") or []
        if body.get("next") or body.get("count") != len(results):
            # A short listing would make objects look missing.
            raise NetBoxError(f"{path}: listing is truncated; refusing to continue")
        return results


def fetch(nb: NetBox) -> dict[str, list[dict]]:
    return {kind: nb.list(path) for kind, path in LISTINGS.items()}


def _slug(v) -> str | None:
    return v.get("slug") if isinstance(v, dict) else None


def _value(v):
    return v.get("value") if isinstance(v, dict) else v


def tags_of(o: dict) -> set[str]:
    return {t.get("slug") for t in o.get("tags") or []}


def cf(o: dict, name: str):
    return (o.get("custom_fields") or {}).get(name)


def host_part(address: str) -> str:
    return address.split("/")[0]


def owner_of(ipobj: dict) -> tuple[str | None, str | None]:
    """(kind, name) of the device or VM an IP is assigned to, or (None, None)."""
    ao = ipobj.get("assigned_object") or {}
    if ao.get("device"):
        return "device", ao["device"].get("name")
    if ao.get("virtual_machine"):
        return "vm", ao["virtual_machine"].get("name")
    return None, None


class Index:
    """Lookups over one fetch()."""

    def __init__(self, data: dict[str, list[dict]]):
        self.data = data
        self.prefixes: dict[str, list[dict]] = {}
        for p in data["prefixes"]:
            self.prefixes.setdefault(p["prefix"], []).append(p)
        self.vlans_by_id = {v["id"]: v for v in data["vlans"]}
        self.vlans: dict[tuple[str, str], list[dict]] = {}
        for v in data["vlans"]:
            self.vlans.setdefault((_slug(v.get("site")) or "", v["name"]), []).append(v)
        self.ips_by_host: dict[str, list[dict]] = {}
        self.ips_by_id = {}
        for a in data["ip_addresses"]:
            self.ips_by_host.setdefault(host_part(a["address"]), []).append(a)
            self.ips_by_id[a["id"]] = a
        self.hosts: dict[str, list[tuple[str, dict]]] = {}
        for d in data["devices"]:
            self.hosts.setdefault(d["name"], []).append(("device", d))
        for v in data["vms"]:
            self.hosts.setdefault(v["name"], []).append(("vm", v))
        self._vlan_prefixes = [
            (ip.ip_network(p["prefix"]), p)
            for p in data["prefixes"]
            if p.get("vlan") and ip.ip_network(p["prefix"]).version == 4
        ]
        self._v4_prefixes = [
            (ip.ip_network(p["prefix"]), p) for p in data["prefixes"] if ip.ip_network(p["prefix"]).version == 4
        ]

    def prefix(self, cidr: str) -> dict | None:
        found = self.prefixes.get(cidr) or []
        return found[0] if len(found) == 1 else None

    def vlan(self, site: str, name: str) -> dict | None:
        found = self.vlans.get((site, name)) or []
        return found[0] if len(found) == 1 else None

    def vlan_key(self, vlan_ref) -> tuple[str, str] | None:
        if not vlan_ref:
            return None
        v = self.vlans_by_id.get(vlan_ref.get("id"))
        if not v:
            return None
        return (_slug(v.get("site")) or "", v["name"])

    def vlan_of_address(self, addr: str) -> tuple[str, str] | None:
        """(site, VLAN) of the most specific VLAN-linked prefix holding addr."""
        a = ip.ip_address(host_part(addr))
        best = None
        for net, p in self._vlan_prefixes:
            if a in net and (best is None or net.prefixlen > best[0].prefixlen):
                best = (net, p)
        return self.vlan_key(best[1]["vlan"]) if best else None

    def _most_specific(self, addr: str) -> dict | None:
        a = ip.ip_address(host_part(addr))
        best = None
        for net, p in self._v4_prefixes:
            if _value(p.get("status")) == "container":
                continue
            if a in net and (best is None or net.prefixlen > best[0].prefixlen):
                best = (net, p)
        return best[1] if best else None

    def most_specific_prefix(self, addr: str) -> str | None:
        p = self._most_specific(addr)
        return p["prefix"] if p else None

    def subnet_name_of_address(self, addr: str) -> str | None:
        """The subnet_name of the most specific prefix holding addr (None for a VLAN's own)."""
        p = self._most_specific(addr)
        return (cf(p, "subnet_name") or None) if p else None

    def host(self, name: str) -> tuple[str, dict] | None:
        found = self.hosts.get(name) or []
        return found[0] if len(found) == 1 else None

    def ips_of_host(self, kind: str, name: str) -> list[dict]:
        return [a for a in self.data["ip_addresses"] if owner_of(a) == (kind, name)]

    def ip_on_host(self, kind: str, name: str, addr: str) -> dict | None:
        for a in self.ips_of_host(kind, name):
            if host_part(a["address"]) == host_part(addr):
                return a
        return None

    def primary_ip(self, obj: dict) -> dict | None:
        ref = obj.get("primary_ip4")
        return self.ips_by_id.get(ref["id"]) if ref else None


def netbox_groups(kind: str, obj: dict) -> list[str]:
    """The groups inventory/netbox.yaml puts a host in (its keyed_groups and groups)."""
    managed = MANAGED_TAG in tags_of(obj)
    active = _value(obj.get("status")) == "active"
    role = _slug(obj.get("role"))
    out = set()
    if not managed:
        out.add("unmanaged")
    elif active and role:
        out.add(role)
    if managed and (not active or not role):
        out.add("offline")
    if kind == "vm" and (obj.get("cluster") or {}).get("name") == VM_CLUSTER:
        out.add("vms")
    if managed and active and role in PI_ROLES:
        out.add("pis")
    return sorted(out)


def index(data: dict[str, list[dict]]) -> Index:
    return Index(data)


# --- the comparison ----------------------------------------------------------


class Diff:
    __slots__ = ("field", "obj", "want", "have")

    def __init__(self, field: str, obj: str, want, have):
        self.field, self.obj, self.want, self.have = field, obj, want, have

    def key(self) -> str:
        return f"{self.obj}:{self.field}"

    def line(self) -> str:
        return MAC_ANY.sub("<mac>", f"{self.field} {self.obj}: yaml={_show(self.want)} netbox={_show(self.have)}")

    def __repr__(self) -> str:
        return f"Diff({self.line()})"


def _show(v) -> str:
    if v is None:
        return "-"
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(str(x) for x in v) + "]"
    return str(v)


def _norm_list(v):
    if v in (None, "", []):
        return None
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return [v]
    return [str(x) for x in v] if isinstance(v, list) else v


def _strict_list(v):
    """A JSON list as NetBox returns it; anything else (a string too) is shown as-is so it differs."""
    if v is None:
        return None
    if isinstance(v, list) and all(isinstance(x, str) for x in v):
        return v
    return f"not a list of strings: {v!r}"


def _strict_int(v):
    if v is None or (isinstance(v, int) and not isinstance(v, bool)):
        return v
    return f"not an integer: {v!r}"


def _norm_str(v) -> str:
    return "" if v is None else str(v)


def compare(model: dict, idx: Index) -> list[Diff]:
    out: list[Diff] = []

    def diff(field, obj, want, have):
        if want != have:
            out.append(Diff(field, obj, want, have))

    # --- the supernet and the sites ---
    if model.get("supernet"):
        aggs = [a["prefix"] for a in idx.data.get("aggregates", [])]
        diff("site.supernet", "supernet", model["supernet"], model["supernet"] if model["supernet"] in aggs else None)
    sites_by_slug = {s.get("slug"): s for s in idx.data.get("sites", [])}
    for st in model.get("sites", []):
        ns = sites_by_slug.get(st["slug"])
        if ns is None:
            diff("site.exists", st["slug"], "present", None)
            continue
        diff("site.name", st["slug"], st["name"], ns.get("name"))
        diff("site.status", st["slug"], st["status"], _value(ns.get("status")))
        for field, cidr in (("site.block", st["block"]), ("site.he_prefix", st["he_prefix"])):
            if not cidr:
                continue
            p = idx.prefix(cidr)
            if p is None:
                diff(field, st["slug"], cidr, _count_or_missing(idx.prefixes.get(cidr)))
                continue
            diff(f"{field}_status", st["slug"], "container", _value(p.get("status")))
            diff(f"{field}_site", st["slug"], st["slug"], _slug(p.get("scope")))

    # --- subnets and VLAN prefixes ---
    flagged_want, named_want = set(), {}
    for s in model["subnets"]:
        name = f"{s['site']}/{s['vlan']}/{s['name']}"
        named_want[s["cidr"]] = s["name"]
        if s["kea_reservations"]:
            flagged_want.add(s["cidr"])
        p = idx.prefix(s["cidr"])
        if p is None:
            diff("subnet.cidr", name, s["cidr"], _count_or_missing(idx.prefixes.get(s["cidr"])))
            continue
        diff("subnet.name", name, s["name"], cf(p, "subnet_name") or None)
        diff("subnet.site", name, s["site"], _slug(p.get("scope")))
        diff("subnet.vlan", name, (s["site"], s["vlan"]), idx.vlan_key(p.get("vlan")))
        diff("subnet.kea_reservations", name, s["kea_reservations"], bool(cf(p, "kea_reservations")))
        diff("subnet.purpose", name, s["purpose"], _norm_str(cf(p, "purpose")))
    flagged_have = {p["prefix"] for p in idx.data["prefixes"] if cf(p, "kea_reservations")}
    for extra in sorted(flagged_have - flagged_want):
        diff("subnet.kea_reservations", extra, False, True)
    # A subnet name on a prefix that isn't that subnet would be selected by it.
    for p in idx.data["prefixes"]:
        if cf(p, "subnet_name") and p["prefix"] not in named_want:
            diff("subnet.name", p["prefix"], None, cf(p, "subnet_name"))

    for vp in model["vlan_prefixes"]:
        name = f"{vp['site']}/{vp['vlan']}"
        p = idx.prefix(vp["cidr"])
        if p is None:
            diff("vlan.cidr", name, vp["cidr"], _count_or_missing(idx.prefixes.get(vp["cidr"])))
            continue
        diff("vlan.cidr_site", name, vp["site"], _slug(p.get("scope")))
        diff("vlan.cidr_vlan", name, (vp["site"], vp["vlan"]), idx.vlan_key(p.get("vlan")))

    # --- VLANs ---
    for v in model["vlans"]:
        name = f"{v['site']}/{v['name']}"
        nv = idx.vlan(v["site"], v["name"])
        if nv is None:
            diff("vlan.exists", name, "present", _count_or_missing(idx.vlans.get((v["site"], v["name"]))))
            continue
        diff("vlan.vid", name, v["vid"], nv.get("vid"))
        diff("vlan.purpose", name, v["purpose"], _norm_str(nv.get("description")))
        diff("vlan.dhcp_router", name, v["router"], cf(nv, "dhcp_router") or None)
        # Strict: readers get a real JSON list and a real integer, never a
        # string to parse (the seed writes both typed).
        diff("vlan.dhcp_dns_servers", name, v["dns_servers"], _strict_list(cf(nv, "dhcp_dns_servers")))
        diff("vlan.dhcp_lease_time", name, v["lease_time"], _strict_int(cf(nv, "dhcp_lease_time")))
        net = ip.ip_network(v["cidr"])
        ranges = [
            r
            for r in idx.data["ip_ranges"]
            if "dhcp" in tags_of(r) and ip.ip_address(host_part(r["start_address"])) in net
        ]
        have = [
            (
                host_part(r["start_address"]),
                host_part(r["end_address"]),
                _plen(r["start_address"]),
                _plen(r["end_address"]),
            )
            for r in ranges
        ]
        want = [(v["dhcp"][0], v["dhcp"][1], net.prefixlen, net.prefixlen)] if v["dhcp"] else []
        diff("vlan.dhcp_range", name, want or None, sorted(have) or None)

    # --- LoadBalancer pools ---
    moves_want: dict[str, str] = {}  # "<kind> <key>" -> target
    for pool in model["pools"]:
        name = f"{pool['site']}/{pool['name']}"
        p = idx.prefix(pool["cidr"])
        if p is None:
            diff("pool.cidr", name, pool["cidr"], _count_or_missing(idx.prefixes.get(pool["cidr"])))
        else:
            diff("pool.role", name, POOL_ROLE, _slug(p.get("role")))
            diff("pool.site", name, pool["site"], _slug(p.get("scope")))
        if pool["moves_to"]:
            moves_want[f"prefix {pool['cidr']}"] = pool["moves_to"]
        net = ip.ip_network(pool["cidr"])
        want_reserved = {host_part(r["address"]) for r in pool["reserved"]}
        for r in pool["reserved"]:
            rname = f"{name}/{r['name']}"
            if r["moves_to"]:
                moves_want[f"ip {host_part(r['address'])}"] = r["moves_to"]
            found = idx.ips_by_host.get(host_part(r["address"])) or []
            if len(found) != 1:
                diff("pool.reserved", rname, r["address"], _count_or_missing(found))
                continue
            a = found[0]
            diff("pool.reserved_address", rname, r["address"], a["address"])
            diff("pool.reserved_status", rname, "reserved", _value(a.get("status")))
            diff("pool.reserved_description", rname, r["name"], _norm_str(a.get("description")))
            diff("pool.reserved_assigned", rname, None, owner_of(a)[1])
        for a in idx.data["ip_addresses"]:
            ha = ip.ip_address(host_part(a["address"]))
            if ha.version == 4 and ha in net and _value(a.get("status")) == "reserved":
                if str(ha) not in want_reserved:
                    diff("pool.reserved", f"{name}/{ha}", None, a["address"])

    # --- VIPs ---
    for vip in model["vips"]:
        found = idx.ips_by_host.get(host_part(vip["address"])) or []
        if len(found) != 1:
            diff("vip.address", vip["name"], vip["address"], _count_or_missing(found))
            continue
        a = found[0]
        diff("vip.address", vip["name"], vip["address"], a["address"])
        diff("vip.role", vip["name"], VIP_ROLE, _value(a.get("role")))
        diff("vip.dns_name", vip["name"], vip["dns_name"], _norm_str(a.get("dns_name")))
        diff("vip.assigned", vip["name"], None, owner_of(a)[1])

    # --- hosts ---
    for h in model["hosts"]:
        name = h["name"]
        found = idx.hosts.get(name) or []
        if len(found) != 1:
            diff("host.exists", name, "one device or VM", _count_or_missing(found))
            continue
        kind, obj = found[0]
        diff("host.site", name, h["site"], _slug(obj.get("site")))
        diff("host.role", name, h["role"], _slug(obj.get("role")))
        diff("host.groups", name, h["groups"], netbox_groups(kind, obj))
        diff("host.ansible_managed", name, h["ansible_managed"], MANAGED_TAG in tags_of(obj))
        diff("host.status", name, h["status"], _value(obj.get("status")))
        diff("host.description", name, h["purpose"], _norm_str(obj.get("description")))
        prim = idx.primary_ip(obj)
        if prim is None:
            diff("host.address", name, h["address"], None)
            continue
        diff("host.address", name, host_part(h["address"]), host_part(prim["address"]))
        diff("host.prefix_length", name, _plen(h["address"]), _plen(prim["address"]))
        diff("host.dns_name", name, h["dns_name"], _norm_str(prim.get("dns_name")))
        diff("host.vlan", name, (h["site"], h["vlan"]), idx.vlan_of_address(prim["address"]))
        if h["subnet"]:
            diff("host.subnet", name, h["subnet"], idx.most_specific_prefix(prim["address"]))
        # Every host: a reader selecting by subnet name (mini-nodes) must pick
        # the same hosts from NetBox as from the YAML.
        diff("host.subnet_name", name, h["subnet_name"], idx.subnet_name_of_address(prim["address"]))
        iface = (prim.get("assigned_object_type"), prim.get("assigned_object_id"))

        # The OOB IP is the BMC (devices only; NetBox VMs have none).
        oob_ref = obj.get("oob_ip")
        oob = idx.ips_by_id.get(oob_ref["id"]) if oob_ref else None
        diff("host.bmc_address", name, h["bmc_address"], oob["address"] if oob else None)

        accounted = {prim["id"]} | ({oob["id"]} if oob else set())
        if h["app_address"]:
            a = idx.ip_on_host(kind, name, h["app_address"])
            diff("host.app_address", name, h["app_address"], a["address"] if a else None)
            if a:
                accounted.add(a["id"])
                diff("host.app_address_interface", name, "primary interface",
                     "primary interface" if (a.get("assigned_object_type"), a.get("assigned_object_id")) == iface else "other")
        for x in h["extra_addresses"]:
            a = idx.ip_on_host(kind, name, x["address"])
            diff("host.extra_addresses", f"{name} {x['vlan']}", x["address"], a["address"] if a else None)
            if a:
                accounted.add(a["id"])
                diff("host.extra_addresses_interface", f"{name} {x['vlan']}", "primary interface",
                     "primary interface" if (a.get("assigned_object_type"), a.get("assigned_object_id")) == iface else "other")
        for a in idx.ips_of_host(kind, name):
            if a["id"] not in accounted and ip.ip_interface(a["address"]).version == 4:
                diff("host.extra_addresses", f"{name} (not in the YAML)", None, a["address"])

        for cur, target in h["moves_to"].items():
            moves_want[f"ip {cur}"] = target
        if h["moves_to_site"]:
            target = h["moves_to"].get(host_part(h["address"]))
            if target:
                diff("host.moves_to_vlan", name, (h["moves_to_site"], h["moves_to_vlan"]), idx.vlan_of_address(target))

    # --- moves_to, on every object NetBox has ---
    moves_have: dict[str, str] = {}
    for p in idx.data["prefixes"]:
        if cf(p, "moves_to"):
            moves_have[f"prefix {p['prefix']}"] = str(cf(p, "moves_to"))
    for a in idx.data["ip_addresses"]:
        if cf(a, "moves_to"):
            moves_have[f"ip {host_part(a['address'])}"] = str(cf(a, "moves_to"))
    for d in idx.data["devices"]:
        if cf(d, "moves_to"):
            # Unused by design: the seed puts moves_to on the IPs (one per
            # address, the NAS has three), never on a device, so a value here
            # is a difference.
            moves_have[f"device {d['name']}"] = str(cf(d, "moves_to"))
    for k in sorted(set(moves_want) | set(moves_have)):
        diff("moves_to", k, moves_want.get(k), moves_have.get(k))
    return out


def _count_or_missing(found) -> str | None:
    if not found:
        return None
    return f"{len(found)} objects"


def parse_expect(specs) -> dict[str, str | None]:
    """OBJECT:FIELD or OBJECT:FIELD=VALUE -> {OBJECT:FIELD: VALUE or None}.

    With a VALUE, the difference is expected only while NetBox has exactly that
    value (as printed after `netbox=`); any other value is counted.
    """
    out: dict[str, str | None] = {}
    for spec in specs:
        key, sep, value = spec.partition("=")
        out[key] = value if sep else None
    return out


def _expected(d: Diff, expect: dict[str, str | None]) -> bool:
    if d.key() not in expect:
        return False
    value = expect[d.key()]
    return value is None or _show(d.have) == value


def summarize(diffs: list[Diff], expect) -> tuple[list[Diff], list[Diff], Counter]:
    if not isinstance(expect, dict):
        expect = parse_expect(expect)
    counted = [d for d in diffs if not _expected(d, expect)]
    expected = [d for d in diffs if _expected(d, expect)]
    return counted, expected, Counter(d.field for d in counted)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--inventory", type=Path, default=INVENTORY)
    ap.add_argument(
        "--expect",
        action="append",
        default=[],
        metavar="OBJECT:FIELD[=VALUE]",
        help="a known difference, printed as expected and not counted (e.g. nas.rtrox.io:host.role=truenas; "
        "with =VALUE only while NetBox has that value)",
    )
    ap.add_argument("--summary", action="store_true", help="counts per field only, no values")
    args = ap.parse_args(argv)
    token = os.environ.get("NETBOX_INVENTORY_TOKEN") or os.environ.get("NETBOX_TOKEN")
    if not token:
        print("no NetBox token in the environment (run through task inventory:parity)", file=sys.stderr)
        return 2
    nb = NetBox(os.environ.get("NETBOX_URL", "https://netbox.rtrox.io"), token)
    model = load_yaml_model(args.inventory)
    diffs = compare(model, index(fetch(nb)))
    expect = parse_expect(args.expect)
    counted, expected, counts = summarize(diffs, expect)
    unused = set(expect) - {d.key() for d in expected}
    if not args.summary:
        for d in counted:
            print(d.line())
    for d in expected:
        print(f"expected: {d.line()}" if not args.summary else f"expected: {d.field} {d.obj}")
    for u in sorted(unused):
        # A stale --expect hides nothing, but it should go.
        print(f"note: --expect {u} matched no difference (or not its value); drop or update it")
    for item in OUT_OF_SCOPE:
        print(f"not compared (out of scope for the gate): {item}")
    print(f"{len(counted)} difference(s), {len(expected)} expected")
    for field, n in sorted(counts.items()):
        print(f"  {field}: {n}")
    return 1 if counted else 0


if __name__ == "__main__":
    sys.exit(main())
