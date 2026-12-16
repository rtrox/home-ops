#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["dnspython>=2.7", "pyyaml>=6"]
# ///
"""Completeness gate for the internal rtrox.io zone (migration phase 5).

Rerun it before each forwarding change: a Cloudflare record added later and
missing from Knot becomes NXDOMAIN for every client once Blocky forwards.

Once Blocky forwards rtrox.io to Knot, any name Knot lacks is NXDOMAIN for every
client, so this is strict: a record of the public Cloudflare zone that Knot
can't answer is a FAIL, and a lookup that errors or times out is a FAIL too.

Read-only: GETs the Cloudflare API with the read-only CI token (Doppler
tf-at-home/ci, key CLOUDFLARE_DNS_TOKEN) and sends unsigned queries to Knot.
Prints names and types only, never record values or the token.

--inventory is a second, separate check (no Cloudflare token): since the public
cleanup (#2531) the public zone holds no private names, so the comparison above
no longer covers them. It builds the names the Terraform stacks write into Knot
from inventory/hosts.yaml and sites.yaml and requires every server to answer each
name with exactly that address set: the hosts' dns_name A records and
knot-primary (dns stack), the apex (envoy-external's address), the NAS service
names (kopia, s3, garage-admin, metrics .nas, all at nas.rtrox.io's app_address;
truenas stack) and mini (the three control-plane nodes; clusters/mini stack).
Keep the lists in this function in step with those stacks' internal_*.tf files.
Names a stack builds from outside the inventory (ztnet, the mail records,
Kubernetes route hostnames) are not covered.

Servers: every --server host:port (repeatable) must answer authoritatively (aa)
and agree on the SOA serial with each other and with the primary
172.21.99.5:53 when that answers an unsigned SOA query (if it refuses, a note
is printed and nothing fails). Every record is checked against every server.

Rules per (name, type) in Cloudflare:
  A      needs an A answer (an in-zone CNAME chain in the same response counts).
  AAAA   needs an AAAA, unless the content is a 100:: placeholder or the record
         is proxied, where an A is enough.
  CNAME  accepts an A or an AAAA. A CNAME to another zone, unproxied: Knot must
         hold that CNAME; WARN if the name has an underscore label (DKIM and the
         like, only TXT-style consumers look them up), otherwise FAIL, because
         Blocky doesn't chase it and stub resolvers fail.
  other  Knot must return that type with every rdata Cloudflare has (compared
         normalized). Extra rdata in Knot is a WARN.
"""
import argparse
import json
import random
import re
import string
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

import yaml

import dns.flags
import dns.message
import dns.query
import dns.rcode
import dns.rdatatype

ZONE = "rtrox.io"
REPO = __import__("pathlib").Path(__file__).resolve().parents[2]
TOKEN_PROJECT, TOKEN_CONFIG, TOKEN_KEY = "tf-at-home", "ci", "CLOUDFLARE_DNS_TOKEN"

# Default secondaries (addresses from inventory/hosts.yaml): dns-a1, ns1, ns2,
# ns3, ns4.
# Mini's knot-secondary (172.19.32.203:53) is left out: its
# loadBalancerSourceRanges block the laptop. Add it with --server from a host
# it allows.
DEFAULT_SERVERS = [
    "172.21.99.1:8053",
    "172.30.99.1:8053",
    "172.30.99.2:8053",
    "172.21.99.3:8053",
    "172.21.99.4:8053",
]
PRIMARY = ("172.21.99.5", 53)

# Explicit skips: (reason, predicate(name, type, [contents])). Printed as SKIP.
SKIPS = [
    # Knot's apex NS is its own (knot_zone_ns); Cloudflare's NS are the public
    # nameservers, which the internal zone must not mirror. SOA is never listed.
    ("apex NS (Knot has its own)", lambda n, t, c: n == ZONE and t == "NS"),
    # Certificate DNS-01 challenges are only ever public.
    ("ACME challenge", lambda n, t, c: n.startswith("_acme-challenge")),
    # The public external-dns's registry TXTs (txtPrefix k8s.) are its own
    # bookkeeping; the internal instance keeps its own, same prefix.
    (
        "public external-dns registry TXT",
        lambda n, t, c: t == "TXT"
        and n.startswith("k8s.")
        and all("heritage=external-dns" in x for x in c),
    ),
]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def die(msg):
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(2)


def cf_get(path, token, params=None):
    url = "https://api.cloudflare.com/client/v4" + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    try:
        with OPENER.open(req, timeout=30) as r:
            body = json.load(r)
    except urllib.error.HTTPError as e:
        die(f"Cloudflare API {path}: HTTP {e.code}")
    except Exception as e:  # never include headers
        die(f"Cloudflare API {path}: {type(e).__name__}")
    if not body.get("success"):
        die(f"Cloudflare API {path}: success=false")
    return body


def cf_records(token):
    zones = cf_get("/zones", token, {"name": ZONE})["result"]
    if len(zones) != 1:
        die(f"expected one {ZONE} zone, found {len(zones)}")
    zid = zones[0]["id"]
    out, page = [], 1
    while True:
        body = cf_get(
            f"/zones/{zid}/dns_records", token, {"per_page": 100, "page": page}
        )
        out += body["result"]
        if page >= body["result_info"]["total_pages"]:
            if len(out) != body["result_info"]["total_count"]:
                die("Cloudflare listing is incomplete (count mismatch)")
            return out
        page += 1


def unq(s):
    """Decode the escapes dig and Cloudflare use inside a quoted string."""
    s = re.sub(r"\\(\d{3})", lambda m: chr(int(m.group(1))), s)
    return re.sub(r"\\(.)", r"\1", s)


QSTR = r'"(?:[^"\\]|\\.)*"'


def txt_norm(s):
    # Quoted only if the whole value is one or more quoted strings; else raw.
    if not re.fullmatch(rf"\s*{QSTR}(?:\s+{QSTR})*\s*", s):
        return s
    return "".join(unq(p) for p in re.findall(r'"((?:[^"\\]|\\.)*)"', s))


def host(s):
    return s.strip().lower().rstrip(".")


def in_zone(h):
    return h == ZONE or h.endswith("." + ZONE)


def cf_rdata(rec):
    t, c = rec["type"], rec["content"]
    if t == "TXT":
        return txt_norm(c)
    if t == "MX":
        return f"{rec['priority']} {host(c)}"
    if t in ("CNAME", "NS", "PTR"):
        return host(c)
    d = rec.get("data") or {}
    if t == "SRV" and d:
        return f"{d['priority']} {d['weight']} {d['port']} {host(d['target'])}"
    if t == "CAA" and d:
        return f"{d['flags']} {d['tag'].lower()} {unq(d['value'])}"
    return " ".join(c.lower().split())


def knot_rdata(t, r):
    if t == "TXT":
        return txt_norm(r)
    if t == "MX":
        p, tgt = r.split(None, 1)
        return f"{p} {host(tgt)}"
    if t in ("CNAME", "NS", "PTR"):
        return host(r)
    if t == "SRV":
        p, w, po, tgt = r.split(None, 3)
        return f"{p} {w} {po} {host(tgt)}"
    if t == "CAA":
        f, tag, val = r.split(None, 2)
        return f"{f} {tag.lower()} {txt_norm(val)}"
    return " ".join(r.lower().split())


def split_server(s):
    h, _, p = s.rpartition(":")
    return (h, int(p)) if h else (s, 53)


def query(server, name, rtype):
    """Returns (rcode text or ERROR, aa flag, [(owner, type, rdata)])."""
    try:
        q = dns.message.make_query(name, rtype)
        q.flags &= ~dns.flags.RD
        r = dns.query.udp(q, server[0], port=server[1], timeout=3)
        if r.flags & dns.flags.TC:
            r = dns.query.tcp(q, server[0], port=server[1], timeout=5)
    except Exception:
        return "ERROR", False, []
    ans = []
    for rrset in r.answer:
        for rd in rrset:
            ans.append(
                (host(rrset.name.to_text()), dns.rdatatype.to_text(rrset.rdtype), rd.to_text())
            )
    return dns.rcode.to_text(r.rcode()), bool(r.flags & dns.flags.AA), ans


def serial(server):
    """SOA serial if the answer is authoritative, else the rcode or None."""
    st, aa, ans = query(server, ZONE, "SOA")
    soa = [r for _, t, r in ans if t == "SOA"]
    if st == "NOERROR" and aa and soa:
        return int(soa[0].split()[2])
    return st


def probe_name(name):
    # A wildcard answers any label, so probe it the way a client would.
    if name.startswith("*."):
        return "gate-probe-" + "".join(random.choices(string.ascii_lowercase, k=6)) + name[1:]
    return name


def check_record(server, name, rtype, recs):
    """Returns (level, note) for one record set against one server."""
    q = probe_name(name)
    proxied = any(r.get("proxied") for r in recs)
    notes = ["proxied"] if proxied else []
    if (
        rtype == "CNAME"
        and not proxied
        and any(not in_zone(host(r["content"])) for r in recs)
    ):
        st, _, ans = query(server, q, "CNAME")
        have = {host(r) for _, t, r in ans if t == "CNAME"}
        if st != "NOERROR" or not {host(r["content"]) for r in recs} <= have:
            return "FAIL", f"CNAME lookup {st}, target missing"
        # Only names with an underscore label (e.g. _domainkey), which TXT
        # consumers look up, not hostnames.
        if re.search(r"(^|\.)_", name):
            return "WARN", "CNAME target outside rtrox.io, not chased by Blocky"
        return "FAIL", "CNAME target outside rtrox.io: Blocky doesn't chase it"
    if rtype in ("A", "AAAA", "CNAME"):
        placeholder = any(re.fullmatch(r"0*100::0*", r["content"]) for r in recs)
        if placeholder:
            notes.append("placeholder content")
        if rtype == "A":
            need = ["A"]
        elif rtype == "AAAA":
            need = ["A", "AAAA"] if (placeholder or proxied) else ["AAAA"]
        else:
            need = ["A", "AAAA"]
        found = {}
        for qt in ("A", "AAAA"):
            st, _, ans = query(server, q, qt)
            if st != "NOERROR":
                return "FAIL", f"{qt} lookup {st}"
            found[qt] = any(t == qt for _, t, _ in ans)
        if not any(found[t] for t in need):
            return "FAIL", f"no {'/'.join(need)} answer"
        return "PASS", "; ".join(notes)
    st, _, ans = query(server, q, rtype)
    if st != "NOERROR":
        return "FAIL", f"lookup {st}"
    have = {knot_rdata(rtype, r) for _, t, r in ans if t == rtype}
    want = {cf_rdata(r) for r in recs}
    if not want <= have:
        return "FAIL", f"{len(want - have)} of {len(want)} rdata missing"
    if have - want:
        return "WARN", "Knot has extra rdata"
    return "PASS", "; ".join(notes)


def expected_names():
    """{name: set(addresses)} the Terraform stacks write into Knot, from the
    inventory. Mirrors dns/internal_zone.tf, truenas/internal_records.tf and
    clusters/mini/internal_records.tf."""
    hosts_doc = yaml.safe_load((REPO / "inventory/hosts.yaml").read_text())
    sites_doc = yaml.safe_load((REPO / "inventory/sites.yaml").read_text())
    hosts = {}
    for group in hosts_doc["all"]["children"].values():
        hosts.update(group.get("hosts") or {})
    want = {}
    # dns stack: every host with an rtrox.io dns_name and an address, plus
    # knot-primary (no dns_name; looked up by its inventory name).
    for h in hosts.values():
        h = h or {}
        n = h.get("dns_name")
        if n and n.endswith("." + ZONE) and h.get("address"):
            want.setdefault(n, set()).add(h["address"])
        # A host's BMC: <first label of dns_name>-bmc, at its bmc_address.
        if n and n.endswith("." + ZONE) and n != ZONE and h.get("bmc_address"):
            want.setdefault(f"{n.split('.')[0]}-bmc.{ZONE}", set()).add(h["bmc_address"])
    want.setdefault(f"knot-primary.{ZONE}", set()).add(hosts[f"knot-primary.{ZONE}"]["address"])
    # dns stack: the apex A record at envoy-external.
    pools = sites_doc["sites"]["apartment"]["loadbalancer_pools"]
    want[ZONE] = {pools["mini"]["reserved"]["envoy-external"]["address"]}
    # truenas stack: the NAS's service names, at nas.rtrox.io's app_address.
    app = hosts[f"nas.{ZONE}"]["app_address"]
    for n in ("kopia", "s3", "garage-admin", "metrics"):
        want[f"{n}.nas.{ZONE}"] = {app}
    # clusters/mini stack: mini.rtrox.io, one A per control-plane node.
    want[f"mini.{ZONE}"] = {hosts[f"node0{i}.mini.{ZONE}"]["address"] for i in (1, 2, 3)}
    return want


def check_inventory(servers, label, emit):
    want = expected_names()
    for name, addrs in sorted(want.items()):
        worst, notes = "PASS", []
        for sv in servers:
            st, _, ans = query(sv, name, "A")
            have = {r for _, t, r in ans if t == "A"}
            if st != "NOERROR":
                level, note = "FAIL", f"A lookup {st}"
            elif have != addrs:
                level, note = "FAIL", f"{len(addrs - have)} address(es) missing, {len(have - addrs)} unexpected"
            else:
                continue
            worst = level
            notes.append(note if len(servers) == 1 else f"{label(sv)}: {note}")
        emit(worst, name, "A", "; ".join(dict.fromkeys(notes)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--inventory", action="store_true",
                    help="check the names the Terraform stacks write from the inventory "
                    "(exact addresses) instead of the public Cloudflare zone")
    ap.add_argument("--server", action="append", metavar="HOST[:PORT]",
                    help="repeatable; replaces the defaults")
    a = ap.parse_args()
    servers = [split_server(s) for s in (a.server or DEFAULT_SERVERS)]

    def label(sv):
        return f"{sv[0]}:{sv[1]}"

    counts = {"PASS": 0, "FAIL": 0, "WARN": 0, "SKIP": 0}

    def emit(level, name, rtype, note=""):
        counts[level] += 1
        print(f"{level:4} {name} {rtype}" + (f"  ({note})" if note else ""))

    # Preflight: an authoritative (aa) SOA from each server, serials agreeing.
    serials = {}
    for sv in servers:
        v = serial(sv)
        if not isinstance(v, int):
            die(f"{label(sv)} doesn't answer authoritatively for {ZONE} (SOA: {v})")
        serials[label(sv)] = v
    ps = serial(PRIMARY)
    if isinstance(ps, int):
        serials[label(PRIMARY)] = ps
    else:
        print(f"note: primary {label(PRIMARY)} gave no authoritative SOA ({ps}); serial not compared")
    if len(set(serials.values())) > 1:
        for k in serials:
            emit("FAIL", k, "SOA", "serial differs between servers")

    if a.inventory:
        check_inventory(servers, label, emit)
        print(
            "summary: " + " ".join(f"{k}={v}" for k, v in counts.items())
            + f" (servers {', '.join(label(s) for s in servers)})"
        )
        sys.exit(1 if counts["FAIL"] else 0)

    tok = subprocess.run(
        ["doppler", "secrets", "get", TOKEN_KEY, "-p", TOKEN_PROJECT,
         "-c", TOKEN_CONFIG, "--plain"],
        capture_output=True, text=True,
    )
    token = tok.stdout.strip()
    if tok.returncode != 0 or not token:
        die(f"couldn't read {TOKEN_KEY} from Doppler {TOKEN_PROJECT}/{TOKEN_CONFIG}")

    groups = {}  # (name, type) -> [records]
    for r in cf_records(token):
        groups.setdefault((host(r["name"]), r["type"]), []).append(r)
    if not groups:
        die("Cloudflare returned no records")

    rank = {"PASS": 0, "WARN": 1, "FAIL": 2}
    for (name, rtype), recs in sorted(groups.items()):
        contents = [r["content"] for r in recs]
        skip = next((why for why, pred in SKIPS if pred(name, rtype, contents)), None)
        if skip:
            emit("SKIP", name, rtype, skip)
            continue
        worst, notes = "PASS", []
        for sv in servers:
            level, note = check_record(sv, name, rtype, recs)
            if rank[level] > rank[worst]:
                worst = level
            if note:
                notes.append(note if len(servers) == 1 else f"{label(sv)}: {note}")
        emit(worst, name, rtype, "; ".join(dict.fromkeys(notes)))

    print(
        "summary: " + " ".join(f"{k}={v}" for k, v in counts.items())
        + f" (servers {', '.join(label(s) for s in servers)})"
    )
    if "172.19.32.203:53" not in [label(s) for s in servers]:
        print(
            "note: mini's knot-secondary (172.19.32.203:53) not checked: its "
            "loadBalancerSourceRanges refuse the laptop; check it with "
            "--server 172.19.32.203:53 from an allowed host"
        )
    if counts["PASS"] == 0:
        print("error: nothing passed", file=sys.stderr)
        sys.exit(1)
    sys.exit(1 if counts["FAIL"] else 0)


if __name__ == "__main__":
    main()
