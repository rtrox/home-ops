#!/usr/bin/env python3
"""NetBox discovery, phase A (issue #2573): draft devices for hosts the network
sees but NetBox doesn't know.

Usage: discovery.py [--check] [--drafts-only] [--router HOST ...] [--exclude-vlan NAME ...]

Sources: RouterOS DHCP leases and ARP (read-only REST); Kea leases later (stub).
For each sighting (MAC + IPv4):

  * the MAC is already on a device interface in NetBox: only the device's
    custom field `discovered_last_seen` is updated (never on one tagged
    `discovery-ignore`: skipped); on a VM interface it is skipped (VMs are
    Terraform's);
  * the MAC is unknown but the IP is already in NetBox: skipped (probably a
    seeded device with no MAC yet: `task netbox:import-macs` fills it); if only
    a `discovered` draft holds it, reported as `stale-draft-ip` (never changed);
  * both unknown: the IP's VLAN-level prefix (the least specific prefix that has
    a VLAN, so never a `container`) gives the site and the mask; no such prefix,
    or its VLAN is excluded (default `guest`): skipped. Otherwise a draft is
    created: status `planned`, tag `discovered`, role `discovered`, type
    `generic`, one interface with the MAC and the IP, named after the DHCP
    hostname (or `disc-<ip>`). Made in the order device, interface, MAC, IP, so
    an interrupted run is resumed by the next (an orphan draft is reused by
    name, a draft with a MAC is completed). Locally administered (private) MACs
    are kept: phones use one per network.

--drafts-only (or DISCOVERY_SCOPE=drafts) is the cluster CronJob's mode: its token can
change only devices that are still drafts, so a known device that was promoted is
counted as `skip-promoted` and not written; last-seen on those comes only from a
laptop run. Promotion is the owner's edit in place; nothing here changes name, role,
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
    kind: str
    name: str  # device name (the new name for a create); printable
    detail: dict


# create: a new draft (or the missing pieces of a half-made one, "resume");
# stale-draft-ip: a pool address reused while a draft still holds it (reported, never changed).
KINDS = (
    "create", "update-last-seen", "skip-ignored", "skip-unknown-prefix", "skip-excluded-vlan",
    "skip-ip-known", "skip-no-owner", "skip-vm", "skip-promoted-partial", "stale-draft-ip",
    "skip-promoted",
)
NAMED_KINDS = ("create", "update-last-seen", "skip-ignored", "skip-promoted-partial", "stale-draft-ip", "skip-promoted")
DEFAULT_EXCLUDE_VLANS = "guest"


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
    """The site id of a prefix: NetBox 4.2+ gives `scope_type`/`scope_id` (and
    `_site` on some versions); before 4.2 `site`. None if the scope isn't a site."""
    if isinstance(p.get("_site"), dict) and p["_site"].get("id") is not None:
        return p["_site"]["id"]
    if p.get("scope_type") == "dcim.site":
        return p.get("scope_id")
    if isinstance(p.get("site"), dict):
        return p["site"].get("id")
    return None


def vlan_prefix_for(ip: str, prefixes: list[dict]):
    """(site id, prefix length, VLAN name) from the VLAN-level prefix of `ip`:
    the least specific global-table prefix holding it that has a VLAN (the live
    NetBox has role /24s and /23s inside each VLAN /16, and `container`
    prefixes, which have no VLAN, above them). None if there is none."""
    addr = ipaddress.ip_address(ip)
    best = None
    for p in prefixes:
        if p.get("vrf") or ":" in p["prefix"] or not p.get("vlan"):
            continue
        net = ipaddress.ip_network(p["prefix"], strict=False)
        site = prefix_site(p)
        if site is None or addr not in net:
            continue
        if best is None or net.prefixlen < best[1]:
            best = (site, net.prefixlen, str((p["vlan"] or {}).get("name") or "").lower())
    return best


def is_draft(obj: dict) -> bool:
    """Tagged `discovered` and still in role `discovered` (the token can only write to those)."""
    return TAG_NEW in tag_slugs(obj) and (obj.get("role") or {}).get("slug") == ROLE_SLUG


def is_planned_draft(obj: dict) -> bool:
    """Role `discovered` and status `planned`: what the cluster's drafts-only token may change."""
    status = obj.get("status")
    status = status.get("value") if isinstance(status, dict) else status
    return (obj.get("role") or {}).get("slug") == ROLE_SLUG and status == "planned"


def collision_names(hostname: str, ip: str) -> list[str]:
    """Every name choose_name can give a device for this sighting."""
    base = sanitize_name(hostname)
    if not base:
        return [disc_name(ip)]
    suffix = "-disc-" + ip.rsplit(".", 1)[-1]
    return [base, base[: NAME_MAX - len(suffix)].rstrip("-._") + suffix, disc_name(ip)]


def tag_slugs(obj: dict) -> set[str]:
    return {t.get("slug") for t in obj.get("tags") or []}


def build_plan(
    sightings: list[Sighting], data: dict, exclude_vlans: set[str] | None = None, drafts_only: bool = False,
) -> list[Action]:
    """The actions for these sightings against what NetBox holds. Pure.

    drafts_only: stamp last-seen only on drafts (role `discovered`, status `planned`); a
    known device that was promoted is counted as `skip-promoted`, never written."""
    exclude = {v.lower() for v in (exclude_vlans if exclude_vlans is not None else {DEFAULT_EXCLUDE_VLANS})}
    devices = {d["id"]: d for d in data["devices"]}
    vms = {v["id"]: v for v in data["vms"]}
    taken = {d["name"].lower() for d in devices.values()} | {v["name"].lower() for v in vms.values()}
    ip_objs: dict[str, list[dict]] = {}
    for i in data["ips"]:
        ip_objs.setdefault(i["address"].split("/")[0], []).append(i)
    ifaces = {i["id"]: i for i in data.get("interfaces", [])}
    iface_with_ip = {
        (i.get("assigned_object_id")) for i in data["ips"] if i.get("assigned_object_type") == "dcim.interface"
    }
    macs: dict[str, dict | None] = {}
    owners_with_mac: set[int] = set()
    for m in data["macs"]:
        ao = m.get("assigned_object") or {}
        owner = None
        if (ao.get("device") or {}).get("id") in devices:
            owner = {"kind": "device", "id": ao["device"]["id"], "iface": ao.get("id"), "mac_id": m.get("id")}
            owners_with_mac.add(owner["id"])
        elif (ao.get("virtual_machine") or {}).get("id") in vms:
            owner = {"kind": "vm", "id": ao["virtual_machine"]["id"]}
        macs[norm_mac(m["mac_address"])] = owner
    def writable_draft(obj: dict) -> bool:
        """A draft this run may write to: in drafts-only mode it must also still be `planned`."""
        return is_draft(obj) and (not drafts_only or is_planned_draft(obj))

    # Drafts a run died on before their MAC existed: reused by name, not duplicated.
    orphans = {
        d["name"].lower(): d for d in devices.values()
        if writable_draft(d) and d["id"] not in owners_with_mac
    }

    actions: list[Action] = []
    stamped: set[int] = set()
    for s in sightings:
        if s.mac in macs:
            owner = macs[s.mac]
            if owner is None:
                actions.append(Action("skip-no-owner", "-", {}))
                continue
            if owner["kind"] == "vm":  # VMs are Terraform's and the fact play's: not stamped
                actions.append(Action("skip-vm", vms[owner["id"]]["name"], {}))
                continue
            obj = devices[owner["id"]]
            if TAG_IGNORE in tag_slugs(obj):
                actions.append(Action("skip-ignored", obj["name"], {}))
                continue
            # A draft whose run died after the MAC: finish its IP and primary MAC.
            iface = ifaces.get(owner.get("iface"), {})
            if TAG_NEW in tag_slugs(obj) and owner.get("iface") and s.ip not in ip_objs:
                promoted = not writable_draft(obj)
                found = vlan_prefix_for(s.ip, data["prefixes"])
                need_ip = owner["iface"] not in iface_with_ip and found is not None
                need_mac = not iface.get("primary_mac_address") and iface
                if (need_ip or need_mac) and promoted:
                    # Role changed but the tag stayed: the token can't write here.
                    actions.append(Action("skip-promoted-partial", obj["name"], {}))
                elif need_ip or need_mac:
                    actions.append(Action("create", obj["name"], {
                        "device": obj["id"], "iface": owner["iface"], "mac": s.mac, "new_mac": False,
                        "mac_id": owner["mac_id"], "ip": s.ip if need_ip else None,
                        "plen": found[1] if found else None, "set_primary": bool(need_mac), "stamp": False,
                    }))
            if drafts_only and not is_planned_draft(obj):
                if owner["id"] not in stamped:
                    stamped.add(owner["id"])
                    actions.append(Action("skip-promoted", obj["name"], {}))
            elif owner["id"] not in stamped and CF in (obj.get("custom_fields") or {}):
                stamped.add(owner["id"])
                actions.append(Action("update-last-seen", obj["name"], {"owner": owner["id"]}))
            continue
        if s.ip in ip_objs:
            # Known only on a draft whose MAC is not among this run's sightings: a
            # reused pool address. Reported, never changed.
            holders = []
            for i in ip_objs[s.ip]:
                dev = ((i.get("assigned_object") or {}).get("device") or {}).get("id")
                if dev in devices and TAG_NEW in tag_slugs(devices[dev]):
                    holders.append(devices[dev]["name"])
            if holders and len(holders) == len(ip_objs[s.ip]):
                actions.append(Action("stale-draft-ip", holders[0], {}))
            else:
                actions.append(Action("skip-ip-known", "-", {}))
            continue
        found = vlan_prefix_for(s.ip, data["prefixes"])
        if found is None:
            actions.append(Action("skip-unknown-prefix", "-", {}))
            continue
        if found[2] in exclude:
            actions.append(Action("skip-excluded-vlan", "-", {}))
            continue
        orphan = None
        for cand in collision_names(s.hostname, s.ip):
            orphan = orphans.pop(cand.lower(), None)
            if orphan:
                break
        if orphan is not None:
            name = orphan["name"]
            detail = {"device": orphan["id"], "iface": None, "mac": s.mac, "new_mac": True, "ip": s.ip,
                      "plen": found[1], "set_primary": True, "stamp": data["device_cf"]}
            for i in ifaces.values():
                dev = (i.get("device") or {}).get("id")
                if dev == orphan["id"]:
                    detail["iface"] = i["id"]
                    break
        else:
            name = choose_name(s.hostname, s.ip, taken)
            taken.add(name.lower())
            detail = {"site": found[0], "plen": found[1], "mac": s.mac, "ip": s.ip, "new_mac": True,
                      "set_primary": True, "has_cf": data["device_cf"]}
        ip_objs[s.ip] = [{"address": s.ip}]  # two MACs on one address in a run: only the first is drafted
        actions.append(Action("create", name, detail))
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
        "interfaces": nb.list("dcim/interfaces/"),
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
    """A draft is made in the order device, interface, MAC, IP (the IP is
    created already assigned to the interface, never set primary on a device),
    so a run that dies halfway is resumed by the next one."""
    for a in actions:
        if a.kind == "update-last-seen":
            nb.patch(f"dcim/devices/{a.detail['owner']}/", {"custom_fields": {CF: now}})
        elif a.kind == "create":
            d = a.detail
            try:
                dev_id, iface_id = d.get("device"), d.get("iface")
                if dev_id is None:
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
                    dev_id = nb.post("dcim/devices/", body)["id"]
                if iface_id is None:
                    iface_id = nb.post("dcim/interfaces/", {"device": dev_id, "name": IFACE_NAME, "type": "other"})["id"]
                mac_id = d.get("mac_id")
                if d["new_mac"]:
                    mac_id = nb.post(
                        "dcim/mac-addresses/",
                        {"mac_address": d["mac"], "assigned_object_type": "dcim.interface", "assigned_object_id": iface_id},
                    )["id"]
                if d["set_primary"]:
                    nb.patch(f"dcim/interfaces/{iface_id}/", {"primary_mac_address": mac_id})
                if d["ip"]:
                    nb.post(
                        "ipam/ip-addresses/",
                        {
                            "address": f"{d['ip']}/{d['plen']}",
                            "status": "dhcp",
                            "assigned_object_type": "dcim.interface",
                            "assigned_object_id": iface_id,
                            "tags": [{"slug": TAG_NEW}],
                        },
                    )
            except SystemExit as e:
                raise SystemExit(f"{e} (while drafting {safe_label(a.name)}; the next run resumes it)") from None
            if d.get("stamp"):
                nb.patch(f"dcim/devices/{dev_id}/", {"custom_fields": {CF: now}})


def report(actions: list[Action], check: bool, cf_missing: bool = False) -> str:
    counts = Counter(a.kind for a in actions)
    lines = [("planned" if check else "done") + ": " + ", ".join(f"{k}={counts.get(k, 0)}" for k in KINDS)]
    for kind in NAMED_KINDS:
        names = sorted(safe_label(a.name) for a in actions if a.kind == kind)
        if names:
            lines.append(f"{kind}: " + ", ".join(names))
    if cf_missing:
        lines.append(f"warning: custom field {CF} does not exist on devices; last-seen is not recorded")
    return "\n".join(lines)


def routers_from(args_hosts: list[str] | None) -> list[str]:
    if args_hosts:
        return args_hosts
    return [h.strip() for h in os.environ.get("ROUTEROS_HOSTS", DEFAULT_ROUTERS).split(",") if h.strip()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true", help="plan only; write nothing")
    ap.add_argument("--router", action="append", help="RouterOS host (repeatable; default ROUTEROS_HOSTS)")
    ap.add_argument(
        "--exclude-vlan", action="append",
        help=f"VLAN name whose addresses never get a new draft (repeatable; default DISCOVERY_EXCLUDE_VLANS or {DEFAULT_EXCLUDE_VLANS!r}; '' for none)",
    )
    ap.add_argument(
        "--drafts-only", action="store_true",
        help="stamp last-seen only on drafts (role discovered, status planned); promoted devices are skip-promoted, "
             "never written (also DISCOVERY_SCOPE=drafts; for the cluster's token, which can change only drafts)",
    )
    args = ap.parse_args(argv)
    drafts_only = args.drafts_only or os.environ.get("DISCOVERY_SCOPE", "") == "drafts"

    token = os.environ.get("NETBOX_DISCOVERY_TOKEN", "")
    password = os.environ.get("ROUTEROS_NETBOX_RO", "")
    if not token or not password:
        raise SystemExit("NETBOX_DISCOVERY_TOKEN and ROUTEROS_NETBOX_RO must be set")
    fingerprint = os.environ.get("ROUTEROS_TLS_FINGERPRINT", "")
    sources: list[Source] = [RouterOS(h, password, fingerprint) for h in routers_from(args.router)]
    sources.append(KeaLeases())
    raw = args.exclude_vlan if args.exclude_vlan is not None else os.environ.get("DISCOVERY_EXCLUDE_VLANS", DEFAULT_EXCLUDE_VLANS).split(",")
    exclude = {v.strip().lower() for v in raw if v.strip()}
    return run(sources, NetBox(os.environ.get("NETBOX_URL", "https://netbox.rtrox.io"), token), args.check, exclude_vlans=exclude, drafts_only=drafts_only)


def run(sources: list[Source], nb: NetBox, check: bool, now: str | None = None, exclude_vlans: set[str] | None = None,
        drafts_only: bool = False) -> int:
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
    ids = lookup_ids(nb)  # read-only: a missing role, type or tag shows up in --check too
    actions = build_plan(seen, data, exclude_vlans, drafts_only)
    if not check:
        now = now or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        execute(nb, actions, now, ids)
    print(report(actions, check, not data["device_cf"]))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
