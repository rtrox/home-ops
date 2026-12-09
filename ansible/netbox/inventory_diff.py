#!/usr/bin/env python3
"""Compare two `ansible-inventory --list` outputs: hosts.yaml against NetBox.

`task netbox:inventory-diff` runs `ansible-inventory --list` on
inventory/hosts.yaml and on ansible/netbox/inventory.netbox.yaml, then this.
It prints:
  - hosts that are only in one inventory;
  - group membership differences (transitive: a host in `dns` is in `pis`);
  - for each host var the plays, roles or group_vars read (CONSUMED below),
    the hosts whose values differ, with both values.
Everything else (the plugin's netbox_* vars, group_vars) is ignored. A var
whose name looks like a MAC, serial, token, password, secret or key is never
printed, at any depth. Exit 1 when anything differs, 0 when identical.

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

# Host vars Ansible reads from the inventory (see docs/NETBOX.md, "Ansible
# inventory from NetBox"), each with the hosts it is compared on:
#   all              every host in both inventories
#   managed          hosts not in `unmanaged` (in either inventory)
#   group:<name>     hosts in that group (in either inventory)
#   value:<v>        hosts where either inventory has the value <v>
# A var that is absent from both inventories for a host compares equal.
CONSUMED: dict[str, str] = {
    # Connection, and the DNS peers' addresses (upgrade.yaml, auto-upgrade).
    "ansible_host": "managed",
    # knot, github-runner, proxmox static hosts, blocky group_vars.
    "address": "all",
    # blocky group_vars (same-site peers), static-network, github-runner.
    "site": "all",
    # static-network (only in the dns_apartment_pis play).
    "vlan": "group:dns_apartment_pis",
    # knot: knot_mini_nodes picks unmanaged hosts whose subnet is mini-nodes.
    "subnet": "value:mini-nodes",
    "keepalived_state": "all",
    "app_address": "all",  # github-runner (nas.rtrox.io)
    "vlan_interfaces": "all",  # vlans role (avahi)
    "proxmox_ssh_github_username": "all",  # proxmox role
    # Not read by Ansible; the dns and proxmox stacks read it from hosts.yaml
    # and move to NetBox in step 5, so it is checked here too.
    "dns_name": "all",
}

SENSITIVE = re.compile(r"mac|serial|token|password|passwd|secret|key", re.I)
REDACTED = "<redacted>"


class Inventory:
    """Hosts, transitive group membership and host vars of one --list output."""

    def __init__(self, doc: dict):
        self.hostvars: dict[str, dict] = (doc.get("_meta") or {}).get("hostvars") or {}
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

    def var(self, host: str, name: str):
        return (self.hostvars.get(host) or {}).get(name)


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


def show(value) -> str:
    if value is None:
        return "(unset)"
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
    consumed: dict[str, str] = CONSUMED,
    expect_only_in_a: set[str] = frozenset(),
) -> dict:
    """Return the differences as plain data (lists sorted)."""
    for name in consumed:
        if SENSITIVE.search(name):
            raise ValueError(f"refusing to compare sensitive-looking var {name}")

    only_a = sorted(a.hosts - b.hosts - set(expect_only_in_a))
    only_b = sorted(b.hosts - a.hosts)
    expected = sorted((a.hosts - b.hosts) & set(expect_only_in_a))
    common = sorted(a.hosts & b.hosts)

    groups = []
    for g in sorted(a.groups() | b.groups()):
        ma = a.members.get(g, set()) & set(common)
        mb = b.members.get(g, set()) & set(common)
        if g not in a.members or g not in b.members or ma != mb:
            groups.append(
                {
                    "group": g,
                    "only_a": sorted(ma - mb),
                    "only_b": sorted(mb - ma),
                    "missing_in": "a" if g not in a.members else "b" if g not in b.members else None,
                }
            )

    vars_ = []
    for name, scope in consumed.items():
        for h in common:
            if not in_scope(scope, h, name, a, b):
                continue
            va, vb = a.var(h, name), b.var(h, name)
            if va != vb:
                vars_.append({"var": name, "host": h, "a": va, "b": vb})

    return {
        "only_a": only_a,
        "only_b": only_b,
        "expected_only_a": expected,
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
    if diff["vars"]:
        found = True
        p("Host vars differ:")
        for d in diff["vars"]:
            p(f"  {d['host']} {d['var']}: {a_name}={show(d['a'])} {b_name}={show(d['b'])}")
    if not found:
        p(f"No differences: {b_name} matches {a_name} for the hosts, groups and consumed host vars.")
    return found


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("yaml_list", type=Path, help="ansible-inventory --list of inventory/hosts.yaml")
    ap.add_argument("netbox_list", type=Path, help="ansible-inventory --list of the NetBox inventory")
    ap.add_argument(
        "--expect-only-in-yaml",
        action="append",
        default=[],
        metavar="HOST",
        help="a host that is in hosts.yaml only on purpose (e.g. a VIP, a bare IP in NetBox)",
    )
    args = ap.parse_args(argv)
    a = Inventory(json.loads(args.yaml_list.read_text()))
    b = Inventory(json.loads(args.netbox_list.read_text()))
    diff = compare(a, b, expect_only_in_a=set(args.expect_only_in_yaml))
    return 1 if report(diff, "hosts.yaml", "netbox") else 0


if __name__ == "__main__":
    raise SystemExit(main())
