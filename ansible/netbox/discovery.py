#!/usr/bin/env python3
"""NetBox discovery, phase A (issue #2573): draft devices for hosts the network
sees but NetBox doesn't know.

Usage: discovery.py [--check] [--router HOST ...]

Sources: RouterOS DHCP leases and ARP (read-only REST); Kea leases later (stub).
For each sighting (MAC + IPv4):

  * the MAC is already on any device or VM interface in NetBox: only the
    custom field `discovered_last_seen` of that device or VM is updated
    (never on one tagged `discovery-ignore`: skipped);
  * the MAC is unknown but the IP is already in NetBox: skipped (probably a
    seeded device with no MAC yet: `task netbox:import-macs` fills it);
  * both unknown and the IP is inside a prefix NetBox knows: a draft device is
    created: status `planned`, tag `discovered`, role `discovered`, type
    `generic`, the site of the most specific prefix, one interface with the MAC
    and the IP, named after the DHCP hostname (or `disc-<ip>`);
  * anything else is skipped.

Promotion is the owner's edit in place; nothing here changes name, role,
status, site, type or tags afterwards, and nothing is ever deleted. One writer
per field (docs/NETBOX.md). --check plans without writing. Output is counts and
device names, never a MAC, an IP or a token.

Environment: NETBOX_DISCOVERY_TOKEN, NETBOX_URL (default
https://netbox.rtrox.io), ROUTEROS_NETBOX_RO (password of the read-only
`netbox-ro` user), ROUTEROS_HOSTS (comma list; default: the apartment router),
ROUTEROS_TLS_FINGERPRINT (SHA-256 of the routers' self-signed certificate; if
unset the certificate must verify against the system CAs: it fails closed).
"""

from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import re
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from dataclasses import dataclass

DEFAULT_ROUTERS = "172.20.254.1"  # the apartment RB5009 (inventory/sites.yaml, management router)
ROUTEROS_USER = "netbox-ro"
ROLE_SLUG = "discovered"
TYPE_SLUG = "generic"
TAG_NEW = "discovered"
TAG_IGNORE = "discovery-ignore"
CF = "discovered_last_seen"
IFACE_NAME = "eth0"
NAME_MAX = 64

MAC_RE = re.compile(r"^([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}$")
MAC_ANY = re.compile(
    r"([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}|([0-9A-Fa-f]{4}\.){2}[0-9A-Fa-f]{4}|\b[0-9A-Fa-f]{12}\b"
)


def norm_mac(mac) -> str:
    return str(mac or "").strip().upper().replace("-", ":")


def safe_label(text: str) -> str:
    """Text fit to print: MAC-like runs masked."""
    return MAC_ANY.sub("<mac>", str(text)) or "-"


# ---------------------------------------------------------------- sightings


@dataclass
class Sighting:
    mac: str  # normalised, upper-case colons
    ip: str
    hostname: str
    source: str


class Source:
    """A place that knows which MAC holds which address."""

    name = "source"

    def sightings(self) -> list[Sighting]:  # pragma: no cover - interface
        raise NotImplementedError


class KeaLeases(Source):
    """TODO(#2670): Kea is passive and holds no leases yet. Read its lease
    database (or the control socket's lease4-get-all) here once it serves a VLAN."""

    name = "kea"

    def sightings(self) -> list[Sighting]:
        return []


class _Conn(http.client.HTTPSConnection):
    """HTTPS that either verifies normally or pins the peer certificate's
    SHA-256 (a self-signed RouterOS certificate). Never an unchecked connection."""

    def __init__(self, host: str, fingerprint: str, timeout: float):
        ctx = ssl.create_default_context()
        if fingerprint:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE  # replaced by the pin check in connect()
        super().__init__(host, context=ctx, timeout=timeout)
        self._fp = fingerprint

    def connect(self):
        super().connect()
        if self._fp:
            got = hashlib.sha256(self.sock.getpeercert(binary_form=True)).hexdigest()
            if not hmac.compare_digest(got, self._fp):
                self.close()
                raise ssl.SSLError("certificate fingerprint does not match the pin")


def norm_fingerprint(fp: str) -> str:
    out = re.sub(r"[^0-9a-fA-F]", "", fp or "").lower()
    if fp and len(out) != 64:
        raise SystemExit("ROUTEROS_TLS_FINGERPRINT must be a SHA-256 (64 hex digits)")
    return out


class RouterOS(Source):
    def __init__(self, host: str, password: str, fingerprint: str = "", timeout: float = 20):
        self.host, self.fingerprint, self.timeout = host, norm_fingerprint(fingerprint), timeout
        self._auth = "Basic " + base64.b64encode(f"{ROUTEROS_USER}:{password}".encode()).decode()
        self.name = f"routeros {host}"

    def get(self, path: str) -> list[dict]:
        conn = _Conn(self.host, self.fingerprint, self.timeout)
        try:
            conn.request("GET", f"/rest/{path}", headers={"Authorization": self._auth, "Accept": "application/json"})
            resp = conn.getresponse()
            body = resp.read()
            if resp.status != 200:
                raise RuntimeError(f"HTTP {resp.status}")
            data = json.loads(body)
        finally:
            conn.close()
        if not isinstance(data, list):
            raise RuntimeError("unexpected response shape")
        return data

    def sightings(self) -> list[Sighting]:
        return parse_leases(self.get("ip/dhcp-server/lease"), self.name) + parse_arp(self.get("ip/arp"), self.name)


def _yes(v) -> bool:
    return str(v).lower() in ("true", "yes")


def _valid(ip: str, mac: str) -> bool:
    try:
        a = ipaddress.IPv4Address(ip)
    except ValueError:
        return False
    return MAC_RE.match(mac or "") is not None and not (a.is_unspecified or a.is_loopback or a.is_multicast or a.is_link_local)


def parse_leases(rows: list[dict], source: str) -> list[Sighting]:
    """Bound, enabled leases that have a MAC; the client's hostname if any."""
    out = []
    for r in rows:
        ip = r.get("active-address") or r.get("address") or ""
        mac = r.get("active-mac-address") or r.get("mac-address") or ""
        if _yes(r.get("disabled")) or r.get("status") != "bound" or not _valid(ip, mac):
            continue
        out.append(Sighting(norm_mac(mac), ip, r.get("active-host-name") or r.get("host-name") or "", source))
    return out


def parse_arp(rows: list[dict], source: str) -> list[Sighting]:
    """Complete ARP entries with a MAC (incomplete, failed, invalid and
    disabled entries ignored); no hostname."""
    out = []
    for r in rows:
        ip, mac = r.get("address") or "", r.get("mac-address") or ""
        if (
            _yes(r.get("disabled"))
            or _yes(r.get("invalid"))
            or str(r.get("complete")).lower() == "false"
            or r.get("status") in ("incomplete", "failed")
            or not _valid(ip, mac)
        ):
            continue
        out.append(Sighting(norm_mac(mac), ip, "", source))
    return out


def merge(sightings: list[Sighting]) -> list[Sighting]:
    """One sighting per MAC; the first one with a hostname wins (leases come
    before ARP), else the first."""
    by_mac: dict[str, Sighting] = {}
    for s in sightings:
        have = by_mac.get(s.mac)
        if have is None or (not have.hostname and s.hostname):
            by_mac[s.mac] = s
    return list(by_mac.values())


# ------------------------------------------------------------------- NetBox


class NetBox:
    def __init__(self, url: str, token: str):
        self.url = url.rstrip("/")
        scheme = "Bearer" if token.startswith("nbt_") else "Token"
        self.headers = {
            "Authorization": f"{scheme} {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    def _req(self, method: str, path: str, body: dict | None = None) -> dict:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(f"{self.url}/api/{path}", data=data, method=method, headers=self.headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r) if r.status != 204 else {}
        except urllib.error.HTTPError as e:
            # The response can echo submitted fields (a MAC); print only the status.
            raise SystemExit(f"NetBox {method} {path.split('?')[0]}: HTTP {e.code}") from None
        except urllib.error.URLError as e:
            raise SystemExit(f"NetBox {method} {path.split('?')[0]}: {type(e.reason).__name__}") from None

    def list(self, path: str, **params) -> list[dict]:
        q = urllib.parse.urlencode({"limit": 0, **params})
        body = self._req("GET", f"{path}?{q}")
        results = body.get("results") or []
        if body.get("next") or body.get("count") != len(results):
            raise SystemExit(f"{path}: listing is truncated; refusing to continue")
        return results

    def post(self, path: str, body: dict) -> dict:
        return self._req("POST", path, body)

    def patch(self, path: str, body: dict) -> dict:
        return self._req("PATCH", path, body)


@dataclass
class Action:
    kind: str  # create | update-last-seen | skip-ignored | skip-unknown-prefix | skip-ip-known | skip-no-owner | skip-vm
    name: str  # device or VM name (the new name for a create); printable
    detail: dict


KINDS = ("create", "update-last-seen", "skip-ignored", "skip-unknown-prefix", "skip-ip-known", "skip-no-owner", "skip-vm")


def sanitize_name(hostname: str) -> str:
    """A NetBox-valid device name from a DHCP hostname, or "" if nothing usable
    is left (a hostname that carries a MAC is dropped)."""
    if not hostname or MAC_ANY.search(hostname):
        return ""
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", hostname.strip())
    name = re.sub(r"-{2,}", "-", name).strip("-._")
    return name[:NAME_MAX].strip("-._")


def disc_name(ip: str) -> str:
    return "disc-" + ip.replace(".", "-")


def choose_name(hostname: str, ip: str, taken: set[str]) -> str:
    """`taken` holds lower-cased names (existing devices and this run's creates)."""
    base = sanitize_name(hostname)
    if not base:
        return disc_name(ip)
    if base.lower() not in taken:
        return base
    suffix = "-disc-" + ip.rsplit(".", 1)[-1]
    cand = base[: NAME_MAX - len(suffix)].rstrip("-._") + suffix
    return cand if cand.lower() not in taken else disc_name(ip)


def prefix_site(p: dict):
    """(site id, prefix length) of a prefix, or None if it has no site."""
    site = (p.get("_site") or {}).get("id") if isinstance(p.get("_site"), dict) else None
    if site is None and p.get("scope_type") == "dcim.site":
        site = p.get("scope_id")
    if site is None and isinstance(p.get("site"), dict):  # NetBox before 4.2
        site = p["site"].get("id")
    return site


def site_for(ip: str, prefixes: list[dict]):
    """(site id, prefix length) of the most specific global-table prefix with a site that holds `ip`."""
    addr = ipaddress.ip_address(ip)
    best = None
    for p in prefixes:
        if p.get("vrf") or ":" in p["prefix"]:
            continue
        net = ipaddress.ip_network(p["prefix"], strict=False)
        site = prefix_site(p)
        if site is None or addr not in net:
            continue
        if best is None or net.prefixlen > best[1]:
            best = (site, net.prefixlen)
    return best


def tag_slugs(obj: dict) -> set[str]:
    return {t.get("slug") for t in obj.get("tags") or []}


def build_plan(sightings: list[Sighting], data: dict) -> list[Action]:
    """The actions for these sightings against what NetBox holds. Pure."""
    devices = {d["id"]: d for d in data["devices"]}
    vms = {v["id"]: v for v in data["vms"]}
    taken = {d["name"].lower() for d in devices.values()} | {v["name"].lower() for v in vms.values()}
    ips = {i["address"].split("/")[0] for i in data["ips"]}
    macs: dict[str, tuple[str, int] | None] = {}
    for m in data["macs"]:
        ao = m.get("assigned_object") or {}
        owner = None
        if (ao.get("device") or {}).get("id") in devices:
            owner = ("device", ao["device"]["id"])
        elif (ao.get("virtual_machine") or {}).get("id") in vms:
            owner = ("vm", ao["virtual_machine"]["id"])
        macs[norm_mac(m["mac_address"])] = owner

    actions: list[Action] = []
    stamped: set[tuple[str, int]] = set()
    for s in sightings:
        if s.mac in macs:
            owner = macs[s.mac]
            if owner is None:
                actions.append(Action("skip-no-owner", "-", {}))
                continue
            if owner[0] == "vm":  # VMs are Terraform's and the fact play's: not stamped
                actions.append(Action("skip-vm", vms[owner[1]]["name"], {}))
                continue
            obj = devices[owner[1]]
            if TAG_IGNORE in tag_slugs(obj):
                actions.append(Action("skip-ignored", obj["name"], {}))
            elif owner not in stamped and CF in (obj.get("custom_fields") or {}):
                stamped.add(owner)
                actions.append(Action("update-last-seen", obj["name"], {"owner": owner}))
            continue
        if s.ip in ips:
            actions.append(Action("skip-ip-known", "-", {}))
            continue
        found = site_for(s.ip, data["prefixes"])
        if found is None:
            actions.append(Action("skip-unknown-prefix", "-", {}))
            continue
        name = choose_name(s.hostname, s.ip, taken)
        taken.add(name.lower())
        ips.add(s.ip)  # two MACs on one address in a run: only the first is drafted
        actions.append(
            Action("create", name, {"mac": s.mac, "ip": s.ip, "site": found[0], "plen": found[1], "has_cf": data["device_cf"]})
        )
    return actions


def load(nb: NetBox) -> dict:
    devices = nb.list("dcim/devices/")
    vms = nb.list("virtualization/virtual-machines/")
    return {
        "devices": devices,
        "vms": vms,
        "macs": nb.list("dcim/mac-addresses/"),
        "ips": nb.list("ipam/ip-addresses/"),
        "prefixes": nb.list("ipam/prefixes/"),
        # The custom field exists once any device carries its key (NetBox lists
        # every field, null when unset); avoids needing view on custom fields.
        "device_cf": any(CF in (d.get("custom_fields") or {}) for d in devices),
    }


def lookup_ids(nb: NetBox) -> dict:
    role = nb.list("dcim/device-roles/", slug=ROLE_SLUG)
    dtype = nb.list("dcim/device-types/", slug=TYPE_SLUG)
    tag = nb.list("extras/tags/", slug=TAG_NEW)
    if not (role and dtype and tag):
        missing = [n for n, v in (("device role", role), ("device type", dtype), ("tag", tag)) if not v]
        raise SystemExit(
            f"missing in NetBox: {', '.join(missing)} (apply the netbox stack; `generic` comes from `task netbox:sync`)"
        )
    return {"role": role[0]["id"], "type": dtype[0]["id"]}


def execute(nb: NetBox, actions: list[Action], now: str, ids: dict | None) -> None:
    for a in actions:
        if a.kind == "update-last-seen":
            nb.patch(f"dcim/devices/{a.detail['owner'][1]}/", {"custom_fields": {CF: now}})
        elif a.kind == "create":
            d = a.detail
            body = {
                "name": a.name,
                "role": ids["role"],
                "device_type": ids["type"],
                "site": d["site"],
                "status": "planned",
                "tags": [{"slug": TAG_NEW}],
            }
            if d["has_cf"]:
                body["custom_fields"] = {CF: now}
            try:
                dev = nb.post("dcim/devices/", body)
                iface = nb.post("dcim/interfaces/", {"device": dev["id"], "name": IFACE_NAME, "type": "other"})
                # Created already assigned to the draft's interface, in this one
                # request: the token's constraint (draft interfaces only) is
                # checked on the new object. Never assign later; never set a
                # primary IP on any device.
                nb.post(
                    "ipam/ip-addresses/",
                    {
                        "address": f"{d['ip']}/{d['plen']}",
                        "status": "dhcp",
                        "assigned_object_type": "dcim.interface",
                        "assigned_object_id": iface["id"],
                        "tags": [{"slug": TAG_NEW}],
                    },
                )
                mac = nb.post(
                    "dcim/mac-addresses/",
                    {"mac_address": d["mac"], "assigned_object_type": "dcim.interface", "assigned_object_id": iface["id"]},
                )
                nb.patch(f"dcim/interfaces/{iface['id']}/", {"primary_mac_address": mac["id"]})
            except SystemExit as e:
                raise SystemExit(f"{e} (while drafting {safe_label(a.name)}; it may be partly created: finish or delete it in NetBox)") from None


def report(actions: list[Action], check: bool) -> str:
    counts = Counter(a.kind for a in actions)
    lines = [("planned" if check else "done") + ": " + ", ".join(f"{k}={counts.get(k, 0)}" for k in KINDS)]
    for kind in ("create", "update-last-seen", "skip-ignored"):
        names = sorted(safe_label(a.name) for a in actions if a.kind == kind)
        if names:
            lines.append(f"{kind}: " + ", ".join(names))
    return "\n".join(lines)


def routers_from(args_hosts: list[str] | None) -> list[str]:
    if args_hosts:
        return args_hosts
    return [h.strip() for h in os.environ.get("ROUTEROS_HOSTS", DEFAULT_ROUTERS).split(",") if h.strip()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true", help="plan only; write nothing")
    ap.add_argument("--router", action="append", help="RouterOS host (repeatable; default ROUTEROS_HOSTS)")
    args = ap.parse_args(argv)

    token = os.environ.get("NETBOX_DISCOVERY_TOKEN", "")
    password = os.environ.get("ROUTEROS_NETBOX_RO", "")
    if not token or not password:
        raise SystemExit("NETBOX_DISCOVERY_TOKEN and ROUTEROS_NETBOX_RO must be set")
    fingerprint = os.environ.get("ROUTEROS_TLS_FINGERPRINT", "")
    sources: list[Source] = [RouterOS(h, password, fingerprint) for h in routers_from(args.router)]
    sources.append(KeaLeases())
    return run(sources, NetBox(os.environ.get("NETBOX_URL", "https://netbox.rtrox.io"), token), args.check)


def run(sources: list[Source], nb: NetBox, check: bool, now: str | None = None) -> int:
    seen: list[Sighting] = []
    failed = 0
    for src in sources:
        try:
            seen += src.sightings()
        except Exception as e:  # never echo the exception text: it could carry request details
            failed += 1
            print(f"source {src.name}: failed ({type(e).__name__})", file=sys.stderr)
    seen = merge(seen)
    data = load(nb)
    actions = build_plan(seen, data)
    if not check:
        ids = lookup_ids(nb) if any(a.kind == "create" for a in actions) else None
        now = now or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        execute(nb, actions, now, ids)
    print(report(actions, check))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
