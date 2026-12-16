#!/usr/bin/env python3
"""Compare two `ansible-inventory --list` outputs: hosts.yaml against NetBox.

`task netbox:inventory-diff` runs `ansible-inventory --list` on
inventory/hosts.yaml and on inventory/netbox.yaml (both load
inventory/group_vars), then this. It prints:
  - hosts that are only in one inventory;
  - group membership differences (transitive: a host in `dns` is in `pis`);
  - every host var that differs between the two or is set on only one side,
    group_vars included, except the IGNORED ones and SCOPED ones outside
    their scope.
A value whose var name looks like a MAC, serial, token, password, secret or
key is never printed, at any depth. Exit 1 when anything differs, 0 when
identical.

Standard library only (tests: tests/test_inventory_diff.py).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

# Groups every inventory has; not compared.
IMPLICIT_GROUPS = {"all", "ungrouped"}

# Never compared: the plugin's own vars (netbox_*), hosts.yaml vars no play
# reads and NetBox keeps elsewhere or not at all (the description; NetBox
# records current addresses only; extra IPs), and Ansible's magic vars.
IGNORED_PREFIXES = ("netbox_",)
IGNORED = {
    # The BMC address from NetBox (the OOB IP); Terraform never reads it.
    "oob_address",
    # hosts.yaml's BMC address (the dns stack names it); compared with NetBox's
    # oob_address in compare() below, not as a same-named var.
    "bmc_address",
    "purpose",
    "moves_to",
    "extra_addresses",
    "inventory_dir",
    "inventory_file",
    "inventory_hostname",
    "inventory_hostname_short",
    "group_names",
    "groups",
    "playbook_dir",
    "omit",
}

# Hosts in these NetBox clusters are not in hosts.yaml on purpose: the cloud
# hosts (the ZTNet droplet, written by Terraform's `network` stack) have a
# public address and no site, VLAN or subnet there. They are listed as
# "expected" and never counted. See docs/NETBOX.md, "Cloud hosts".
NETBOX_ONLY_CLUSTERS = frozenset({"digitalocean-sfo3"})

# Vars compared on some hosts only; every other var is compared on every host.
#   managed          hosts not in `unmanaged` (in either inventory)
#   group:<name>     hosts in that group (in either inventory)
#   value:<v>        hosts where either inventory has the value <v>
SCOPED: dict[str, str] = {
    # NetBox gives unmanaged hosts one, hosts.yaml doesn't; no play connects
    # to them.
    "ansible_host": "managed",
    # Only static-network reads it (the dns_apartment_pis play).
    "vlan": "group:dns_apartment_pis",
    # Only the knot role reads it: unmanaged hosts whose subnet is mini-nodes.
    "subnet": "value:mini-nodes",
}

SENSITIVE = re.compile(r"mac|serial|token|password|passwd|secret|key|user", re.I)
REDACTED = "<redacted>"
MISSING = object()


def ignored(name: str) -> bool:
    return name in IGNORED or name.startswith(IGNORED_PREFIXES)


def unwrap(value):
    """Undo ansible-inventory's JSON marking of untrusted strings.

    Values an inventory plugin loads from an API (all of NetBox's) are never
    templated, and `--list` writes each as {"__ansible_unsafe": "<string>"}.
    """
    if isinstance(value, dict):
        if set(value) == {"__ansible_unsafe"}:
            return value["__ansible_unsafe"]
        return {k: unwrap(v) for k, v in value.items()}
    if isinstance(value, list):
        return [unwrap(v) for v in value]
    return value


class Inventory:
    """Hosts, transitive group membership and host vars of one --list output."""

    def __init__(self, doc: dict):
        self.hostvars: dict[str, dict] = unwrap((doc.get("_meta") or {}).get("hostvars") or {})
        groups = {k: v or {} for k, v in doc.items() if k != "_meta"}
        self.members: dict[str, set[str]] = {}

        def resolve(name: str, seen: frozenset[str]) -> set[str]:
            if name in self.members:
                return self.members[name]
            body = groups.get(name, {})
            out = set(body.get("hosts") or [])
            for child in body.get("children") or []:
                if child not in seen:
                    out |= resolve(child, seen | {child})
            self.members[name] = out
            return out

        for g in groups:
            resolve(g, frozenset({g}))
        self.hosts: set[str] = set(self.hostvars)
        for m in self.members.values():
            self.hosts |= m

    def groups(self) -> set[str]:
        return {g for g in self.members if g not in IMPLICIT_GROUPS}

    def groups_of(self, host: str) -> set[str]:
        return {g for g in self.groups() if host in self.members[g]}

    def var(self, host: str, name: str, default=None):
        return (self.hostvars.get(host) or {}).get(name, default)

    def var_names(self, host: str) -> set[str]:
        return set(self.hostvars.get(host) or {})


def cluster_name(value) -> str:
    """A host's cluster name, whether the plugin gives a name or an object."""
    if isinstance(value, dict):
        value = value.get("name") or value.get("slug") or ""
    return str(value or "")


def redact(value):
    """Drop values under sensitive-looking keys, at any depth."""
    if isinstance(value, dict):
        return {
            k: (REDACTED if SENSITIVE.search(str(k)) else redact(v))
            for k, v in sorted(value.items())
        }
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


def show(name: str, value) -> str:
    if SENSITIVE.search(name):
        return REDACTED
    return json.dumps(redact(value), sort_keys=True)


def in_scope(scope: str, host: str, var: str, a: Inventory, b: Inventory) -> bool:
    if scope == "all":
        return True
    if scope == "managed":
        return host not in a.members.get("unmanaged", set()) or host not in b.members.get(
            "unmanaged", set()
        )
    kind, _, arg = scope.partition(":")
    if kind == "group":
        return host in a.members.get(arg, set()) or host in b.members.get(arg, set())
    if kind == "value":
        return arg in (a.var(host, var), b.var(host, var))
    raise ValueError(f"unknown scope {scope!r} for {var}")


def compare(
    a: Inventory,
    b: Inventory,
    scoped: dict[str, str] = SCOPED,
    expect_only_in_a: set[str] = frozenset(),
    expect_group_diff: set[str] = frozenset(),
    netbox_only_clusters: frozenset[str] = NETBOX_ONLY_CLUSTERS,
) -> dict:
    """Return the differences as plain data (lists sorted).

    Group membership differences of a host in `expect_group_diff` are listed
    under "expected_groups" instead of "groups"; a group whose only
    differences are such hosts is not reported (even if it's missing on one
    side). Its host vars are still compared.
    """
    only_a = sorted(a.hosts - b.hosts - set(expect_only_in_a))
    cloud = {
        h
        for h in b.hosts - a.hosts
        if cluster_name(b.var(h, "netbox_cluster")) in netbox_only_clusters
    }
    only_b = sorted(b.hosts - a.hosts - cloud)
    expected_b = sorted(cloud)
    expected = sorted((a.hosts - b.hosts) & set(expect_only_in_a))
    common = sorted(a.hosts & b.hosts)
    expect_group_diff = set(expect_group_diff)

    groups = []
    expected_groups = []
    for g in sorted(a.groups() | b.groups()):
        if g not in a.members and b.members.get(g, set()) <= cloud:
            continue  # a group only the NetBox-only hosts are in (ztnet)
        ma = a.members.get(g, set()) & set(common)
        mb = b.members.get(g, set()) & set(common)
        if not (g not in a.members or g not in b.members or ma != mb):
            continue
        diff_hosts = (ma ^ mb) & expect_group_diff
        expected_groups += [{"group": g, "host": h, "in": "a" if h in ma else "b"} for h in sorted(diff_hosts)]
        row = {
            "group": g,
            "only_a": sorted(ma - mb - diff_hosts),
            "only_b": sorted(mb - ma - diff_hosts),
            "missing_in": "a" if g not in a.members else "b" if g not in b.members else None,
        }
        if diff_hosts and not row["only_a"] and not row["only_b"]:
            continue
        groups.append(row)

    vars_ = []
    for h in common:
        for name in sorted(a.var_names(h) | b.var_names(h)):
            if ignored(name):
                continue
            if name in scoped and not in_scope(scoped[name], h, name, a, b):
                continue
            va, vb = a.var(h, name, MISSING), b.var(h, name, MISSING)
            if va is MISSING:
                vars_.append({"kind": "only_b", "var": name, "host": h, "b": vb})
            elif vb is MISSING:
                vars_.append({"kind": "only_a", "var": name, "host": h, "a": va})
            elif va != vb:
                vars_.append({"kind": "differ", "var": name, "host": h, "a": va, "b": vb})

    # hosts.yaml's bmc_address against NetBox's OOB IP (oob_address, with its
    # prefix length stripped): the dns stack and the truenas role each read one.
    for h in common:
        va, vb = a.var(h, "bmc_address", MISSING), b.var(h, "oob_address", MISSING)
        if vb is not MISSING and isinstance(vb, str):
            vb = vb.split("/")[0]
        if va == vb:
            continue
        name = "bmc_address (a) vs oob_address (b)"
        if va is MISSING:
            vars_.append({"kind": "only_b", "var": name, "host": h, "b": vb})
        elif vb is MISSING:
            vars_.append({"kind": "only_a", "var": name, "host": h, "a": va})
        else:
            vars_.append({"kind": "differ", "var": name, "host": h, "a": va, "b": vb})

    return {
        "only_a": only_a,
        "only_b": only_b,
        "expected_only_a": expected,
        "expected_only_b": expected_b,
        "expected_groups": expected_groups,
        "groups": groups,
        "vars": vars_,
    }


def report(diff: dict, a_name: str, b_name: str, out=None) -> bool:
    """Print the differences; True if there are any."""
    out = out or sys.stdout
    p = lambda s="": print(s, file=out)  # noqa: E731
    found = False
    if diff["expected_only_a"]:
        p(f"Expected only in {a_name} (ignored): {', '.join(diff['expected_only_a'])}")
    if diff.get("expected_only_b"):
        p(f"Expected only in {b_name} (ignored, NetBox-only clusters): {', '.join(diff['expected_only_b'])}")
    for e in diff.get("expected_groups", []):
        side = a_name if e["in"] == "a" else b_name
        p(f"Expected group difference (ignored): {e['group']}: {e['host']} only in {side}")
    for key, name in (("only_a", a_name), ("only_b", b_name)):
        if diff[key]:
            found = True
            p(f"Hosts only in {name}:")
            for h in diff[key]:
                p(f"  {h}")
    if diff["groups"]:
        found = True
        p("Group membership differs:")
        for g in diff["groups"]:
            if g["missing_in"]:
                missing = a_name if g["missing_in"] == "a" else b_name
                p(f"  {g['group']}: no such group in {missing}")
            for h in g["only_a"]:
                p(f"  {g['group']}: {h} only in {a_name}")
            for h in g["only_b"]:
                p(f"  {g['group']}: {h} only in {b_name}")
    for kind, title in (
        ("only_a", f"Host vars set only in {a_name}:"),
        ("only_b", f"Host vars set only in {b_name}:"),
        ("differ", "Host vars differ:"),
    ):
        rows = [d for d in diff["vars"] if d["kind"] == kind]
        if not rows:
            continue
        found = True
        p(title)
        for d in rows:
            if kind == "differ":
                p(
                    f"  {d['host']} {d['var']}: {a_name}={show(d['var'], d['a'])}"
                    f" {b_name}={show(d['var'], d['b'])}"
                )
            else:
                p(f"  {d['host']} {d['var']}={show(d['var'], d['a' if kind == 'only_a' else 'b'])}")
    if not found:
        p(f"No differences: {b_name} matches {a_name} for the hosts, groups and host vars.")
    return found


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("yaml_list", type=Path, help="ansible-inventory --list of inventory/hosts.yaml")
    ap.add_argument("netbox_list", type=Path, help="ansible-inventory --list of inventory/netbox.yaml")
    ap.add_argument(
        "--expect-only-in-yaml",
        action="append",
        default=[],
        metavar="HOST",
        help="a host that is in hosts.yaml only on purpose (e.g. a VIP, a bare IP in NetBox)",
    )
    ap.add_argument(
        "--expect-group-diff",
        action="append",
        default=[],
        metavar="HOST",
        help="a host whose group membership differs on purpose (printed, not counted); its vars are still compared",
    )
    args = ap.parse_args(argv)
    a = Inventory(json.loads(args.yaml_list.read_text()))
    b = Inventory(json.loads(args.netbox_list.read_text()))
    diff = compare(
        a,
        b,
        expect_only_in_a=set(args.expect_only_in_yaml),
        expect_group_diff=set(args.expect_group_diff),
    )
    return 1 if report(diff, "hosts.yaml", "netbox") else 0


if __name__ == "__main__":
    raise SystemExit(main())
