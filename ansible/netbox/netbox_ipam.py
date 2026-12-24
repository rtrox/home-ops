"""NetBox IPAM data for the Ansible plays (issue #2920, phases C2 and C3): the
VLANs' networks, routers and DHCP ranges, the LoadBalancer pools' reserved
addresses (C2), and for the kea and knot roles (C3) each site's VLANs in the
shape inventory/sites.yaml gave them (DHCP settings, device-class subnets,
LoadBalancer pools), which the plays read from that file until then.

Read by the `netbox_ipam` lookup plugin (ansible/lookup_plugins/netbox_ipam.py)
and, as a script, by `task netbox:inventory-snapshot`, which saves the same
listings for OFFLINE=true runs:

    python3 netbox_ipam.py --snapshot <path>   # NETBOX_INVENTORY_TOKEN in the env

Fail closed: any NetBox error, a truncated listing, or an object that is
missing, ambiguous or malformed raises IpamError naming the object, never a
value from the YAML. Names are matched exactly, client-side (NetBox's custom
field filters are partial matches). Standard library only, plus PyYAML for
reading inventory/netbox.yaml's api_endpoint.

The listings hold VLANs, prefixes, IP ranges and reserved IP addresses, kept to
the fields used here (no MACs: IP addresses' interfaces are dropped).
"""

from __future__ import annotations

import datetime
import ipaddress
import re
import json
import os
import pathlib
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]
INVENTORY_CONFIG = ROOT / "inventory" / "netbox.yaml"
SNAPSHOT_NAME = ".netbox-snapshot.yaml"
# Next to the inventory snapshot; inventory/.netbox-snapshot* is gitignored.
IPAM_SNAPSHOT_NAME = ".netbox-snapshot-ipam.json"
TOKEN_ENV = "NETBOX_INVENTORY_TOKEN"
POOL_ROLE = "loadbalancer"
DHCP_TAG = "dhcp"
# The IPAM snapshot is written right after the inventory snapshot (seconds
# apart). One older than that by more than this is from an earlier run whose
# IPAM write failed: refused, so hosts and site data never mix two runs.
MAX_IPAM_SNAPSHOT_LAG_SECONDS = 300
# The reduced listings' shape. A snapshot of another schema (one written before
# a field was added) is refused rather than read with fields missing.
SNAPSHOT_SCHEMA = 2
# A LoadBalancer pool's name comes from its prefix's description,
# "<name> LoadBalancer pool" (the seed's wording), and only labels the guard's
# entries; a pool described otherwise is named by its prefix.
POOL_NAME_RE = re.compile(r"(\S+) LoadBalancer pool")

# The listings read, and the query each uses. Only status filters server-side
# (a choice field, exact); everything else is matched here.
LISTINGS = {
    "vlans": "ipam/vlans/",
    "prefixes": "ipam/prefixes/",
    "ip_ranges": "ipam/ip-ranges/",
    "reserved_ips": "ipam/ip-addresses/?status=reserved",
}


class IpamError(Exception):
    """NetBox couldn't give a definite answer; the caller must stop."""


# --- fetching ---------------------------------------------------------------


def api_endpoint(config: pathlib.Path = INVENTORY_CONFIG) -> str:
    """inventory/netbox.yaml's api_endpoint: the one place the URL is set."""
    import yaml

    url = (yaml.safe_load(config.read_text()) or {}).get("api_endpoint")
    if not isinstance(url, str) or not url:
        raise IpamError(f"no api_endpoint in {config}")
    return check_url(url)


def check_url(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    local = parts.hostname in ("127.0.0.1", "localhost")
    if parts.scheme != "https" and not (local and parts.scheme == "http"):
        raise IpamError("the NetBox URL must be https://")
    return url.rstrip("/")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect (it would resend the token to wherever it points):
    a 3xx surfaces as an HTTPError, so the fetch fails closed."""

    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def _get(url: str, token: str, path: str) -> dict:
    scheme = "Bearer" if token.startswith("nbt_") else "Token"
    req = urllib.request.Request(
        f"{url}/api/{path}", headers={"Authorization": f"{scheme} {token}", "Accept": "application/json"}
    )
    where = path.split("?")[0]
    try:
        with OPENER.open(req, timeout=60) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        # The body can echo request details; print only the status.
        e.close()
        raise IpamError(f"NetBox GET {where}: HTTP {e.code}") from None
    except urllib.error.URLError as e:
        raise IpamError(f"NetBox GET {where}: unreachable ({type(e.reason).__name__})") from None
    except (OSError, ValueError) as e:
        raise IpamError(f"NetBox GET {where}: {type(e).__name__}") from None


def fetch(url: str, token: str) -> dict:
    """Every listing in full (limit=0), refusing a truncated one, reduced."""
    if not token:
        raise IpamError(f"{TOKEN_ENV} is not set (the ansible:* tasks set it from Doppler ansible/prd)")
    out = {}
    for kind, path in LISTINGS.items():
        sep = "&" if "?" in path else "?"
        body = _get(url, token, f"{path}{sep}limit=0")
        results = body.get("results")
        if not isinstance(results, list) or body.get("next") or body.get("count") != len(results):
            # A short listing would make objects look missing.
            raise IpamError(f"NetBox {path.split('?')[0]}: listing is truncated or malformed")
        out[kind] = results
    return reduce(out)


def _slug(v):
    return v.get("slug") if isinstance(v, dict) else None


def _value(v):
    return v.get("value") if isinstance(v, dict) else v


def _id(v):
    return v.get("id") if isinstance(v, dict) else None


def _cf(o: dict, name: str):
    return (o.get("custom_fields") or {}).get(name)


def reduce(data: dict) -> dict:
    """Keep only the fields used below (what the offline snapshot stores)."""
    return {
        "vlans": [
            {
                "id": v.get("id"),
                "vid": v.get("vid"),
                "name": v.get("name"),
                "site": _slug(v.get("site")),
                "site_id": _id(v.get("site")),
                "description": v.get("description"),
                "dhcp_router": _cf(v, "dhcp_router"),
                "dhcp_dns_servers": _cf(v, "dhcp_dns_servers"),
                "dhcp_lease_time": _cf(v, "dhcp_lease_time"),
            }
            for v in data["vlans"]
        ],
        "prefixes": [
            {
                "id": p.get("id"),
                "prefix": p.get("prefix"),
                "status": _value(p.get("status")),
                "scope_type": p.get("scope_type"),
                "site": _slug(p.get("scope")) if p.get("scope_type") == "dcim.site" else None,
                "site_id": _id(p.get("scope")) if p.get("scope_type") == "dcim.site" else None,
                "vlan": (p.get("vlan") or {}).get("id"),
                "role": _slug(p.get("role")),
                "description": p.get("description"),
                "subnet_name": _cf(p, "subnet_name"),
                "purpose": _cf(p, "purpose"),
                "kea_reservations": _cf(p, "kea_reservations"),
                "moves_to": _cf(p, "moves_to"),
            }
            for p in data["prefixes"]
        ],
        "ip_ranges": [
            {
                "start_address": r.get("start_address"),
                "end_address": r.get("end_address"),
                "tags": sorted(t.get("slug") for t in r.get("tags") or []),
            }
            for r in data["ip_ranges"]
        ],
        "reserved_ips": [
            {
                "address": a.get("address"),
                "status": _value(a.get("status")),
                "description": a.get("description"),
            }
            for a in data["reserved_ips"]
        ],
    }


# --- selection (pure) -------------------------------------------------------


def _v4net(cidr) -> ipaddress.IPv4Network | None:
    try:
        n = ipaddress.ip_network(cidr)
    except (TypeError, ValueError):
        return None
    return n if n.version == 4 else None


def _host(addr) -> ipaddress.IPv4Address | None:
    try:
        a = ipaddress.ip_interface(addr).ip
    except (TypeError, ValueError):
        return None
    return a if a.version == 4 else None


def _one(found: list, what: str):
    if not found:
        raise IpamError(f"{what}: not found in NetBox")
    if len(found) > 1:
        raise IpamError(f"{what}: {len(found)} matches in NetBox, expected exactly one")
    return found[0]


def vlan(data: dict, site: str, name: str) -> dict:
    """{name, vid, cidr, router[, dhcp: {start, end}]} for VLAN `name` of `site`,
    the shape sites.yaml's `sites.<site>.vlans.<name>` had for these keys.

    cidr: the VLAN's one IPv4 prefix with no subnet_name (its own network, not a
    device-class subnet); router: the VLAN's dhcp_router, inside that network;
    dhcp: the one IP range tagged dhcp inside it, if any (none: no key)."""
    what = f"VLAN {name!r} of site {site!r}"
    if not isinstance(site, str) or not site or not isinstance(name, str) or not name:
        raise IpamError(f"{what}: site and name must be non-empty strings")
    v = _one([v for v in data["vlans"] if v["site"] == site and v["name"] == name], what)
    nets = [
        (n, p)
        for p in data["prefixes"]
        if p["vlan"] == v["id"] and not p["subnet_name"] and (n := _v4net(p["prefix"])) is not None
    ]
    net, p = _one(nets, f"{what}: its IPv4 prefix (no subnet_name)")
    if p["site"] != site:
        raise IpamError(f"{what}: its prefix {net} is scoped to {p['site'] or 'no site'}, not {site}")
    router = _host(v["dhcp_router"])
    if router is None or "/" in str(v["dhcp_router"]):
        raise IpamError(f"{what}: dhcp_router is missing or not a bare IPv4 address")
    if router not in net:
        raise IpamError(f"{what}: dhcp_router {router} is outside {net}")
    out = {"name": name, "vid": v["vid"], "cidr": str(net), "router": str(router)}
    ranges = []
    for r in data["ip_ranges"]:
        if DHCP_TAG not in r["tags"]:
            continue
        start, end = _host(r["start_address"]), _host(r["end_address"])
        if start is None or end is None:
            continue
        if start in net or end in net:
            if not (start in net and end in net and start <= end):
                raise IpamError(f"{what}: DHCP range {start}-{end} isn't inside {net}")
            ranges.append((start, end))
    if len(ranges) > 1:
        raise IpamError(f"{what}: {len(ranges)} DHCP ranges in {net}, expected at most one")
    if ranges:
        out["dhcp"] = {"start": str(ranges[0][0]), "end": str(ranges[0][1])}
    return out


def vlans(data: dict, site: str) -> list[dict]:
    """Every VLAN of `site`, as vlan(), ordered by VLAN ID."""
    names = [v["name"] for v in data["vlans"] if v["site"] == site]
    if not names:
        raise IpamError(f"site {site!r}: no VLANs in NetBox")
    if len(set(names)) != len(names):
        raise IpamError(f"site {site!r}: two VLANs share a name in NetBox")
    out = [vlan(data, site, n) for n in names]
    vids = [v["vid"] for v in out]
    if any(not isinstance(i, int) for i in vids) or len(set(vids)) != len(vids):
        raise IpamError(f"site {site!r}: VLAN IDs are missing or repeated in NetBox")
    return sorted(out, key=lambda v: v["vid"])


def reserved(data: dict, site: str, name: str) -> str:
    """The address (no prefix length) reserved for `name` in `site`'s
    LoadBalancer pools: an IP with status reserved and description exactly
    `name`, inside a prefix with role loadbalancer scoped to the site."""
    what = f"reserved address {name!r} of site {site!r}"
    if not isinstance(site, str) or not site or not isinstance(name, str) or not name:
        raise IpamError(f"{what}: site and name must be non-empty strings")
    pools = [
        n
        for p in data["prefixes"]
        if p["role"] == POOL_ROLE and p["site"] == site and (n := _v4net(p["prefix"])) is not None
    ]
    if not pools:
        raise IpamError(f"{what}: site has no prefix with role {POOL_ROLE} in NetBox")
    found = [
        a
        for ip in data["reserved_ips"]
        if ip["status"] == "reserved"
        and ip["description"] == name
        and (a := _host(ip["address"])) is not None
        and any(a in n for n in pools)
    ]
    return str(_one(found, what))


# --- sites in sites.yaml's shape (phase C3: the kea and knot roles) ---------
#
# The kea and knot filters were written against inventory/sites.yaml, so these
# give them the same structure, built from NetBox, for the keys they read:
#
#   {<vlan name>: {id, purpose, cidr, router, dhcp: {start, end},
#                  dns_servers, lease_time,
#                  subnets: {<subnet_name>: {cidr, purpose, kea_reservations}}}}
#
# A key is left out where sites.yaml had none: purpose when the description is
# empty, dhcp without a range, dns_servers and lease_time when unset, subnets
# when the VLAN has none, kea_reservations unless true. Dicts follow NetBox's
# order: VLANs by VLAN ID, subnets and pools by object ID (creation order: the
# seed created them in sites.yaml's order), sites by ID. Not given: the house's
# `ipv6`, the clusters and firewall blocks, the pools' reserved maps (the
# `reserved` query reads those); no kea or knot code reads them.


def _bare_v4(value, what: str) -> str:
    a = _host(value)
    if a is None or not isinstance(value, str) or "/" in value:
        raise IpamError(f"{what}: {value!r} is not a bare IPv4 address")
    return str(a)


def _oid(obj: dict, what: str) -> int:
    i = obj.get("id")
    if not isinstance(i, int) or isinstance(i, bool):
        raise IpamError(f"{what}: has no NetBox ID")
    return i


def _subnets(data: dict, v: dict, net: ipaddress.IPv4Network, site: str, what: str) -> dict:
    """The VLAN's device-class subnets: its IPv4 prefixes with a subnet_name."""
    out: dict = {}
    found = [p for p in data["prefixes"] if p["vlan"] == v["id"] and p["subnet_name"]]
    for p in sorted(found, key=lambda p: _oid(p, f"{what}: prefix {p['prefix']}")):
        name = p["subnet_name"]
        sw = f"{what}: subnet {name!r} ({p['prefix']})"
        sub = _v4net(p["prefix"])
        if sub is None:
            continue  # an IPv6 subnet: not part of this shape
        if not isinstance(name, str):
            raise IpamError(f"{sw}: subnet_name is not a string")
        if not sub.subnet_of(net):
            raise IpamError(f"{sw}: outside the VLAN's {net}")
        if p["site"] != site:
            raise IpamError(f"{sw}: scoped to {p['site'] or 'no site'}, not {site}")
        if name in out:
            raise IpamError(f"{sw}: two prefixes of the VLAN have this subnet_name")
        entry = {"cidr": str(sub)}
        purpose = p["purpose"]
        if purpose not in (None, ""):
            if not isinstance(purpose, str):
                raise IpamError(f"{sw}: purpose is not a string")
            entry["purpose"] = purpose
        flag = p["kea_reservations"]
        if flag is not None and not isinstance(flag, bool):
            raise IpamError(f"{sw}: kea_reservations is not a boolean")
        if flag:
            entry["kea_reservations"] = True
        out[name] = entry
    return out


def site_vlans(data: dict, site: str) -> dict:
    """{<vlan name>: {...}} for `site`, as sites.yaml's sites.<site>.vlans (above)."""
    out: dict = {}
    for v in vlans(data, site):  # validated (prefix, router, DHCP range), by VLAN ID
        what = f"VLAN {v['name']!r} of site {site!r}"
        nv = _one([x for x in data["vlans"] if x["site"] == site and x["name"] == v["name"]], what)
        entry: dict = {"id": v["vid"]}
        if nv["description"] not in (None, ""):
            if not isinstance(nv["description"], str):
                raise IpamError(f"{what}: description is not a string")
            entry["purpose"] = nv["description"]
        entry["cidr"], entry["router"] = v["cidr"], v["router"]
        if "dhcp" in v:
            entry["dhcp"] = v["dhcp"]
        dns = nv["dhcp_dns_servers"]
        if dns is not None:
            if not isinstance(dns, list) or not dns:
                raise IpamError(f"{what}: dhcp_dns_servers is not a non-empty list (clear the field to unset it)")
            entry["dns_servers"] = [_bare_v4(d, f"{what}: dhcp_dns_servers") for d in dns]
        lease = nv["dhcp_lease_time"]
        if lease is not None:
            if not isinstance(lease, int) or isinstance(lease, bool) or lease <= 0:
                raise IpamError(f"{what}: dhcp_lease_time is not a positive integer")
            entry["lease_time"] = lease
        net = ipaddress.ip_network(v["cidr"])
        subs = _subnets(data, nv, net, site, what)
        if subs:
            entry["subnets"] = subs
        out[v["name"]] = entry
    return out


def loadbalancer_pools(data: dict, site: str) -> dict:
    """{<pool name>: {cidr[, moves_to]}}: the site's prefixes with role
    loadbalancer, by object ID, named from their description (POOL_NAME_RE)."""
    out: dict = {}
    found = [p for p in data["prefixes"] if p["role"] == POOL_ROLE and p["site"] == site]
    for p in sorted(found, key=lambda p: _oid(p, f"LoadBalancer pool {p['prefix']}")):
        what = f"LoadBalancer pool {p['prefix']} of site {site!r}"
        net = _v4net(p["prefix"])
        if net is None:
            raise IpamError(f"{what}: not an IPv4 prefix")
        m = POOL_NAME_RE.fullmatch(p["description"] or "")
        name = m.group(1) if m else str(net)
        if name in out:
            raise IpamError(f"{what}: two pools of the site are named {name!r}")
        entry = {"cidr": str(net)}
        if p["moves_to"] not in (None, ""):
            target = _v4net(p["moves_to"])
            if target is None:
                raise IpamError(f"{what}: moves_to {p['moves_to']!r} is not an IPv4 prefix")
            entry["moves_to"] = str(target)
        out[name] = entry
    return out


def sites(data: dict) -> dict:
    """{<site slug>: {vlans, loadbalancer_pools}} for every site with a VLAN or
    a LoadBalancer pool (the guard's view of every site), by site ID.

    Fails on anything the guard couldn't place, rather than guard less: a VLAN
    with no site, a prefix with role loadbalancer, a subnet_name or
    kea_reservations that isn't scoped to a site, or a subnet_name or
    kea_reservations prefix on no VLAN."""
    ids: dict[str, set] = {}
    for v in data["vlans"]:
        if not v["site"]:
            raise IpamError(f"VLAN {v['name']!r} (VID {v['vid']}): has no site")
        ids.setdefault(v["site"], set()).add(v["site_id"])
    for p in data["prefixes"]:
        flagged = p["subnet_name"] or p["kea_reservations"]
        if (p["role"] == POOL_ROLE or flagged) and not p["site"]:
            raise IpamError(f"prefix {p['prefix']}: role {p['role']}, subnet_name or kea_reservations, but no site")
        if flagged and not p["vlan"]:
            raise IpamError(f"prefix {p['prefix']}: subnet_name or kea_reservations, but no VLAN")
        if p["kea_reservations"] and not p["subnet_name"]:
            raise IpamError(f"prefix {p['prefix']}: kea_reservations without a subnet_name")
        if p["role"] == POOL_ROLE:
            ids.setdefault(p["site"], set()).add(p["site_id"])
    order = []
    for slug, found in ids.items():
        if len(found) != 1 or not isinstance(next(iter(found)), int):
            raise IpamError(f"site {slug!r}: no single NetBox ID")
        order.append((next(iter(found)), slug))
    vlan_sites = {v["site"] for v in data["vlans"]}
    return {
        slug: {
            "vlans": site_vlans(data, slug) if slug in vlan_sites else {},
            "loadbalancer_pools": loadbalancer_pools(data, slug),
        }
        for _, slug in sorted(order)
    }


QUERIES = {"vlan": vlan, "vlans": vlans, "reserved": reserved, "site_vlans": site_vlans, "sites": sites}


def query(data: dict, kind: str, **kw):
    if kind not in QUERIES:
        raise IpamError(f"unknown query {kind!r} (have: {', '.join(QUERIES)})")
    try:
        return QUERIES[kind](data, **kw)
    except TypeError as e:
        raise IpamError(f"query {kind!r}: {e}") from None


# --- the offline snapshot ---------------------------------------------------


def check_listings(data) -> dict:
    if not isinstance(data, dict) or set(data) != set(LISTINGS):
        raise IpamError("malformed listings")
    for kind in LISTINGS:
        if not isinstance(data[kind], list):
            raise IpamError(f"malformed listing {kind}")
    empty = [kind for kind in LISTINGS if not data[kind]]
    if empty:
        # The plays need every listing (the BMC's DHCP range check, the reserved
        # LoadBalancer addresses), so an empty one is a failed read, not data.
        raise IpamError(f"NetBox returned no {', '.join(empty)}; refusing to use them")
    return data


def write_snapshot(path: pathlib.Path, data: dict, url: str) -> None:
    """Atomically replace `path` (mode 0600) with the listings."""
    check_listings(data)
    body = {
        "schema": SNAPSHOT_SCHEMA,
        "written": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "source": url,
        "listings": data,
    }
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".tmp-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(body, f, indent=1, sort_keys=True)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        pathlib.Path(tmp).unlink(missing_ok=True)
        raise


def _age(seconds: float) -> str:
    return f"{int(seconds // 60)} minutes old"


def read_snapshot(path: pathlib.Path, inventory_snapshot: pathlib.Path | None = None, now: float | None = None) -> dict:
    """The listings of the IPAM snapshot at path. With inventory_snapshot, refuse
    an IPAM snapshot older than it by more than MAX_IPAM_SNAPSHOT_LAG_SECONDS."""
    if inventory_snapshot is not None:
        import time

        now = time.time() if now is None else now
        try:
            inv, ipam = inventory_snapshot.stat().st_mtime, path.stat().st_mtime
        except FileNotFoundError:
            inv = ipam = None
        if inv is not None and ipam < inv - MAX_IPAM_SNAPSHOT_LAG_SECONDS:
            raise IpamError(
                f"OFFLINE: the IPAM snapshot ({_age(now - ipam)}) is older than the inventory snapshot "
                f"({_age(now - inv)}) by more than {MAX_IPAM_SNAPSHOT_LAG_SECONDS // 60} minutes "
                "(MAX_IPAM_SNAPSHOT_LAG_SECONDS); rerun task netbox:inventory-snapshot while NetBox is up"
            )
    try:
        body = json.loads(path.read_text())
    except FileNotFoundError:
        raise IpamError(
            f"OFFLINE: no NetBox IPAM snapshot at {path} (written with the inventory snapshot by "
            "task netbox:inventory-snapshot while NetBox is up)"
        ) from None
    except (OSError, ValueError) as e:
        raise IpamError(f"OFFLINE: can't read {path}: {type(e).__name__}") from None
    if not isinstance(body, dict) or body.get("schema") != SNAPSHOT_SCHEMA:
        have = body.get("schema", "none") if isinstance(body, dict) else "none"
        raise IpamError(
            f"OFFLINE: the IPAM snapshot has schema {have}, not {SNAPSHOT_SCHEMA} (written by an older version); "
            "rerun task netbox:inventory-snapshot while NetBox is up"
        )
    return check_listings(body.get("listings"))


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] != "--snapshot":
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    path = pathlib.Path(argv[1])
    try:
        url = api_endpoint()
        data = fetch(url, os.environ.get(TOKEN_ENV, ""))
        write_snapshot(path, data, url)
    except IpamError as e:
        print(f"netbox_ipam: {e}; the old snapshot is kept", file=sys.stderr)
        return 1
    print(f"IPAM snapshot written: {path.name} ({', '.join(f'{len(v)} {k}' for k, v in data.items())})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
