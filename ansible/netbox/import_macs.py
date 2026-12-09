#!/usr/bin/env python3
"""Fill interface MACs in NetBox from a MikroTik DHCP lease export.

Usage: import_macs.py FILE [--apply]

FILE is `/ip dhcp-server lease export` (or `print detail`) output: lines with
`address=<ip>` and `mac-address=<mac>`. The file stays local: never commit,
paste or print its contents.

For each lease, find the NetBox IP address with that host address, take the
interface it's assigned to (device or VM), and, only if that interface has no
primary MAC yet and the MAC isn't already in NetBox, create the MACAddress on
the interface and make it the primary. Nothing is ever replaced, moved or
deleted. Without --apply it only reports what it would do.

Output is names, IPs and counts only, never a MAC. Reads NETBOX_TOKEN or
NETBOX_WRITE_TOKEN from the environment; NETBOX_URL defaults to
https://netbox.rtrox.io.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

MAC_RE = re.compile(r"^([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}$")
FIELD_RE = re.compile(r'(\S+?)=("(?:[^"\\]|\\.)*"|\S+)')
TAG = "mac-import"


class NetBox:
    def __init__(self, url: str, token: str):
        self.url = url.rstrip("/")
        self.headers = {
            "Authorization": f"Token {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    def _req(self, method: str, path: str, body: dict | None = None) -> dict:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(
            f"{self.url}/api/{path}", data=data, method=method, headers=self.headers
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r) if r.status != 204 else {}
        except urllib.error.HTTPError as e:
            # The body can echo submitted fields (a MAC); print only the status.
            raise SystemExit(f"NetBox {method} {path.split('?')[0]}: HTTP {e.code}") from None

    def get(self, path: str, **params) -> dict:
        return self._req("GET", f"{path}?{urllib.parse.urlencode(params)}" if params else path)

    def list(self, path: str, **params) -> list[dict]:
        body = self.get(path, limit=0, **params)
        results = body.get("results") or []
        if body.get("next") or body.get("count") != len(results):
            raise SystemExit(f"{path}: listing is truncated; refusing to continue")
        return results

    def post(self, path: str, body: dict) -> dict:
        return self._req("POST", path, body)

    def patch(self, path: str, body: dict) -> dict:
        return self._req("PATCH", path, body)


def parse(text: str) -> list[dict]:
    """Leases with a valid address and MAC; MACs normalised to upper-case colons."""
    leases = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        fields = {k: v.strip('"') for k, v in FIELD_RE.findall(line)}
        addr, mac = fields.get("address"), fields.get("mac-address")
        if not addr or not mac or not MAC_RE.match(mac):
            continue
        try:
            ipaddress.ip_address(addr)
        except ValueError:
            continue
        leases.append(
            {"address": addr, "mac": mac.replace("-", ":").upper(), "comment": fields.get("comment", "")}
        )
    return leases


def main(argv: list[str]) -> int:
    args = [a for a in argv if not a.startswith("--")]
    apply = "--apply" in argv
    if len(args) != 1:
        print(__doc__.strip().splitlines()[2], file=sys.stderr)
        return 2
    token = os.environ.get("NETBOX_TOKEN") or os.environ.get("NETBOX_WRITE_TOKEN")
    if not token:
        print("no NetBox token in the environment (run through task netbox:import-macs)", file=sys.stderr)
        return 2
    with open(args[0], encoding="utf-8") as f:
        leases = parse(f.read())
    nb = NetBox(os.environ.get("NETBOX_URL", "https://netbox.rtrox.io"), token)

    if apply and not nb.list("extras/tags/", slug=TAG):
        nb.post("extras/tags/", {"name": TAG, "slug": TAG, "description": "MAC imported from a router lease export"})

    known_macs = {m["mac_address"].upper() for m in nb.list("dcim/mac-addresses/")}
    counts = {
        "set": 0, "already-set": 0, "no-ip": 0, "unassigned-ip": 0,
        "mac-exists": 0, "ambiguous": 0, "conflict": 0,
    }

    # Pass 1: resolve each lease to an interface without writing anything.
    resolved = []
    for lease in leases:
        addr = lease["address"]
        label = lease["comment"] or "-"
        ips = nb.list("ipam/ip-addresses/", address=addr)
        if not ips:
            counts["no-ip"] += 1
            print(f"not in NetBox: {addr} ({label})")
            continue
        if len(ips) > 1:
            counts["ambiguous"] += 1
            print(f"skip {addr}: {len(ips)} IP objects with that address")
            continue
        ip = ips[0]
        otype, oid = ip.get("assigned_object_type"), ip.get("assigned_object_id")
        if otype not in ("dcim.interface", "virtualization.vminterface") or not oid:
            counts["unassigned-ip"] += 1
            print(f"skip {addr}: IP not assigned to an interface")
            continue
        resolved.append((lease, otype, oid))

    # Two leases (with different MACs) on one interface, e.g. a stale lease for
    # an alias address: the right MAC can't be told apart, so skip them all.
    by_iface: dict[tuple, set[str]] = {}
    for lease, otype, oid in resolved:
        by_iface.setdefault((otype, oid), set()).add(lease["mac"])
    seen: set[str] = set()
    for lease, otype, oid in resolved:
        addr = lease["address"]
        path = "dcim/interfaces/" if otype == "dcim.interface" else "virtualization/interfaces/"
        if len(by_iface[(otype, oid)]) > 1:
            counts["conflict"] += 1
            iface = nb.get(f"{path}{oid}/")
            parent = (iface.get("device") or iface.get("virtual_machine") or {}).get("name", "?")
            print(
                f"skip {parent} {iface.get('name')} ({addr}): leases with different MACs "
                "point at this interface; set it by hand"
            )
            continue
        iface = nb.get(f"{path}{oid}/")
        parent = (iface.get("device") or iface.get("virtual_machine") or {}).get("name", "?")
        name = f"{parent} {iface.get('name')}"
        if iface.get("primary_mac_address"):
            counts["already-set"] += 1
            print(f"keep {name} ({addr}): primary MAC already set")
            continue
        if lease["mac"] in known_macs or lease["mac"] in seen:
            counts["mac-exists"] += 1
            print(f"skip {name} ({addr}): that MAC is already in NetBox, not moving it")
            continue
        seen.add(lease["mac"])
        counts["set"] += 1
        if not apply:
            print(f"would set {name} ({addr})")
            continue
        mac = nb.post(
            "dcim/mac-addresses/",
            {
                "mac_address": lease["mac"],
                "assigned_object_type": otype,
                "assigned_object_id": oid,
                "tags": [{"slug": TAG}],
            },
        )
        nb.patch(f"{path}{oid}/", {"primary_mac_address": mac["id"]})
        print(f"set {name} ({addr})")

    verb = "applied" if apply else "preview"
    print(f"{verb}: {len(leases)} leases; " + ", ".join(f"{k} {v}" for k, v in counts.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
