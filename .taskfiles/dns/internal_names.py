"""The names and servers check-internal-zone.py expects, read from NetBox.

Read-only: GETs NetBox with the view-only NETBOX_INVENTORY_TOKEN (Doppler
ansible/prd; the task wraps the script in `doppler run`). Standard library only,
so the unit tests (ansible/netbox/tests/test_internal_names.py) import it
without dnspython. Prints nothing itself.

It replaces the reads of inventory/hosts.yaml and sites.yaml (#2920, phase C1)
and builds exactly what the YAML version built:

  hosts         every device or VM (not a draft, not in status decommissioning
                or planned, not the DigitalOcean droplet) whose
                primary IP has a dns_name inside the zone: an A record at that
                address; its BMC (the device's OOB IP) is <first label>-bmc
  knot-primary  the VM's primary address, whatever its dns_name
  apex          the reserved address named envoy-external in a loadbalancer
                prefix
  nas           the IP whose description is "<nas> app address" (the seed's
                marker for an app_address) backs kopia, s3, garage-admin and
                metrics under .nas
  mini          the primary addresses of node01..node03.mini
"""

from __future__ import annotations

import ipaddress
import json
import os
import urllib.error
import urllib.parse
import urllib.request

ZONE = "rtrox.io"
DNS_SERVER_HOSTS = ("ns1", "ns2", "ns3", "ns4")  # the default secondaries
DNS_SERVER_PORT = 8053
CLOUD_SITE, CLOUD_CLUSTER = "digitalocean", "digitalocean-sfo3"
# `offline` is not skipped: avahi is offline in NetBox and the dns stack still
# writes its record (the YAML listed it).
SKIP_STATUSES = ("decommissioning", "planned")
NAS_SERVICES = ("kopia", "s3", "garage-admin", "metrics")
LISTINGS = {
    "prefixes": "ipam/prefixes/",
    "ip_addresses": "ipam/ip-addresses/",
    "devices": "dcim/devices/",
    "vms": "virtualization/virtual-machines/",
}


class NetBoxError(SystemExit):
    pass


class NetBox:
    def __init__(self, url: str, token: str):
        if not url.startswith("https://"):
            raise NetBoxError("NETBOX_URL must be https://")
        self.url = url.rstrip("/")
        scheme = "Bearer" if token.startswith("nbt_") else "Token"
        self.headers = {"Authorization": f"{scheme} {token}", "Accept": "application/json"}

    def list(self, path: str) -> list[dict]:
        url = f"{self.url}/api/{path}?{urllib.parse.urlencode({'limit': 0})}"
        req = urllib.request.Request(url, headers=self.headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                body = json.load(r)
        except urllib.error.HTTPError as e:
            raise NetBoxError(f"NetBox GET {path}: HTTP {e.code}") from None
        except urllib.error.URLError as e:
            raise NetBoxError(f"NetBox GET {path}: {type(e.reason).__name__}") from None
        results = body.get("results") or []
        if body.get("next") or body.get("count") != len(results):
            raise NetBoxError(f"{path}: listing is truncated; refusing to continue")
        return results


def connect() -> NetBox:
    token = os.environ.get("NETBOX_INVENTORY_TOKEN", "")
    if not token:
        raise NetBoxError("NETBOX_INVENTORY_TOKEN is empty: run through the task (doppler run -p ansible -c prd)")
    return NetBox(os.environ.get("NETBOX_URL", "https://netbox.rtrox.io"), token)


def fetch(nb: NetBox) -> dict[str, list[dict]]:
    return {k: nb.list(p) for k, p in LISTINGS.items()}


def _value(v):
    return v.get("value") if isinstance(v, dict) else v


def _slug(v):
    return v.get("slug") if isinstance(v, dict) else None


def _host(address: str) -> str:
    return address.split("/")[0]


def _hosts(data: dict) -> dict[str, dict]:
    """name -> device or VM, for the ones a reader may use: no draft, nothing
    decommissioning. A duplicate name is an error (a reader must not guess)."""
    out: dict[str, dict] = {}
    for o in data["devices"] + data["vms"]:
        if _slug(o.get("role")) == "discovered" or _value(o.get("status")) in SKIP_STATUSES:
            continue
        # The ZTNet droplet (cloud scaffolding, public address) is not an inventory host.
        if _slug(o.get("site")) == CLOUD_SITE or (o.get("cluster") or {}).get("name") == CLOUD_CLUSTER:
            continue
        if o["name"] in out:
            raise NetBoxError(f"more than one device or VM is named {o['name']}")
        out[o["name"]] = o
    return out


def _by_id(data: dict) -> dict[int, dict]:
    return {a["id"]: a for a in data["ip_addresses"]}


def _primary(o: dict, ips: dict) -> dict | None:
    ref = o.get("primary_ip4")
    return ips.get(ref["id"]) if ref else None


def default_servers(data: dict) -> list[str]:
    """host:port of ns1..ns4's primary addresses, in that order."""
    hosts, ips = _hosts(data), _by_id(data)
    out = []
    for n in DNS_SERVER_HOSTS:
        h = hosts.get(f"{n}.{ZONE}")
        p = _primary(h, ips) if h else None
        if not p:
            raise NetBoxError(f"{n}.{ZONE} has no primary IPv4 in NetBox")
        out.append(f"{_host(p['address'])}:{DNS_SERVER_PORT}")
    return out


def expected_names(data: dict) -> dict[str, set[str]]:
    """{name: set(addresses)} the Terraform stacks write into Knot. Mirrors
    dns/internal_zone.tf, truenas/internal_records.tf and
    clusters/mini/internal_records.tf."""
    hosts, ips = _hosts(data), _by_id(data)
    want: dict[str, set[str]] = {}
    for o in hosts.values():
        p = _primary(o, ips)
        n = (p or {}).get("dns_name")
        if not (p and n and n.endswith("." + ZONE)):
            continue
        want.setdefault(n, set()).add(_host(p["address"]))
        oob = ips.get((o.get("oob_ip") or {}).get("id"))
        if n != ZONE and oob:
            want.setdefault(f"{n.split('.')[0]}-bmc.{ZONE}", set()).add(_host(oob["address"]))

    def addr(name: str) -> str:
        p = _primary(hosts[name], ips) if name in hosts else None
        if not p:
            raise NetBoxError(f"{name} has no primary IPv4 in NetBox")
        return _host(p["address"])

    want.setdefault(f"knot-primary.{ZONE}", set()).add(addr(f"knot-primary.{ZONE}"))

    # The apex: the reserved envoy-external address inside a loadbalancer pool.
    pools = [ipaddress.ip_network(p["prefix"]) for p in data["prefixes"] if _slug(p.get("role")) == "loadbalancer"]
    apex = [
        _host(a["address"]) for a in data["ip_addresses"]
        if a.get("description") == "envoy-external" and _value(a.get("status")) == "reserved"
        and any(ipaddress.ip_address(_host(a["address"])) in net for net in pools)
    ]
    if len(apex) != 1:
        raise NetBoxError(f"expected one reserved envoy-external address in a loadbalancer pool, found {len(apex)}")
    want[ZONE] = {apex[0]}

    nas = f"nas.{ZONE}"
    marker = f"{nas} app address"
    app = [
        _host(a["address"]) for a in data["ip_addresses"]
        if a.get("description") == marker and ((a.get("assigned_object") or {}).get("device") or {}).get("name") == nas
    ]
    if len(app) != 1:
        raise NetBoxError(f"expected one IP described {marker!r} on {nas}, found {len(app)}")
    for n in NAS_SERVICES:
        want[f"{n}.nas.{ZONE}"] = {app[0]}

    want[f"mini.{ZONE}"] = {addr(f"node0{i}.mini.{ZONE}") for i in (1, 2, 3)}
    return want
