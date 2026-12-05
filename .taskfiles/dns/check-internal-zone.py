#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Completeness gate for the internal rtrox.io zone (migration phase 5).

Once Blocky forwards rtrox.io to Knot, any name Knot lacks is NXDOMAIN for every
client, so this is strict: a record of the public Cloudflare zone that Knot
can't answer is a FAIL, and a lookup that errors or times out is a FAIL too.

Read-only: GETs the Cloudflare API with the read-only CI token (Doppler
tf-at-home/ci, key CLOUDFLARE_DNS_TOKEN) and sends unsigned queries to Knot.
Prints names and types only, never record values or the token.

Rules per (name, type) in Cloudflare:
  A / AAAA / CNAME   Knot must answer A or AAAA for the name with an address
                     (a CNAME chain must end in one within the same response).
                     WARN if an internal CNAME points outside rtrox.io (Blocky's
                     conditional forward doesn't chase it). An unproxied CNAME
                     to another zone (DKIM) is checked as that CNAME instead,
                     and is always a WARN when it passes.
  everything else    Knot must return that type with every rdata Cloudflare has
                     (compared normalized). Extra rdata in Knot is a WARN.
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

ZONE = "rtrox.io"
TOKEN_PROJECT, TOKEN_CONFIG, TOKEN_KEY = "tf-at-home", "ci", "CLOUDFLARE_DNS_TOKEN"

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


def die(msg):
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(2)


def cf_get(path, token, params=None):
    url = "https://api.cloudflare.com/client/v4" + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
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
            return out
        page += 1


def unq(s):
    """Decode the escapes dig and Cloudflare use inside a quoted string."""
    s = re.sub(r"\\(\d{3})", lambda m: chr(int(m.group(1))), s)
    return re.sub(r"\\(.)", r"\1", s)


def txt_norm(s):
    parts = re.findall(r'"((?:[^"\\]|\\.)*)"', s)
    return "".join(unq(p) for p in parts) if parts else s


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


def query(server, port, name, rtype):
    """Returns (status, [(owner, type, rdata)]); status is dig's rcode or ERROR."""
    p = subprocess.run(
        ["dig", f"@{server}", "-p", str(port), "+norecurse", "+time=3", "+tries=2",
         "+noall", "+comments", "+answer", name, rtype],
        capture_output=True, text=True,
    )
    m = re.search(r"status: (\w+)", p.stdout)
    if p.returncode != 0 or not m:
        return "ERROR", []
    ans = []
    for line in p.stdout.splitlines():
        if line.startswith(";") or not line.strip():
            continue
        f = line.split(None, 4)
        if len(f) == 5:
            ans.append((host(f[0]), f[3].upper(), f[4]))
    return m.group(1), ans


def probe_name(name):
    # A wildcard answers any label, so probe it the way a client would.
    if name.startswith("*."):
        return "gate-probe-" + "".join(random.choices(string.ascii_lowercase, k=6)) + name[1:]
    return name


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", default="172.21.99.1")
    ap.add_argument("--port", default="8053")
    a = ap.parse_args()

    st, ans = query(a.server, a.port, ZONE, "SOA")
    if st != "NOERROR" or not ans:
        die(f"{a.server}:{a.port} doesn't serve {ZONE} (SOA lookup: {st})")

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

    counts = {"PASS": 0, "FAIL": 0, "WARN": 0, "SKIP": 0}

    def emit(level, name, rtype, note=""):
        counts[level] += 1
        print(f"{level:4} {name} {rtype}" + (f"  ({note})" if note else ""))

    for (name, rtype), recs in sorted(groups.items()):
        contents = [r["content"] for r in recs]
        skip = next((why for why, pred in SKIPS if pred(name, rtype, contents)), None)
        if skip:
            emit("SKIP", name, rtype, skip)
            continue
        q = probe_name(name)
        notes = []
        if any(r.get("proxied") for r in recs):
            notes.append("proxied")
        ext_cname = (
            rtype == "CNAME"
            and not any(r.get("proxied") for r in recs)
            and any(not in_zone(host(r["content"])) for r in recs)
        )
        if ext_cname:
            # An unproxied CNAME to another zone (DKIM keys and the like) is
            # never resolved to an address here: Knot must hold the same CNAME.
            st, ans = query(a.server, a.port, q, "CNAME")
            have = {host(r) for _, t, r in ans if t == "CNAME"}
            want = {host(r["content"]) for r in recs}
            if st != "NOERROR" or not want <= have:
                emit("FAIL", name, rtype, f"CNAME lookup {st}, target missing in Knot")
            else:
                emit("WARN", name, rtype, "CNAME target outside rtrox.io, not chased by Blocky")
            continue
        if rtype in ("A", "AAAA", "CNAME"):
            if any(re.fullmatch(r"0*100::0*", r["content"]) for r in recs):
                notes.append("placeholder content, any internal address suffices")
            addr, level, why = False, "PASS", ""
            for qt in ("A", "AAAA"):
                st, ans = query(a.server, a.port, q, qt)
                if st != "NOERROR":
                    level, why = "FAIL", f"{qt} lookup {st}"
                    break
                if any(t == qt for _, t, _ in ans):
                    addr = True
                out = [host(r) for _, t, r in ans if t == "CNAME"]
                if any(not in_zone(x) for x in out):
                    if "internal CNAME target outside rtrox.io" not in notes:
                        notes.append("internal CNAME target outside rtrox.io")
                    level = "WARN" if level == "PASS" else level
            if level != "FAIL" and not addr:
                level, why = "FAIL", "no address answer"
            emit(level, name, rtype, "; ".join(([why] if why else []) + notes))
            continue
        st, ans = query(a.server, a.port, q, rtype)
        if st != "NOERROR":
            emit("FAIL", name, rtype, f"lookup {st}")
            continue
        have = {knot_rdata(rtype, r) for _, t, r in ans if t == rtype}
        want = {cf_rdata(r) for r in recs}
        if not want <= have:
            emit("FAIL", name, rtype, f"{len(want - have)} of {len(want)} rdata missing in Knot")
        elif have - want:
            emit("WARN", name, rtype, "; ".join(["Knot has extra rdata"] + notes))
        else:
            emit("PASS", name, rtype, "; ".join(notes))

    print(
        "summary: " + " ".join(f"{k}={v}" for k, v in counts.items())
        + f" (server {a.server}:{a.port})"
    )
    sys.exit(1 if counts["FAIL"] else 0)


if __name__ == "__main__":
    main()
