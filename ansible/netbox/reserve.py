#!/usr/bin/env python3
"""Reserve a DHCP address for one NetBox device (what the owner did by hand).

Usage: reserve.py DEVICE CLASS [--ip ADDR] [--interface NAME] [--replace] [--apply]

For an active device, in the device-class subnet CLASS (a NetBox prefix with the custom field
`kea_reservations` true, named by its `subnet_name`, e.g. `streaming`):

  1. adds an IP on the device's interface (the one with a primary MAC): status
     active, tag dhcp-reservation, the VLAN's prefix length (172.22.13.11/16);
  2. sets it as the device's primary IPv4;
  3. deletes the device's stale `dhcp`-status IPs (old router leases).

Without --apply it prints exactly that and writes nothing. It refuses, before
writing, what the Kea role would refuse (ansible/roles/kea: a planned or
inactive device, a VM, an interface with no valid primary MAC, an address
outside the reservation subnets) and what the guard protects (a host tagged
ansible-managed, a host in kea_guard_roles or kea_guard_hosts; the Kea apply
re-checks the rest from the inventory). The address must be free in NetBox at
any prefix length. Auto-pick: the lowest free host address from .11 upward
(.1-.10 stay free). A device with a reservation already is refused unless
--replace, which deletes the old one after the new one is primary.

Output is device, interface and address names and statuses, never a MAC.
Environment: NETBOX_RESERVE_TOKEN, NETBOX_URL (default https://netbox.rtrox.io).
The class prefixes come from NetBox; the Kea role's defaults are read with PyYAML (the task
runs this through uv); the rest is the standard library.
"""

from __future__ import annotations

import argparse
import importlib.util
import ipaddress
import json
import os
import pathlib
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]
KEA_DEFAULTS = ROOT / "ansible" / "roles" / "kea" / "defaults" / "main.yaml"
KEA_FILTER = ROOT / "ansible" / "roles" / "kea" / "filter_plugins" / "kea.py"

TAG = "dhcp-reservation"
MANAGED_TAG = "ansible-managed"
FIRST_HOST = 11  # .1-.10 stay free
NEXT_STEP = (
    "Kea picks a written reservation up on its own (NetBox's webhook, plus an hourly drift check): no Kea "
    "apply needed. Check on a Pi with `sudo journalctl -u kea-reservation-sync -n 5`."
)


class NetBoxError(SystemExit):
    """A NetBox call failed; http is True when NetBox answered with an error status
    (so the write was refused), False for a network failure (outcome unknown)."""

    def __init__(self, msg, http):
        super().__init__(msg)
        self.http = http


class Refuse(Exception):
    """A check failed: nothing was written."""


def _kea_filter():
    spec = importlib.util.spec_from_file_location("kea_filter", KEA_FILTER)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


# --- pure logic ---------------------------------------------------------


def _cf(prefix: dict, name: str):
    return (prefix.get("custom_fields") or {}).get(name)


def reservation_classes(prefixes: list) -> dict:
    """{class name: (subnet, VLAN prefix length)} for every NetBox prefix whose
    kea_reservations custom field is true; the class is its subnet_name, taken
    exactly (a `cf_subnet_name=` filter is a partial match, so nothing filters
    server-side). NetBox addresses carry the VLAN's length: that of the most
    specific wider prefix on the same VLAN with no subnet_name (the VLAN's own)."""
    nets = [(ipaddress.ip_network(p["prefix"]), p) for p in prefixes]
    out: dict = {}
    for net, p in nets:
        if _cf(p, "kea_reservations") is not True:
            continue
        cname = _cf(p, "subnet_name")
        if not cname or not isinstance(cname, str):
            raise Refuse(f"prefix {net} has kea_reservations but no subnet_name in NetBox")
        if cname in out:
            raise Refuse(f"class {cname} is flagged on more than one prefix in NetBox")
        vlan = (p.get("vlan") or {}).get("id")
        parents = [
            n for n, q in nets
            if vlan and (q.get("vlan") or {}).get("id") == vlan and not _cf(q, "subnet_name")
            and n.version == net.version and n.prefixlen < net.prefixlen and net.subnet_of(n)
        ]
        if not parents:
            raise Refuse(f"prefix {net} (class {cname}) has no VLAN prefix in NetBox to take the address length from")
        out[cname] = (net, max(parents, key=lambda n: n.prefixlen).prefixlen)
    return out


def check_class(classes: dict, name: str):
    if name not in classes:
        raise Refuse(f"unknown class {name}: kea_reservations subnets are {', '.join(sorted(classes))}")
    return classes[name]


def check_explicit_ip(ip: str, network: ipaddress.IPv4Network) -> ipaddress.IPv4Address:
    try:
        addr = ipaddress.ip_interface(ip).ip
    except ValueError:
        raise Refuse(f"{ip} is not an IP address") from None
    if addr.version != 4 or addr not in network:
        raise Refuse(f"{addr} is not inside {network} (the class's subnet)")
    if addr == network.network_address or addr == network.broadcast_address:
        raise Refuse(f"{addr} is the network or broadcast address of {network}")
    return addr


def pick_address(network: ipaddress.IPv4Network, taken) -> ipaddress.IPv4Address:
    """The lowest free host address from .11 of the subnet upward."""
    taken = set(taken)
    first = network.network_address + FIRST_HOST
    cand = first
    while cand < network.broadcast_address:
        if cand not in taken:
            return cand
        cand += 1
    raise Refuse(f"no free address from {first} upward in {network}")


def addr_of(ip_obj: dict) -> ipaddress.IPv4Address:
    return ipaddress.ip_interface(ip_obj["address"]).ip


def _status(obj: dict) -> str:
    s = obj.get("status")
    return (s.get("value") if isinstance(s, dict) else s) or ""


def _tags(obj: dict) -> set:
    return {t.get("slug") for t in obj.get("tags") or []}


def check_device(device: dict, guard_roles, guard_hosts) -> None:
    name = device.get("name") or "?"
    if _status(device) != "active":
        raise Refuse(f"{name} is {_status(device) or 'unknown'}, not active (a planned draft is promoted by hand first)")
    if MANAGED_TAG in _tags(device):
        raise Refuse(f"{name} is tagged {MANAGED_TAG}: a core host never gets a DHCP reservation")
    role = (device.get("role") or {}).get("slug")
    if role in guard_roles:
        raise Refuse(f"{name} has role {role}, which the Kea guard protects")
    if name in guard_hosts:
        raise Refuse(f"{name} is a host the Kea guard names")
    if role != "unmanaged":
        raise Refuse(f"{name} has role {role or 'none'}: only unmanaged devices get reservations; the token can't change others")


def pick_interface(interfaces: list, wanted: str | None) -> dict:
    """The interface with the primary MAC; INTERFACE picks one of several."""
    def has_mac(i):
        return bool(((i.get("primary_mac_address") or {}).get("mac_address")))
    if wanted:
        match = [i for i in interfaces if i.get("name") == wanted]
        if not match:
            raise Refuse(f"no interface named {wanted} (have: {', '.join(i.get('name', '?') for i in interfaces) or 'none'})")
        if not has_mac(match[0]):
            raise Refuse(f"interface {wanted} has no primary MAC")
        return match[0]
    withmac = [i for i in interfaces if has_mac(i)]
    if not withmac:
        raise Refuse("no interface has a primary MAC (set it in NetBox first)")
    if len(withmac) > 1:
        raise Refuse(f"more than one interface has a primary MAC ({', '.join(i['name'] for i in withmac)}): pass INTERFACE=<name>")
    return withmac[0]


def check_not_static(device, device_ips, flagged):
    """Refuse a device with any IP that is not a `dhcp` lease or a
    dhcp-reservation address inside a reservation subnet: that is a static or
    core host (mini's nodes, switches, the backup host), whatever its tags."""
    for i in device_ips:
        if _status(i) == "dhcp":
            continue
        if TAG in _tags(i):
            if any(addr_of(i) in n for n in flagged):
                continue
            raise Refuse(f"{device['name']} has an old reservation outside the reservation subnets ({i['address']}); "
                         "delete it in NetBox first")
        raise Refuse(f"{device['name']} is a static/core host ({i['address']}): never gets a reservation; "
                     "delete an old reservation outside the reservation subnets by hand first")


def plan(device, interface, device_ips, network_ips, network, vlan_len, ip, replace, guard_roles, guard_hosts,
         guard_cluster="pve", flagged=None):
    """The writes to make, or Refuse. device_ips: every IP on the device's
    interfaces; network_ips: every IP NetBox holds inside the class subnet."""
    check_device(device, guard_roles, guard_hosts)
    check_not_static(device, device_ips, flagged or [network])
    old = [i for i in device_ips if TAG in _tags(i)]
    if old and not replace:
        raise Refuse(f"{device['name']} is already reserved ({', '.join(str(addr_of(i)) for i in old)}); REPLACE=true retires it")
    taken = {addr_of(i) for i in network_ips if addr_of(i) in network}
    if ip:
        addr = check_explicit_ip(ip, network)
        if addr in taken:
            raise Refuse(f"{addr} is already in NetBox")
    else:
        addr = pick_address(network, taken)
    new = {
        "address": f"{addr}/{vlan_len}", "status": "active", "tags": [{"slug": TAG}],
        "assigned_object_type": "dcim.interface", "assigned_object_id": interface["id"],
    }
    # The Kea role's own join: it refuses what the apply would.
    probe = {**new, "status": {"value": "active"}}
    j = _kea_filter().kea_netbox_reservations([probe], [interface], [], [device], [], guard_cluster)
    if j["problems"]:
        raise Refuse("; ".join(j["problems"]))
    retire = [i for i in old]
    stale = [i for i in device_ips if _status(i) == "dhcp" and i not in old]
    return {"new": new, "address": addr, "interface": interface["name"], "retire": retire, "stale": stale}


def describe(device: dict, p: dict, apply: bool) -> list[str]:
    verb = "" if apply else "would "
    out = [f"device {device['name']} (active), interface {p['interface']}"]
    out.append(f"{verb}add {p['new']['address']} status active, tag {TAG}")
    cur = (device.get("primary_ip4") or {}).get("address")
    out.append(f"{verb}set primary IPv4 {p['new']['address']} (now {cur or 'none'})")
    for i in p["retire"]:
        out.append(f"{verb}delete old reservation {i['address']}")
    for i in p["stale"]:
        out.append(f"{verb}delete stale dhcp address {i['address']}")
    if not p["retire"] and not p["stale"]:
        out.append("no stale dhcp addresses to delete")
    return out


# --- NetBox I/O ----------------------------------------------------------


class NetBox:
    def __init__(self, url: str, token: str):
        self.url = url.rstrip("/")
        scheme = "Bearer" if token.startswith("nbt_") else "Token"
        self.headers = {"Authorization": f"{scheme} {token}", "Accept": "application/json", "Content-Type": "application/json"}

    def _req(self, method: str, path: str, body: dict | None = None) -> dict:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(f"{self.url}/api/{path}", data=data, method=method, headers=self.headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r) if r.status != 204 else {}
        except urllib.error.HTTPError as e:
            # A response can echo submitted fields; print only the status.
            raise NetBoxError(f"NetBox {method} {path.split('?')[0]}: HTTP {e.code}", True) from None
        except urllib.error.URLError as e:
            raise NetBoxError(f"NetBox {method} {path.split('?')[0]}: {type(e.reason).__name__}", False) from None

    def list(self, path: str, **params) -> list[dict]:
        body = self._req("GET", f"{path}?{urllib.parse.urlencode({'limit': 0, **params})}")
        results = body.get("results") or []
        if body.get("next") or body.get("count") != len(results):
            raise SystemExit(f"{path}: listing is truncated; refusing to continue")
        return results


def load_yaml(path: pathlib.Path):
    try:
        import yaml
    except ImportError:
        raise SystemExit("PyYAML is missing: run through `task netbox:reserve`") from None
    return yaml.safe_load(path.read_text())


def run(args, nb: NetBox, prefixes: list, kea_defaults: dict, out=print) -> int:
    try:
        classes = reservation_classes(prefixes)
        network, vlan_len = check_class(classes, args.klass)
        found = nb.list("dcim/devices/", name=args.device)
        if not found:
            if nb.list("virtualization/virtual-machines/", name=args.device):
                raise Refuse(f"{args.device} is a VM: VMs are out of scope (their addresses come from Terraform)")
            raise Refuse(f"no device named {args.device} in NetBox")
        if len(found) > 1:
            raise Refuse(f"more than one device is named {args.device}")
        device = found[0]
        interfaces = nb.list("dcim/interfaces/", device_id=device["id"])
        interface = pick_interface(interfaces, args.interface)
        device_ips = nb.list("ipam/ip-addresses/", device_id=device["id"])
        network_ips = nb.list("ipam/ip-addresses/", parent=str(network))
        p = plan(device, interface, device_ips, network_ips, network, vlan_len, args.ip, args.replace,
                 set(kea_defaults.get("kea_guard_roles") or []), set(kea_defaults.get("kea_guard_hosts") or []),
                 flagged=[n for n, _ in classes.values()])
    except Refuse as e:
        out(f"refused: {e}")
        return 1
    for line in describe(device, p, args.apply):
        out(line)
    if not args.apply:
        out("preview only: APPLY=true writes it")
        return 0
    created = nb._req("POST", "ipam/ip-addresses/", p["new"])
    new_addr = p["new"]["address"]
    try:
        nb._req("PATCH", f"dcim/devices/{device['id']}/", {"primary_ip4": created["id"]})
    except SystemExit as e:
        out(f"failed setting the primary IPv4 of {device['name']} ({e})")
        if not getattr(e, "http", True):
            # No answer: the PATCH may have landed. Look before deleting.
            try:
                now = nb._req("GET", f"dcim/devices/{device['id']}/")
            except SystemExit:
                now = None
            if now is None:
                out(f"can't tell: check {device['name']}'s primary IPv4 in NetBox; {new_addr} was added and is left in place")
                return 1
            if ((now.get("primary_ip4") or {}).get("id")) == created["id"]:
                out(f"warning: the primary IPv4 of {device['name']} is already {new_addr}, so it is kept; "
                    "the stale addresses were not deleted: rerun with REPLACE=true or delete them by hand")
                out(NEXT_STEP)
                return 0
        try:
            nb._req("DELETE", f"ipam/ip-addresses/{created['id']}/")
            out(f"rolled back: {new_addr} deleted; check {device['name']}'s primary IPv4 in NetBox")
        except SystemExit as e2:
            out(f"rollback failed ({e2}): delete {new_addr} by hand in NetBox (it is on {device['name']}, tagged {TAG})")
        return 1
    gone = []
    for i in p["retire"] + p["stale"]:
        try:
            nb._req("DELETE", f"ipam/ip-addresses/{i['id']}/")
            gone.append(i["address"])
        except SystemExit as e:
            out(f"failed deleting {i['address']} on {device['name']} ({e})")
            out(f"written: added {new_addr} and made it {device['name']}'s primary IPv4"
                + (f"; deleted {', '.join(gone)}" if gone else ""))
            left = [x["address"] for x in p["retire"] + p["stale"] if x["address"] not in gone]
            out(f"to recover: delete {', '.join(left)} by hand in NetBox, or fix the cause and rerun (a rerun says already reserved: use REPLACE=true)")
            return 1
    out("done")
    out(NEXT_STEP)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("device")
    ap.add_argument("klass", metavar="class")
    ap.add_argument("--ip")
    ap.add_argument("--interface")
    ap.add_argument("--replace", action="store_true")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)
    token = os.environ.get("NETBOX_RESERVE_TOKEN", "")
    if not token:
        raise SystemExit("NETBOX_RESERVE_TOKEN is empty: run through task netbox:reserve")
    nb = NetBox(os.environ.get("NETBOX_URL", "https://netbox.rtrox.io"), token)
    rc = run(args, nb, nb.list("ipam/prefixes/"), load_yaml(KEA_DEFAULTS))
    if rc == 0 and not args.apply:
        print(NEXT_STEP)
    return rc


if __name__ == "__main__":
    sys.exit(main())
