#!/usr/bin/env python3
"""Fill interface MACs in NetBox from a MikroTik DHCP lease export.

Usage: import_macs.py FILE [--apply]

FILE is `/ip dhcp-server lease export terse` output (one lease per line) with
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
MAC_ANY = re.compile(
    r"([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}|([0-9A-Fa-f]{4}\.){2}[0-9A-Fa-f]{4}|\b[0-9A-Fa-f]{12}\b"
)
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


def safe_label(comment: str) -> str:
    """A comment fit to print: MAC-like text masked."""
    return MAC_ANY.sub("<mac>", comment) or "-"


def logical_lines(text: str) -> list[str]:
    """Join RouterOS continuation lines (a trailing backslash) into one."""
    out, buf = [], ""
    for raw in text.splitlines():
        line = raw.rstrip()
        if line.endswith("\\"):
            buf += line[:-1].strip() + " "
            continue
        out.append((buf + line.strip()).strip())
        buf = ""
    if buf.strip():
        out.append(buf.strip())
    return out


def parse(text: str) -> tuple[list[dict], int, int]:
    """(leases, disabled, unparsed): leases with a valid address and MAC, MACs
    normalised to upper-case colons; disabled leases skipped; `unparsed`
    counts lines that look like a lease but yielded none (no content shown)."""
    leases, disabled, unparsed = [], 0, 0
    for line in logical_lines(text):
        if not line or line.startswith("#"):
            continue
        looks_like_lease = " address=" in f" {line}" or "mac-address=" in line
        fields = {k: v.strip('"') for k, v in FIELD_RE.findall(line)}
        if fields.get("disabled") in ("yes", "true") :
            disabled += 1
            continue
        addr, mac = fields.get("address"), fields.get("mac-address")
        if not addr or not mac or not MAC_RE.match(mac):
            unparsed += looks_like_lease
            continue
        try:
            ipaddress.ip_address(addr)
        except ValueError:
            unparsed += 1
            continue
        leases.append(
            {"address": addr, "mac": mac.replace("-", ":").upper(), "comment": fields.get("comment", "")}
        )
    return leases, disabled, unparsed


def main(argv: list[str]) -> int:
    args = [a for a in argv if not a.startswith("--")]
    apply = "--apply" in argv
    if len(args) != 1:
        print(__doc__.strip().splitlines()[2], file=sys.stderr)
        return 2
    token = os.environ.get("NETBOX_WRITE_TOKEN") or os.environ.get("NETBOX_TOKEN")
    if not token:
        print("no NetBox token in the environment (run through task netbox:import-macs)", file=sys.stderr)
        return 2
    url = os.environ.get("NETBOX_URL", "https://netbox.rtrox.io")
    if not url.startswith("https://"):
        print("NETBOX_URL must be https://", file=sys.stderr)
        return 2
    with open(args[0], encoding="utf-8") as f:
        leases, disabled, unparsed = parse(f.read())
    if unparsed:
        print(
            f"{unparsed} line(s) look like leases but couldn't be parsed; "
            "use `/ip dhcp-server lease export terse` and retry",
            file=sys.stderr,
        )
        return 1
    nb = NetBox(url, token)

    if apply and not nb.list("extras/tags/", slug=TAG):
        nb.post("extras/tags/", {"name": TAG, "slug": TAG, "description": "MAC imported from a router lease export"})

    known_macs = {
        m["mac_address"].upper(): (m.get("assigned_object_type"), m.get("assigned_object_id"), m["id"])
        for m in nb.list("dcim/mac-addresses/")
    }
    counts = {
        "set": 0, "already-set": 0, "no-ip": 0, "unassigned-ip": 0,
        "mac-exists": 0, "ambiguous": 0, "conflict": 0, "primary-fixed": 0,
    }

    # Pass 1: resolve each lease to an interface without writing anything.
    resolved = []
    for lease in leases:
        addr = lease["address"]
        label = safe_label(lease["comment"])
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
    by_mac: dict[str, set[tuple]] = {}
    for lease, otype, oid in resolved:
        by_iface.setdefault((otype, oid), set()).add(lease["mac"])
        by_mac.setdefault(lease["mac"], set()).add((otype, oid))
    seen: set[str] = set()
    for lease, otype, oid in resolved:
        addr = lease["address"]
        path = "dcim/interfaces/" if otype == "dcim.interface" else "virtualization/interfaces/"
        if len(by_iface[(otype, oid)]) > 1 or len(by_mac[lease["mac"]]) > 1:
            counts["conflict"] += 1
            iface = nb.get(f"{path}{oid}/")
            parent = (iface.get("device") or iface.get("virtual_machine") or {}).get("name", "?")
            print(
                f"skip {parent} {iface.get('name')} ({addr}): conflicting leases "
                "(several MACs for this interface, or this MAC on several); set it by hand"
            )
            continue
        iface = nb.get(f"{path}{oid}/")
        parent = (iface.get("device") or iface.get("virtual_machine") or {}).get("name", "?")
        name = f"{parent} {iface.get('name')}"
        if iface.get("primary_mac_address"):
            counts["already-set"] += 1
            print(f"keep {name} ({addr}): primary MAC already set")
            continue
        known = known_macs.get(lease["mac"])
        if known and (known[0], known[1]) == (otype, oid):
            # Already on this interface but not primary (e.g. a run that died
            # between the POST and the PATCH): making it primary isn't a move.
            counts["primary-fixed"] += 1
            if apply:
                nb.patch(f"{path}{oid}/", {"primary_mac_address": known[2]})
                print(f"made primary {name} ({addr}): MAC was already on it")
            else:
                print(f"would make primary {name} ({addr}): MAC is already on it")
            continue
        if known or lease["mac"] in seen:
            counts["mac-exists"] += 1
            print(f"skip {name} ({addr}): that MAC is already in NetBox elsewhere, not moving it")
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
