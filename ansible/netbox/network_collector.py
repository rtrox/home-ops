#!/usr/bin/env python3
"""NetBox network collector (issue #2650): what the MikroTik switches and
RouterOS devices know, written into NetBox.

Usage: network_collector.py [--check] [--miss-limit N]

Devices come from NetBox: active devices tagged `network-collector` with a
primary IPv4, plus one kind tag: `swos` (SNMP v2c, read-only community) or
`routeros` (REST over HTTPS, read-only user `netbox-ro`). A missing selector tag
or an empty selection fails the run (it never falls back to "everything").

Reads (read-only on the devices):
  * SwOS: sysDescr (model, firmware), ifTable/ifXTable (ports, status, speed),
    BRIDGE-MIB dot1dTpFdb (the MAC table). SwOS 2.20 has no LLDP-MIB and no
    Q-BRIDGE, and nothing is scraped from its web UI.
  * RouterOS: /system/resource, /system/routerboard, /interface,
    /interface/ethernet (speed), /ip/neighbor, /interface/bridge/host.

Cabling:
  1. A link touching a RouterOS device comes from that device's /ip/neighbor
     (LLDP rows only, when a port has any: MNDP is flooded through switches, so a
     port can list devices several hops away).
  2. A SwOS-to-SwOS link is inferred from the MAC tables: A sees B's own MAC on
     port p, B sees A's on port q, and no other collected device's MAC is on both
     (a switch between them would be on both). One-sided sightings, several ports
     for one pair and conflicts are reported, never written.

Writes (one writer per field, docs/NETBOX.md; the same rule as the fact play:
read first, send only what differs, skip a custom field that doesn't exist):
  * device: serial (RouterOS only), platform, device type only while it is the
    `generic` placeholder, custom fields os_version and facts_updated;
  * its interfaces: create a missing one by name; enabled and speed;
  * cables tagged `discovered-cable`: create, replace, or remove after the link
    has been missing for --miss-limit consecutive runs (custom field
    `discovered_cable_misses` on the cable). A cable without that tag is never
    touched. An unreachable device never counts as a miss;
  * `seen_interfaces` (a multiobject custom field) on the SWITCH's own edge port
    (never an uplink): the dcim interfaces of known hosts whose MAC is in its
    table. Nothing is ever written to a host's interface or device.
Unknown MACs are discovery's (phase A), not this tool's.

--check plans without writing. Output is counts and names, never a MAC, a serial,
an address or a token.

Environment: NETBOX_NETWORK_TOKEN, NETBOX_URL (default https://netbox.rtrox.io),
SWOS_SNMP_COMMUNITY, ROUTEROS_NETBOX_RO (the netbox-ro password),
ROUTEROS_TLS_FINGERPRINTS ("host=sha256,host=sha256": each RouterOS device has
its own self-signed certificate), ROUTEROS_TLS_FINGERPRINT (the apartment
router's, used for 172.20.254.1 when the map has no entry). A RouterOS host with
no pin fails closed: the certificate must then verify against the system CAs.
"""

from __future__ import annotations

import argparse
import base64
import datetime
import importlib.util
import ipaddress
import json
import os
import pathlib
import random
import re
import socket
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field

# discovery.py (next to this file) has the NetBox client and the certificate-pinning
# connection; loaded by path because `python3 -I` doesn't put this directory on sys.path.
_spec = importlib.util.spec_from_file_location("discovery", pathlib.Path(__file__).resolve().with_name("discovery.py"))
disc = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("discovery", disc)
_spec.loader.exec_module(disc)

norm_mac = disc.norm_mac
safe_label = disc.safe_label

SELECTOR_TAG = "network-collector"
KIND_TAGS = {"swos": "swos", "routeros": "routeros"}
CABLE_TAG = "discovered-cable"
PLACEHOLDER_TYPE = "generic"
MANUFACTURER = ("MikroTik", "mikrotik")
CF_SEEN = "seen_interfaces"
CF_MISSES = "discovered_cable_misses"
ROUTER_FALLBACK_HOST = disc.DEFAULT_ROUTERS
DEFAULT_MISS_LIMIT = 3
UNMANAGED_OWNERS = 3  # this many hosts on one edge port with no switch behind it: suspect an unmanaged switch or AP

# --------------------------------------------------------------------------- SNMP
# A minimal SNMP v2c client (GET and GETNEXT over UDP), stdlib only: a new
# dependency for a handful of read-only queries isn't worth it, and BER for these
# few types is small. The community is a read-only string; nothing is written.

OID_SYSDESCR = (1, 3, 6, 1, 2, 1, 1, 1, 0)
OID_IFDESCR = (1, 3, 6, 1, 2, 1, 2, 2, 1, 2)
OID_IFSPEED = (1, 3, 6, 1, 2, 1, 2, 2, 1, 5)
OID_IFPHYS = (1, 3, 6, 1, 2, 1, 2, 2, 1, 6)
OID_IFADMIN = (1, 3, 6, 1, 2, 1, 2, 2, 1, 7)
OID_IFOPER = (1, 3, 6, 1, 2, 1, 2, 2, 1, 8)
OID_IFNAME = (1, 3, 6, 1, 2, 1, 31, 1, 1, 1, 1)
OID_IFHIGHSPEED = (1, 3, 6, 1, 2, 1, 31, 1, 1, 1, 15)
OID_BRIDGE_ADDR = (1, 3, 6, 1, 2, 1, 17, 1, 1, 0)
OID_BASEPORT_IFINDEX = (1, 3, 6, 1, 2, 1, 17, 1, 4, 1, 2)
OID_FDB_PORT = (1, 3, 6, 1, 2, 1, 17, 4, 3, 1, 2)
OID_FDB_STATUS = (1, 3, 6, 1, 2, 1, 17, 4, 3, 1, 3)

T_INT, T_OCTETS, T_NULL, T_OID, T_SEQ = 0x02, 0x04, 0x05, 0x06, 0x30
T_GET, T_GETNEXT, T_RESPONSE = 0xA0, 0xA1, 0xA2
T_IP, T_COUNTER32, T_GAUGE32, T_TICKS, T_COUNTER64 = 0x40, 0x41, 0x42, 0x43, 0x46
T_NOSUCHOBJECT, T_NOSUCHINSTANCE, T_ENDOFMIB = 0x80, 0x81, 0x82

# RouterOS /interface types that are physical ports (SFP cages report as ether).
PHYSICAL_TYPES = {"ether", "sfp", "sfp-sfpplus", "qsfp", "qsfpplus", "wlan", "wifi"}


class SnmpError(Exception):
    pass


def _len(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def _tlv(tag: int, body: bytes) -> bytes:
    return bytes([tag]) + _len(len(body)) + body


def enc_int(v: int) -> bytes:
    n = max(1, (v.bit_length() + 8) // 8) if v >= 0 else max(1, ((-v - 1).bit_length() + 8) // 8)
    return _tlv(T_INT, v.to_bytes(n, "big", signed=True))


def enc_oid(oid: tuple) -> bytes:
    body = bytes([40 * oid[0] + oid[1]])
    for arc in oid[2:]:
        parts = [arc & 0x7F]
        arc >>= 7
        while arc:
            parts.append(0x80 | (arc & 0x7F))
            arc >>= 7
        body += bytes(reversed(parts))
    return _tlv(T_OID, body)


def build_request(kind: int, community: str, req_id: int, oid: tuple) -> bytes:
    varbind = _tlv(T_SEQ, enc_oid(oid) + _tlv(T_NULL, b""))
    pdu = _tlv(kind, enc_int(req_id) + enc_int(0) + enc_int(0) + _tlv(T_SEQ, varbind))
    return _tlv(T_SEQ, enc_int(1) + _tlv(T_OCTETS, community.encode()) + pdu)  # version 1 = v2c


def _read(buf: bytes, pos: int) -> tuple[int, bytes, int]:
    """One TLV at pos: (tag, value, next position)."""
    if pos + 2 > len(buf):
        raise SnmpError("truncated")
    tag, ln = buf[pos], buf[pos + 1]
    pos += 2
    if ln & 0x80:
        k = ln & 0x7F
        if k == 0 or k > 4 or pos + k > len(buf):
            raise SnmpError("bad length")
        ln = int.from_bytes(buf[pos:pos + k], "big")
        pos += k
    if pos + ln > len(buf):
        raise SnmpError("truncated")
    return tag, buf[pos:pos + ln], pos + ln


def dec_oid(b: bytes) -> tuple:
    if not b:
        raise SnmpError("empty oid")
    out = [b[0] // 40, b[0] % 40]
    arc = 0
    for x in b[1:]:
        arc = (arc << 7) | (x & 0x7F)
        if not x & 0x80:
            out.append(arc)
            arc = 0
    return tuple(out)


def dec_value(tag: int, b: bytes):
    """INTEGER and the counter/gauge types as int, OCTET STRING and IpAddress as
    bytes, OID as a tuple, the SNMPv2 exceptions as None."""
    if tag == T_INT:
        return int.from_bytes(b, "big", signed=True)
    if tag in (T_COUNTER32, T_GAUGE32, T_TICKS, T_COUNTER64):
        return int.from_bytes(b, "big")
    if tag in (T_OCTETS, T_IP):
        return bytes(b)
    if tag == T_OID:
        return dec_oid(b)
    return None  # NULL, noSuchObject, noSuchInstance, endOfMibView


def parse_response(msg: bytes, req_id: int):
    """(oid, value, end_of_mib) of the first varbind of the response to req_id,
    or None if it answers another request. Raises SnmpError on an error status."""
    tag, body, _ = _read(msg, 0)
    if tag != T_SEQ:
        raise SnmpError("not a message")
    _, _, p = _read(body, 0)  # version
    _, _, p = _read(body, p)  # community
    tag, pdu, _ = _read(body, p)
    if tag != T_RESPONSE:
        raise SnmpError("not a response")
    _, rid, p = _read(pdu, 0)
    if int.from_bytes(rid, "big", signed=True) != req_id:
        return None
    _, status, p = _read(pdu, p)
    _, _, p = _read(pdu, p)
    if int.from_bytes(status, "big", signed=True) != 0:
        raise SnmpError(f"error-status {int.from_bytes(status, 'big', signed=True)}")
    _, vbs, _ = _read(pdu, p)
    _, vb, _ = _read(vbs, 0)
    _, oidb, p = _read(vb, 0)
    vtag, vval, _ = _read(vb, p)
    return dec_oid(oidb), dec_value(vtag, vval), vtag in (T_ENDOFMIB, T_NOSUCHOBJECT, T_NOSUCHINSTANCE)


class Snmp:
    """SNMP v2c, GET and GETNEXT; one UDP socket per client."""

    def __init__(self, host: str, community: str, timeout: float = 3.0, retries: int = 2, port: int = 161):
        self.addr, self.community, self.timeout, self.retries = (host, port), community, timeout, retries
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.settimeout(timeout)

    def close(self):
        self.sock.close()

    def _ask(self, kind: int, oid: tuple):
        for _ in range(self.retries + 1):
            rid = random.randint(1, 0x7FFFFFFF)
            self.sock.sendto(build_request(kind, self.community, rid, oid), self.addr)
            try:
                while True:
                    data, src = self.sock.recvfrom(65535)
                    if src[0] != self.addr[0]:
                        continue
                    got = parse_response(data, rid)
                    if got is not None:
                        return got
            except socket.timeout:
                continue
        raise SnmpError("timeout")

    def get(self, oid: tuple):
        o, v, missing = self._ask(T_GET, oid)
        return None if missing else v

    def walk(self, base: tuple, limit: int = 20000) -> list[tuple[tuple, object]]:
        """Every entry under base. Hitting the limit raises: a silently cut table
        would look like links that went away."""
        out, cur = [], base
        while True:
            o, v, end = self._ask(T_GETNEXT, cur)
            if end or o[: len(base)] != base or o <= cur:
                return out
            if len(out) >= limit:
                raise SnmpError(f"walk truncated at {limit} entries")
            out.append((o, v))
            cur = o


def _text(v) -> str:
    return v.decode("utf-8", "replace").strip("\x00 ") if isinstance(v, (bytes, bytearray)) else ""


def _mac_from_bytes(b) -> str:
    return ":".join(f"{x:02X}" for x in b) if isinstance(b, (bytes, bytearray)) and len(b) == 6 else ""


# --------------------------------------------------------------- collected data


@dataclass
class Port:
    name: str
    enabled: bool | None = None
    speed_kbps: int | None = None
    up: bool | None = None  # link state (ifOperStatus, RouterOS `running`)


@dataclass
class Neighbour:
    port: str  # the local port
    mac: str
    identity: str
    remote_port: str
    lldp: bool


@dataclass
class Collected:
    name: str  # the NetBox device name
    kind: str  # swos | routeros
    model: str = ""
    serial: str = ""
    version: str = ""  # the OS release, e.g. 2.20 or 7.20.8
    ports: dict[str, Port] = field(default_factory=dict)
    own_macs: set[str] = field(default_factory=set)
    fdb: dict[str, set[str]] = field(default_factory=dict)  # port name -> MACs learned there
    neighbours: list[Neighbour] = field(default_factory=list)


def parse_sysdescr(text: str) -> tuple[str, str]:
    """(model, firmware) from a MikroTik sysDescr. Best effort: the model is the
    first token that looks like a board name (CRS328-24P-4S+, CSS326-24G-2S+),
    the firmware the first dotted number."""
    model = re.search(r"\b((?:CRS|CSS|RB|CCR|CAP|hAP|hEX)[A-Za-z]*\d[\w+\-/]*)", text or "")
    ver = re.search(r"\b(\d+\.\d+(?:\.\d+)*)\b", text or "")
    return (model.group(1) if model else ""), (ver.group(1) if ver else "")


def build_swos(name: str, sysdescr: str, iftable: dict, fdb: list[tuple[str, int, int]], bridge_addr: str, ifindex_of_port: dict) -> Collected:
    """`iftable`: ifIndex -> {name, admin (1 up), mbps, mac}. `fdb`: (mac, bridge
    port, status) rows (3 learned, 4 self, 5 mgmt). `ifindex_of_port`: bridge
    port -> ifIndex (a bridge port with no entry is taken as its ifIndex)."""
    model, ver = parse_sysdescr(sysdescr)
    c = Collected(name, "swos", model=model, version=ver)
    by_index = {}
    for idx, row in iftable.items():
        nm = row.get("name") or f"if{idx}"
        by_index[idx] = nm
        c.ports[nm] = Port(nm, row.get("admin") == 1 if row.get("admin") is not None else None,
                           int(row["mbps"]) * 1000 if row.get("mbps") else None,
                           row.get("oper") == 1 if row.get("oper") is not None else None)
        if row.get("mac"):
            c.own_macs.add(row["mac"])
    if bridge_addr:
        c.own_macs.add(bridge_addr)
    for mac, bport, status in fdb:
        if status in (4, 5):  # the switch's own addresses
            c.own_macs.add(mac)
            continue
        if status != 3:
            continue
        pname = by_index.get(ifindex_of_port.get(bport, bport))
        if pname:
            c.fdb.setdefault(pname, set()).add(mac)
    return c


def collect_swos(name: str, host: str, community: str, snmp_factory=Snmp) -> Collected:
    s = snmp_factory(host, community)
    try:
        sysdescr = _text(s.get(OID_SYSDESCR))
        if not sysdescr:
            raise SnmpError("no sysDescr")
        iftable: dict[int, dict] = defaultdict(dict)
        for base, key, conv in (
            (OID_IFDESCR, "name", _text), (OID_IFADMIN, "admin", int), (OID_IFOPER, "oper", int), (OID_IFSPEED, "speed", int),
            (OID_IFPHYS, "mac", _mac_from_bytes),
        ):
            for o, v in s.walk(base):
                iftable[o[-1]][key] = conv(v) if v is not None else None
        for base, key, conv in ((OID_IFNAME, "xname", _text), (OID_IFHIGHSPEED, "mbps", int)):
            try:  # ifXTable is optional
                for o, v in s.walk(base):
                    iftable[o[-1]][key] = conv(v) if v is not None else None
            except SnmpError:
                pass
        for row in iftable.values():
            row["name"] = row.get("xname") or row.get("name")
            if not row.get("mbps") and row.get("speed"):
                row["mbps"] = row["speed"] // 1_000_000
        status = {o[-6:]: v for o, v in s.walk(OID_FDB_STATUS)}
        fdb = []
        for o, v in s.walk(OID_FDB_PORT):
            key = o[-6:]
            mac = ":".join(f"{x:02X}" for x in key)
            fdb.append((mac, int(v), int(status.get(key, 3))))
        bport = {o[-1]: int(v) for o, v in s.walk(OID_BASEPORT_IFINDEX)}
        addr = _mac_from_bytes(s.get(OID_BRIDGE_ADDR))
        return build_swos(name, sysdescr, dict(iftable), fdb, addr, bport)
    finally:
        s.close()


def _speed_kbps(text) -> int | None:
    # "1Gbps" (v6), "1G-baseT-full", "10G-baseSR-LR", "2.5G-baseT" (v7)
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*([GMK])(?:bps|-|$)", str(text or ""), re.I)
    if not m:
        return None
    return int(float(m.group(1)) * {"G": 1_000_000, "M": 1_000, "K": 1}[m.group(2).upper()])


def build_routeros(name: str, resource: dict, routerboard: dict, interfaces: list, ethernet: list,
                   neighbors: list, hosts: list) -> Collected:
    c = Collected(name, "routeros", model=str(routerboard.get("model") or resource.get("board-name") or ""),
                  serial=str(routerboard.get("serial-number") or ""), version=str(resource.get("version") or "").split(" ")[0])
    speeds = {e.get("name"): _speed_kbps(e.get("speed") or e.get("rate")) for e in ethernet}
    physical = set()
    for i in interfaces:
        nm = i.get("name")
        if not nm:
            continue
        if i.get("mac-address"):
            c.own_macs.add(norm_mac(i["mac-address"]))
        if i.get("type") not in PHYSICAL_TYPES:  # an allowlist: pppoe-out, veth, zerotier, vlan, bridge ... are no ports
            continue
        physical.add(nm)
        c.ports[nm] = Port(nm, not disc._yes(i.get("disabled")), speeds.get(nm),
                           disc._yes(i["running"]) if "running" in i else None)
    for h in hosts:
        if disc._yes(h.get("local")):
            if h.get("mac-address"):
                c.own_macs.add(norm_mac(h["mac-address"]))
            continue
        port, mac = h.get("on-interface"), h.get("mac-address")
        if port and mac and disc.MAC_RE.match(mac):
            c.fdb.setdefault(port, set()).add(norm_mac(mac))
    for n in neighbors:
        # `interface` can be a list ("ether3,bridge-lan"): the physical port is the one /interface knows
        local = next((p for p in str(n.get("interface") or "").split(",") if p in physical), "")
        if not local or not n.get("mac-address"):
            continue
        c.neighbours.append(Neighbour(local, norm_mac(n["mac-address"]), str(n.get("identity") or ""),
                                      str(n.get("interface-name") or ""), "lldp" in str(n.get("discovered-by") or "").lower()))
    return c


class RouterOSClient(disc.RouterOS):
    """discovery.py's REST client (certificate pinned, read-only), reused."""

    def __init__(self, host: str, password: str, fingerprint: str):
        super().__init__(host, password, fingerprint)

    def fetch(self, path: str):
        """GET /rest/<path> as JSON of either shape: a list for a menu, an object
        for /system/resource and /system/routerboard (discovery's get() takes
        lists only, and stays as it is)."""
        conn = disc._Conn(self.host, self.fingerprint, self.timeout)
        try:
            conn.request("GET", f"/rest/{path}", headers={"Authorization": self._auth, "Accept": "application/json"})
            resp = conn.getresponse()
            body = resp.read()
            if resp.status != 200:
                raise RuntimeError(f"HTTP {resp.status}")
            return json.loads(body)
        finally:
            conn.close()

    def get_list(self, path: str) -> list:
        data = self.fetch(path)
        if not isinstance(data, list):
            raise RuntimeError("unexpected response shape")
        return data

    def get_obj(self, path: str) -> dict:
        data = self.fetch(path)
        if isinstance(data, list):  # some versions answer a one-row list
            data = data[0] if data else {}
        if not isinstance(data, dict):
            raise RuntimeError("unexpected response shape")
        return data


def collect_routeros(name: str, host: str, password: str, fingerprint: str, client_factory=RouterOSClient) -> Collected:
    r = client_factory(host, password, fingerprint)
    try:
        ethernet = r.get_list("interface/ethernet")
    except Exception:  # speed is optional
        ethernet = []
    return build_routeros(name, r.get_obj("system/resource"), r.get_obj("system/routerboard"), r.get_list("interface"),
                          ethernet, r.get_list("ip/neighbor"), r.get_list("interface/bridge/host"))


def parse_fingerprints(text: str) -> dict[str, str]:
    out = {}
    for item in (text or "").split(","):
        if not item.strip():
            continue
        host, _, fp = item.partition("=")
        if not fp:
            raise SystemExit("ROUTEROS_TLS_FINGERPRINTS must look like host=sha256,host=sha256")
        out[host.strip()] = fp.strip()
    return out


def fingerprint_for(host: str, pins: dict[str, str], fallback: str) -> str:
    """The pin for this host; the single-router variable only for the router. An
    empty result makes the connection verify against the system CAs, which a
    self-signed RouterOS certificate fails: never an unchecked connection."""
    if host in pins:
        return pins[host]
    return fallback if host == ROUTER_FALLBACK_HOST else ""


# ----------------------------------------------------------------- cabling


@dataclass(frozen=True)
class Endpoint:
    dev: str
    port: str

    def label(self) -> str:
        return f"{self.dev}:{self.port}"


@dataclass
class Analysis:
    links: dict[frozenset, str] = field(default_factory=dict)  # {Endpoint, Endpoint} -> how it was found
    ambiguous: list[str] = field(default_factory=list)
    undecided: set[Endpoint] = field(default_factory=set)  # ports involved in something unresolved


def _sees(devs: dict[str, Collected]) -> dict[str, dict[str, set[str]]]:
    """device -> port -> names of collected devices whose own MAC is in that port's table."""
    owner = {}
    for d in devs.values():
        for m in d.own_macs:
            owner.setdefault(m, d.name)
    out = {}
    for d in devs.values():
        out[d.name] = {p: {owner[m] for m in macs if m in owner and owner[m] != d.name} for p, macs in d.fdb.items()}
    return out


def _ports_seeing(sees: dict[str, dict[str, set[str]]], a: str, b: str) -> list[str]:
    return sorted(p for p, s in sees[a].items() if b in s)


def _direct(sees, a: str, p: str, b: str, q: str) -> bool:
    """No other collected device sits on both a:p and b:q (it would be between them)."""
    return not ((sees[a].get(p, set()) & sees[b].get(q, set())) - {a, b})


def analyse(devs: dict[str, Collected]) -> Analysis:
    res = Analysis()
    sees = _sees(devs)
    by_mac = {}
    for d in devs.values():
        for m in d.own_macs:
            by_mac.setdefault(m, d.name)
    by_ident = {d.name.lower(): d.name for d in devs.values()}

    def add(a: Endpoint, b: Endpoint, how: str):
        res.links[frozenset((a, b))] = how

    # 1. links that touch a RouterOS device: its neighbour table
    for r in devs.values():
        if r.kind != "routeros":
            continue
        rows_by_port = defaultdict(list)
        for n in r.neighbours:
            peer = by_mac.get(n.mac) or by_ident.get(n.identity.lower())
            if peer and peer != r.name:
                rows_by_port[n.port].append((n, peer))
        for port, rows in rows_by_port.items():
            ep = Endpoint(r.name, port)
            lldp = [x for x in rows if x[0].lldp]
            rows = lldp or rows  # MNDP is flooded through switches; LLDP never is
            peers = {p for _, p in rows}
            if len(peers) != 1:
                res.ambiguous.append(f"{ep.label()}: several neighbours ({', '.join(sorted(peers))}), none confirmed by LLDP")
                res.undecided.add(ep)
                continue
            n, peer = rows[0]
            other = devs[peer]
            remote = n.remote_port if n.remote_port in other.ports else ""
            if not remote and other.kind == "routeros":
                back = [x for x in other.neighbours if by_mac.get(x.mac) == r.name or x.identity.lower() == r.name.lower()]
                if len({x.port for x in back}) == 1:
                    remote = back[0].port
            if not remote:  # infer it from the peer's table
                cand = [q for q in _ports_seeing(sees, peer, r.name) if _direct(sees, r.name, port, peer, q)]
                if len(cand) == 1:
                    remote = cand[0]
                else:
                    res.ambiguous.append(f"{ep.label()} -> {peer}: remote port not determined ({len(cand)} candidates)")
                    res.undecided.add(ep)
                    continue
            elif other.kind == "swos":
                inferred = [q for q in _ports_seeing(sees, peer, r.name) if _direct(sees, r.name, port, peer, q)]
                if inferred and remote not in inferred:
                    res.ambiguous.append(f"{ep.label()} -> {peer}:{remote}: the MAC table says {', '.join(inferred)}")
                    res.undecided.add(ep)
                    continue
            add(ep, Endpoint(peer, remote), "neighbor")

    # 2. SwOS to SwOS: both tables agree and nothing sits between
    swos = sorted(d.name for d in devs.values() if d.kind == "swos")
    for i, a in enumerate(swos):
        for b in swos[i + 1:]:
            pa, pb = _ports_seeing(sees, a, b), _ports_seeing(sees, b, a)
            if not pa and not pb:
                continue
            if not pa or not pb:
                side = a if pa else b
                res.ambiguous.append(f"{a} <-> {b}: seen from {side} only")
                res.undecided.update(Endpoint(side, p) for p in (pa or pb))
                continue
            if len(pa) != 1 or len(pb) != 1:
                res.ambiguous.append(f"{a} <-> {b}: several ports ({', '.join(pa)} / {', '.join(pb)})")
                res.undecided.update([Endpoint(a, p) for p in pa] + [Endpoint(b, q) for q in pb])
                continue
            if not _direct(sees, a, pa[0], b, pb[0]):
                continue  # another switch is between them; its own links explain it
            add(Endpoint(a, pa[0]), Endpoint(b, pb[0]), "mac-table")

    # 3. a port in two different links is a conflict: drop both, report
    use = defaultdict(list)
    for link in res.links:
        for e in link:
            use[e].append(link)
    for e, links in use.items():
        if len(links) > 1:
            res.ambiguous.append(f"{e.label()}: in {len(links)} different links")
            res.undecided.add(e)
            for link in links:
                res.links.pop(link, None)
                res.undecided.update(link)
    res.ambiguous.sort()
    return res


@dataclass
class Placement:
    placed: dict[str, Endpoint] = field(default_factory=dict)  # host MAC -> edge port
    notes: list[str] = field(default_factory=list)


def place_hosts(devs: dict[str, Collected], res: Analysis, owner_of_mac: dict[str, str]) -> Placement:
    """Where each non-collected MAC sits: an edge port only. Uplinks (a port with
    another collected device on it, or in a link or an unresolved sighting) never
    count, and a MAC seen on edge ports of two devices is skipped."""
    sees = _sees(devs)
    linked = {e for link in res.links for e in link} | res.undecided
    own = {m for d in devs.values() for m in d.own_macs}
    # a VM's MAC (owner "vm:<id>") is a known owner behind its hypervisor host: it
    # is neither placed nor counted toward the unmanaged-switch suspicion
    vm_macs = {m for m, o in owner_of_mac.items() if str(o).startswith("vm:")}
    seen = defaultdict(set)  # mac -> edge endpoints
    on_port = defaultdict(set)  # edge endpoint -> macs
    for d in devs.values():
        for port, macs in d.fdb.items():
            ep = Endpoint(d.name, port)
            if sees[d.name].get(port) or ep in linked or any(n.port == port for n in d.neighbours if n.lldp):
                continue
            for m in macs - own - vm_macs:
                seen[m].add(ep)
                on_port[ep].add(m)
    out = Placement()
    suspect = set()
    for ep, macs in sorted(on_port.items(), key=lambda x: x[0].label()):
        owners = {owner_of_mac.get(m, m) for m in macs}
        if len(owners) >= UNMANAGED_OWNERS:
            suspect.add(ep)
            out.notes.append(f"{ep.label()}: {len(owners)} hosts on one edge port, suspected unmanaged switch or AP")
    for m, eps in seen.items():
        eps = eps - suspect
        if len(eps) == 1:
            out.placed[m] = next(iter(eps))
        elif len(eps) > 1:
            out.notes.append(f"a host seen on edge ports of {len({e.dev for e in eps})} devices: skipped")
    return out


# ---------------------------------------------------------------- NetBox side


class NB(disc.NetBox):
    def delete(self, path: str) -> dict:
        try:
            return self._req("DELETE", path)
        except SystemExit as e:
            if str(e).endswith("HTTP 404"):  # already gone: done
                return {}
            raise


def slugify(text: str, maxlen: int = 50) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:maxlen].strip("-")


def platform_for(c: Collected) -> tuple[str, str]:
    if c.kind == "swos":
        return "SwOS", "swos"
    major = c.version.split(".")[0] if c.version else ""
    name = f"RouterOS {major}".strip()
    return name, slugify(name)


def os_version_for(c: Collected) -> str | None:
    if not c.version:
        return None
    return f"{'SwOS' if c.kind == 'swos' else 'RouterOS'} {c.version}"


def device_body(device: dict, c: Collected, platform_id, type_id, now: str) -> dict:
    """The smallest PATCH for a device and the field names in it (the fact play's
    rule). Serial only from RouterOS (SwOS has none); the device type only while
    it is the placeholder; a custom field the device doesn't have is skipped."""
    body: dict = {}
    fields: list[str] = []
    if c.kind == "routeros" and c.serial and device.get("serial") != c.serial[:50]:
        body["serial"] = c.serial[:50]
        fields.append("serial")
    if platform_id is not None and (device.get("platform") or {}).get("id") != platform_id:
        body["platform"] = platform_id
        fields.append("platform")
    if type_id is not None and (device.get("device_type") or {}).get("slug") == PLACEHOLDER_TYPE:
        body["device_type"] = type_id
        fields.append("device_type")
    have = device.get("custom_fields") or {}
    cf = {}
    osv = os_version_for(c)
    if osv and "os_version" in have and have["os_version"] != osv:
        cf["os_version"] = osv
        fields.append("custom_fields.os_version")
    if fields and "facts_updated" in have:
        cf["facts_updated"] = now
        fields.append("custom_fields.facts_updated")
    if cf:
        body["custom_fields"] = cf
    return {"body": body, "fields": fields}


def interface_body(iface: dict, port: Port) -> dict:
    body = {}
    if port.enabled is not None and iface.get("enabled") != port.enabled:
        body["enabled"] = port.enabled
    if port.speed_kbps and iface.get("speed") != port.speed_kbps:
        body["speed"] = port.speed_kbps
    return body


def cable_ends(cable: dict) -> frozenset:
    """The interface ids a cable joins (both sides)."""
    ids = set()
    for side in ("a_terminations", "b_terminations"):
        for t in cable.get(side) or []:
            if t.get("object_type") == "dcim.interface":
                ids.add(t.get("object_id"))
            else:
                ids.add(("other", t.get("object_type"), t.get("object_id")))
    return frozenset(ids)


def cable_tagged(cable: dict) -> bool:
    return any(t.get("slug") == CABLE_TAG for t in cable.get("tags") or [])


@dataclass
class Action:
    kind: str
    name: str


KINDS = (
    "device-update", "interface-create", "interface-update", "cable-create", "cable-replace",
    "cable-miss", "cable-remove", "seen-interfaces", "device-failed", "skipped", "ambiguous",
)
NAMED = ("device-update", "interface-create", "cable-create", "cable-replace", "cable-remove", "cable-miss", "device-failed", "skipped", "ambiguous")


class Collector:
    def __init__(self, nb, check: bool, now: str, miss_limit: int = DEFAULT_MISS_LIMIT):
        self.nb, self.check, self.now, self.miss_limit = nb, check, now, miss_limit
        self.actions: list[Action] = []
        self.warnings: list[str] = []
        self.errors = 0  # NetBox refusals (a 4xx): the device or link is skipped, the run goes on
        self.deleted: set[int] = set()  # cables already deleted this run

    def attempt(self, label: str, fn) -> bool:
        """Run one device's or link's writes; a NetBox error skips only that one."""
        try:
            fn()
            return True
        except SystemExit as e:
            self.errors += 1
            self.note("device-failed", f"{label}: {e}")
            return False

    def delete_cable(self, cab_id: int) -> None:
        if cab_id in self.deleted:
            return
        self.deleted.add(cab_id)
        self.write("DELETE", f"dcim/cables/{cab_id}/")

    def note(self, kind: str, name: str):
        self.actions.append(Action(kind, safe_label(name)))

    def write(self, method: str, path: str, body: dict | None = None) -> dict:
        """Send unless --check. A planned create answers with no id."""
        if self.check:
            return {"id": None}
        if method == "POST":
            return self.nb.post(path, body)
        if method == "PATCH":
            return self.nb.patch(path, body)
        return self.nb.delete(path)

    # lookups the token may need to create: platform, manufacturer, device type
    def ensure(self, path: str, have: list[dict], key: str, body: dict) -> int | None:
        for o in have:
            if o.get(key) == body[key]:
                return o["id"]
        new_id = self.write("POST", path, body)["id"]
        have.append({**body, "id": new_id})  # the next device must find it, not POST it again
        return new_id

    def run(self, devices: list[dict], collected: dict[str, Collected], failed: set[str]) -> None:
        nb = self.nb
        for name in sorted(failed):
            self.note("device-failed", name)
        platforms = nb.list("dcim/platforms/")
        mfrs = nb.list("dcim/manufacturers/")
        types = nb.list("dcim/device-types/")
        macs = nb.list("dcim/mac-addresses/")
        all_cables = nb.list("dcim/cables/")
        by_name = {d["name"]: d for d in devices}
        iface_by = {}  # (device, port) -> interface object
        iface_id = {}  # interface id -> object (every device's: hosts are placed on theirs)
        id_to_name = {d["id"]: d["name"] for d in devices}
        for i in nb.list("dcim/interfaces/"):
            iface_id[i["id"]] = i
            dn = id_to_name.get((i.get("device") or {}).get("id"))
            if dn in collected:
                iface_by[(dn, i["name"])] = i

        # 1. devices
        def one_device(name: str):
            c, dev = collected[name], by_name[name]
            pname, pslug = platform_for(c)
            pid = self.ensure("dcim/platforms/", platforms, "slug", {"name": pname, "slug": pslug})
            tid = None
            if (dev.get("device_type") or {}).get("slug") == PLACEHOLDER_TYPE and c.model:
                mid = self.ensure("dcim/manufacturers/", mfrs, "slug", {"name": MANUFACTURER[0], "slug": MANUFACTURER[1]})
                tid = self.ensure("dcim/device-types/", types, "slug", {"manufacturer": mid, "model": c.model, "slug": slugify(c.model)})
            patch = device_body(dev, c, pid, tid, self.now)
            if patch["body"]:
                self.note("device-update", name)
                self.write("PATCH", f"dcim/devices/{dev['id']}/", patch["body"])

        for name in sorted(collected):
            self.attempt(name, lambda name=name: one_device(name))

        # 2. interfaces
        def one_port(name: str, pn: str, port: Port):
            have = iface_by.get((name, pn))
            if have is None:
                self.note("interface-create", f"{name}:{pn}")
                body = {"device": by_name[name]["id"], "name": pn, "type": "other"}
                if port.enabled is not None:
                    body["enabled"] = port.enabled
                if port.speed_kbps:
                    body["speed"] = port.speed_kbps
                iface_by[(name, pn)] = {"id": self.write("POST", "dcim/interfaces/", body)["id"], "name": pn, "custom_fields": {}}
            else:
                body = interface_body(have, port)
                if body:
                    self.actions.append(Action("interface-update", f"{name}:{pn}"))
                    self.write("PATCH", f"dcim/interfaces/{have['id']}/", body)

        for name in sorted(collected):
            for pn, port in sorted(collected[name].ports.items()):
                self.attempt(f"{name}:{pn}", lambda a=(name, pn, port): one_port(*a))

        # 3. cabling
        res = analyse(collected)
        for line in res.ambiguous:
            self.note("ambiguous", line)
        self.cables(res, collected, failed, iface_by, all_cables)

        # 4. hosts: recorded on the switch's own edge port, never on the host
        known = {}  # MAC -> dcim interface id, or "vm:<id>" for a VM interface
        for m in macs:
            ao = m.get("assigned_object") or {}
            if ao.get("id") is None:
                continue
            if m.get("assigned_object_type") == "dcim.interface":
                known[norm_mac(m["mac_address"])] = ao["id"]
            elif m.get("assigned_object_type") == "virtualization.vminterface":
                known[norm_mac(m["mac_address"])] = f"vm:{ao['id']}"
        placement = place_hosts(collected, res, {k: str(v) for k, v in known.items()})
        for n in placement.notes:
            self.note("skipped", n)
        if not self.nb.list("extras/custom-fields/", name=CF_SEEN):
            self.warnings.append(f"custom field {CF_SEEN} does not exist on interfaces; no host placement is recorded")
            return
        own_ids = {i["id"] for i in iface_by.values() if i.get("id") is not None}
        by_port = defaultdict(set)  # switch port -> host interface ids seen there
        for mac, ep in placement.placed.items():
            iid = known.get(mac)
            if isinstance(iid, int) and iid not in own_ids and iid in iface_id:  # unknown MACs are discovery's
                by_port[(ep.dev, ep.port)].add(iid)
        placed_ids = {i: p for p, ids in by_port.items() for i in ids}
        for (dev, port), have in sorted(iface_by.items()):
            if have.get("id") is None or dev not in collected:
                continue
            cur = {x["id"] if isinstance(x, dict) else x for x in (have.get("custom_fields") or {}).get(CF_SEEN) or []}
            # seen now: add; seen on another port now: it moved, drop it here; aged out: keep
            want = (cur | by_port.get((dev, port), set())) - {i for i, p in placed_ids.items() if p != (dev, port)}
            if want == cur:
                continue
            self.actions.append(Action("seen-interfaces", f"{dev}:{port}"))
            self.attempt(f"{dev}:{port}", lambda have=have, want=want: self.write(
                "PATCH", f"dcim/interfaces/{have['id']}/", {"custom_fields": {CF_SEEN: sorted(want)}}))

    def cables(self, res: Analysis, collected, failed, iface_by, all_cables):
        nb_ids = {k: v.get("id") for k, v in iface_by.items()}
        ours = {v["id"]: k for k, v in iface_by.items() if v.get("id") is not None}
        by_end = defaultdict(list)  # interface id -> cables on it
        for cab in all_cables:
            for e in cable_ends(cab):
                by_end[e].append(cab)
        have_cf = bool(self.nb.list("extras/custom-fields/", name=CF_MISSES))
        if not have_cf:
            self.warnings.append(f"custom field {CF_MISSES} does not exist on cables; discovered cables are never removed")
        observed_ids = set()
        sees = _sees(collected)

        def one_link(link, how):
            a, b = sorted(link, key=lambda e: e.label())
            ia, ib = nb_ids.get((a.dev, a.port)), nb_ids.get((b.dev, b.port))
            label = f"{a.label()} <-> {b.label()}"
            if (a.dev, a.port) not in nb_ids or (b.dev, b.port) not in nb_ids:
                self.note("skipped", f"{label}: interface unknown")
                return
            if ia is None or ib is None:  # --check: an interface this run would create
                self.note("cable-create", label)
                return
            ids = frozenset((ia, ib))
            clash = [c for e in ids for c in by_end.get(e, [])]
            same = [c for c in clash if cable_ends(c) == ids]
            if same:
                cab = same[0]
                observed_ids.add(cab["id"])
                if cable_tagged(cab) and (cab.get("custom_fields") or {}).get(CF_MISSES):
                    self.write("PATCH", f"dcim/cables/{cab['id']}/", {"custom_fields": {CF_MISSES: 0}})
                return  # untagged: the owner's, and right
            if [c for c in clash if not cable_tagged(c)]:
                self.note("skipped", f"{label}: an untagged cable is on one end")
                return
            for cab in {c["id"]: c for c in clash}.values():  # tagged, different peer: ours to replace
                observed_ids.add(cab["id"])
                self.note("cable-replace", label)
                self.delete_cable(cab["id"])
            self.note("cable-create", label)
            term = lambda i: [{"object_type": "dcim.interface", "object_id": i}]  # noqa: E731
            body = {"a_terminations": term(ia), "b_terminations": term(ib), "status": "connected",
                    "tags": [{"slug": CABLE_TAG}], "description": f"discovered ({how})"}
            if have_cf:
                body["custom_fields"] = {CF_MISSES: 0}
            self.write("POST", "dcim/cables/", body)

        for link, how in sorted(res.links.items(), key=lambda x: sorted(e.label() for e in x[0])):
            self.attempt(" <-> ".join(sorted(e.label() for e in link)), lambda link=link, how=how: one_link(link, how))

        # A tagged cable between two collected devices that nothing saw this run. A
        # MAC aging out of a quiet switch's table is not evidence against a link, so
        # a miss counts only when the evidence is contradicted: an end port is down,
        # or an end port's table shows another collected device but not the peer.
        def contradicted(ends) -> bool:
            for (d, p), (od, _) in ((ends[0], ends[1]), (ends[1], ends[0])):
                port = collected[d].ports.get(p)
                if port is not None and port.up is False:
                    return True
                seen_here = sees[d].get(p, set())
                if seen_here and od not in seen_here:
                    return True
            return False

        for cab in all_cables:
            if not cable_tagged(cab) or cab["id"] in observed_ids or cab["id"] in self.deleted:
                continue
            ends = [ours.get(e) for e in cable_ends(cab)]
            if len(ends) != 2 or None in ends:
                continue  # an end isn't ours: not the collector's to judge
            if any(d in failed or d not in collected for d, _ in ends):
                continue  # a device was unreachable: never a miss
            if any(Endpoint(d, p) in res.undecided for d, p in ends):
                continue  # something unresolved on a port: no verdict
            label = " <-> ".join(sorted(f"{d}:{p}" for d, p in ends))
            if not have_cf or CF_MISSES not in (cab.get("custom_fields") or {}):
                continue  # no counter, no removal (warned above)
            if not contradicted(ends):
                continue  # just not seen (an aged-out MAC): keep it, count nothing
            misses = int(cab["custom_fields"].get(CF_MISSES) or 0) + 1
            if misses >= self.miss_limit:
                self.note("cable-remove", label)
                self.attempt(label, lambda cab=cab: self.delete_cable(cab["id"]))
            else:
                self.note("cable-miss", f"{label} ({misses}/{self.miss_limit})")
                self.attempt(label, lambda cab=cab, m=misses: self.write("PATCH", f"dcim/cables/{cab['id']}/", {"custom_fields": {CF_MISSES: m}}))


def report(actions: list[Action], warnings: list[str], check: bool, found: int) -> str:
    counts = Counter(a.kind for a in actions)
    lines = [("planned" if check else "done") + f": devices={found}, " + ", ".join(f"{k}={counts.get(k, 0)}" for k in KINDS)]
    for kind in NAMED:
        names = sorted(a.name for a in actions if a.kind == kind)
        if names:
            lines.append(f"{kind}: " + "; ".join(names))
    lines += [f"warning: {w}" for w in warnings]
    return "\n".join(lines)


def select_devices(nb) -> list[dict]:
    """Active devices tagged network-collector with a kind tag and a primary IPv4.
    Fails if the selector tag doesn't exist or nothing is selected."""
    if not nb.list("extras/tags/", slug=SELECTOR_TAG):
        raise SystemExit(f"tag {SELECTOR_TAG} does not exist in NetBox (apply the netbox stack); refusing to guess the devices")
    out = []
    for d in nb.list("dcim/devices/", tag=SELECTOR_TAG):
        slugs = {t["slug"] for t in d.get("tags") or []}
        kinds = [k for k in KIND_TAGS if KIND_TAGS[k] in slugs]
        ip = ((d.get("primary_ip4") or {}).get("address") or "").split("/")[0]
        why = ("not active" if (d.get("status") or {}).get("value") != "active"
               else "needs exactly one of the tags swos or routeros" if len(kinds) != 1
               else "no primary IPv4" if not ip else "")
        d["_kind"], d["_host"], d["_skip"] = (kinds[0] if len(kinds) == 1 else ""), ip, why
        out.append(d)
    if not [d for d in out if not d["_skip"]]:
        raise SystemExit(f"no usable device carries the tag {SELECTOR_TAG} (active, with a primary IPv4 and the tag swos or routeros)")
    return out


def gather(selected: list[dict], community: str, password: str, pins: dict[str, str], fallback: str,
           swos=collect_swos, ros=collect_routeros) -> tuple[dict[str, Collected], set[str]]:
    got, failed = {}, set()
    for d in selected:
        name = d["name"]
        if d["_skip"]:
            failed.add(name)
            print(f"{safe_label(name)}: skipped ({d['_skip']})", file=sys.stderr)
            continue
        try:
            if d["_kind"] == "swos":
                got[name] = swos(name, d["_host"], community)
            else:
                got[name] = ros(name, d["_host"], password, disc.norm_fingerprint(fingerprint_for(d["_host"], pins, fallback)))
        except Exception as e:  # never echo the text: it could carry request details
            failed.add(name)
            print(f"{safe_label(name)}: failed ({type(e).__name__})", file=sys.stderr)
    return got, failed


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true", help="plan only; write nothing")
    ap.add_argument("--miss-limit", type=int, default=int(os.environ.get("NETWORK_MISS_LIMIT", DEFAULT_MISS_LIMIT)),
                    help="consecutive runs a discovered cable may go unseen before it is removed")
    args = ap.parse_args(argv)
    token = os.environ.get("NETBOX_NETWORK_TOKEN", "")
    if not token:
        raise SystemExit("NETBOX_NETWORK_TOKEN must be set")
    nb = NB(os.environ.get("NETBOX_URL", "https://netbox.rtrox.io"), token)
    selected = select_devices(nb)
    kinds = {d["_kind"] for d in selected if not d["_skip"]}
    community = os.environ.get("SWOS_SNMP_COMMUNITY", "")
    password = os.environ.get("ROUTEROS_NETBOX_RO", "")
    if "swos" in kinds and not community:
        raise SystemExit("SWOS_SNMP_COMMUNITY must be set")
    if "routeros" in kinds and not password:
        raise SystemExit("ROUTEROS_NETBOX_RO must be set")
    pins = parse_fingerprints(os.environ.get("ROUTEROS_TLS_FINGERPRINTS", ""))
    got, failed = gather(selected, community, password, pins, os.environ.get("ROUTEROS_TLS_FINGERPRINT", ""))
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    c = Collector(nb, args.check, now, args.miss_limit)
    c.run([d for d in selected], got, failed)
    print(report(c.actions, c.warnings, args.check, len(selected)))
    return 1 if failed or c.errors else 0


if __name__ == "__main__":
    sys.exit(main())
