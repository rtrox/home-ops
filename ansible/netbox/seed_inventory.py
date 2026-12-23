#!/usr/bin/env python3
"""Seed the #2920 inventory fields into NetBox from inventory/*.yaml, once.

A one-off, before phase C freezes the YAML. `task netbox:seed-inventory-check`
previews (view-only token, writes nothing); `task netbox:seed-inventory
CONFIRM=yes` writes (the owner's NETBOX_WRITE_TOKEN, --apply --yes: without
--yes, --apply prints the change count and writes nothing). --apply refuses
once inventory/.frozen exists (phase C's freeze check creates it), and while a
custom field it needs isn't defined in NetBox yet (apply the netbox stack).
The general sync (sync.yaml) stays create-only; this is the one path that
changes existing objects, and only these fields:

  prefixes     subnet_name, kea_reservations and purpose on every subnet of
               sites.yaml (the description is left alone)
  VLANs        dhcp_router, dhcp_dns_servers and dhcp_lease_time
  pool         mini's LoadBalancer pool prefix: role loadbalancer, moves_to;
               each reserved address an IP with status reserved, its name as
               the description and moves_to (created if missing)
  hosts        moves_to on each of a host's IPs (the primary, app_address and
               BMC addresses, each to its own target: moves_to is per IP, not
               per device, because a host moves several addresses); the
               device's description from `purpose` where it is empty (never
               overwritten); extra_addresses as IPs on the primary interface
               (created if missing)

Objects tagged managed-by-terraform get only fields their stack ignores
(clusters/mini ignores custom_fields on its devices and their IPs; the proxmox
stack neither sets nor ignores its VM IPs' custom fields, so a value written
there would show up as drift in its plan: those are reported, not written), and
never a description, status or new IP. A missing prefix or VLAN is reported:
`task netbox:sync` creates it (create-only). Nothing is deleted.

Output is object names, field names and old -> new values (addresses, names,
numbers), never a MAC: interfaces are never read. A second run plans nothing.
"""

from __future__ import annotations

import argparse
import importlib.util
import ipaddress as ip
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _load_sibling(name: str):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


parity = _load_sibling("inventory_parity")

TF_TAG = parity.TF_TAG
SYNC_TAG = "inventory-sync"
# Terraform-owned objects whose custom fields their stack ignores
# (lifecycle.ignore_changes = [custom_fields]): clusters/mini's devices and
# their device-interface IPs. The proxmox stack's VM IPs don't ignore them
# (it doesn't set them either), so a value there would be planned away.
TF_IGNORES_CUSTOM_FIELDS = {("device", None), ("ip", "dcim.interface")}
# Phase C's freeze check creates it (inventory/.frozen); --apply refuses then.
FREEZE_MARKER = ".frozen"
BLOCKED = "blocked: "


class Change:
    """One write: a PATCH of `fields` on an existing object, or a POST."""

    __slots__ = ("method", "path", "label", "fields", "body")

    def __init__(self, method: str, path: str, label: str, fields: list[tuple[str, object, object]], body: dict):
        self.method, self.path, self.label, self.fields, self.body = method, path, label, fields, body

    def lines(self) -> list[str]:
        if self.method == "POST":
            return [parity.MAC_ANY.sub("<mac>", f"create {self.label}: " + ", ".join(f"{f}={_show(n)}" for f, _, n in self.fields))]
        return [parity.MAC_ANY.sub("<mac>", f"{self.label}: {f} {_show(o)} -> {_show(n)}") for f, o, n in self.fields]


def _show(v) -> str:
    if v is None or v == "":
        return "-"
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(str(x) for x in v) + "]"
    return str(v)


def _tf(o: dict) -> bool:
    return TF_TAG in parity.tags_of(o)


def plan(model: dict, idx) -> tuple[list[Change], list[str]]:
    """(changes, reports). Pure: reads only the model and the index."""
    changes: list[Change] = []
    reports: list[str] = []
    undefined: dict[str, set[str]] = {}

    def cf_patch(kind: str, path: str, label: str, obj: dict, want: dict, extra: dict | None = None,
                 extra_fields: list | None = None, ip_owner: str | None = None):
        fields, cfs = [], {}
        for k, v in want.items():
            # NetBox returns every custom field defined for the object type,
            # set or not: a missing key means the field doesn't exist yet.
            if k not in (obj.get("custom_fields") or {}):
                undefined.setdefault(k, set()).add(kind)
                continue
            have = parity.cf(obj, k)
            if _same(k, have, v):
                continue
            fields.append((k, have, v))
            cfs[k] = v
        if cfs and _tf(obj) and (kind, ip_owner) not in TF_IGNORES_CUSTOM_FIELDS:
            reports.append(f"{label}: managed-by-terraform and its stack does not ignore custom fields; not writing {', '.join(cfs)}")
            fields, cfs = [], {}
        body = dict(extra or {})
        fields += extra_fields or []
        if cfs:
            body["custom_fields"] = cfs
        if body:
            changes.append(Change("PATCH", f"{path}{obj['id']}/", label, fields, body))

    # --- subnets ---
    for s in model["subnets"]:
        label = f"prefix {s['cidr']} ({s['site']}/{s['vlan']}/{s['name']})"
        p = idx.prefix(s["cidr"])
        if p is None:
            reports.append(f"{label}: {_missing(idx.prefixes.get(s['cidr']))}; run task netbox:sync (create-only) first")
            continue
        cf_patch("prefix", "ipam/prefixes/", label, p,
                 {"subnet_name": s["name"], "kea_reservations": s["kea_reservations"],
                  "purpose": s["purpose"] or None})

    # --- VLANs ---
    for v in model["vlans"]:
        label = f"vlan {v['site']}/{v['name']}"
        nv = idx.vlan(v["site"], v["name"])
        if nv is None:
            reports.append(f"{label}: {_missing(idx.vlans.get((v['site'], v['name'])))}; run task netbox:sync first")
            continue
        if nv.get("vid") != v["vid"]:
            reports.append(f"{label}: vid is {nv.get('vid')} in NetBox, {v['vid']} in the YAML; not seeding it")
            continue
        cf_patch("vlan", "ipam/vlans/", label, nv,
                 {"dhcp_router": v["router"], "dhcp_dns_servers": v["dns_servers"], "dhcp_lease_time": v["lease_time"]})

    # --- LoadBalancer pools and their reserved addresses ---
    for pool in model["pools"]:
        label = f"prefix {pool['cidr']} (pool {pool['site']}/{pool['name']})"
        p = idx.prefix(pool["cidr"])
        if p is None:
            reports.append(f"{label}: {_missing(idx.prefixes.get(pool['cidr']))}; run task netbox:sync (create-only) first")
        else:
            role = parity._slug(p.get("role"))
            extra, extra_fields = {}, []
            if role != parity.POOL_ROLE:
                if _tf(p):
                    reports.append(f"{label}: managed-by-terraform; not setting role")
                else:
                    extra["role"] = {"slug": parity.POOL_ROLE}
                    extra_fields.append(("role", role, parity.POOL_ROLE))
            cf_patch("prefix", "ipam/prefixes/", label, p, {"moves_to": pool["moves_to"]}, extra, extra_fields)
        for r in pool["reserved"]:
            rlabel = f"ip {r['address']} ({pool['name']} reserved {r['name']})"
            found = idx.ips_by_host.get(parity.host_part(r["address"])) or []
            if not found:
                body = {"address": r["address"], "status": "reserved", "description": r["name"]}
                fields = [("status", None, "reserved"), ("description", None, r["name"])]
                if r["moves_to"]:
                    body["custom_fields"] = {"moves_to": r["moves_to"]}
                    fields.append(("moves_to", None, r["moves_to"]))
                changes.append(Change("POST", "ipam/ip-addresses/", rlabel, fields, body))
                continue
            if len(found) > 1:
                reports.append(f"{rlabel}: {len(found)} IPs with this address; fix by hand")
                continue
            a = found[0]
            if a["address"] != r["address"]:
                reports.append(f"{rlabel}: NetBox has it as {a['address']}; fix the prefix length by hand")
                continue
            if parity.owner_of(a)[1] or _tf(a):
                reports.append(f"{rlabel}: assigned to {parity.owner_of(a)[1] or 'a Terraform stack'}; not seeding it")
                continue
            extra, extra_fields = {}, []
            status = parity._value(a.get("status"))
            if status != "reserved":
                extra["status"] = "reserved"
                extra_fields.append(("status", status, "reserved"))
            if (a.get("description") or "") != r["name"]:
                extra["description"] = r["name"]
                extra_fields.append(("description", a.get("description"), r["name"]))
            cf_patch("ip", "ipam/ip-addresses/", rlabel, a, {"moves_to": r["moves_to"]}, extra, extra_fields)

    # --- hosts ---
    for h in model["hosts"]:
        name = h["name"]
        found = idx.hosts.get(name) or []
        if len(found) != 1:
            reports.append(f"host {name}: {_missing(found)} device or VM; run task netbox:sync first")
            continue
        kind, obj = found[0]
        okind = "device" if kind == "device" else "vm"
        path = "dcim/devices/" if kind == "device" else "virtualization/virtual-machines/"
        desc = obj.get("description") or ""
        if h["purpose"] and not desc:
            if _tf(obj):
                reports.append(f"{okind} {name}: managed-by-terraform sets its description; not writing it")
            else:
                changes.append(Change("PATCH", f"{path}{obj['id']}/", f"{okind} {name}", [("description", "", h["purpose"])],
                                      {"description": h["purpose"]}))
        elif h["purpose"] and desc != h["purpose"]:
            reports.append(f"{okind} {name}: description differs from the YAML's purpose; left as is (never overwritten)")

        prim = idx.primary_ip(obj)
        if prim is None:
            reports.append(f"{okind} {name}: no primary IPv4 in NetBox; not seeding its IPs")
            continue
        # moves_to on each of the host's addresses: the target, or empty.
        own = [prim]
        oob_ref = obj.get("oob_ip")
        if oob_ref and oob_ref["id"] in idx.ips_by_id:
            own.append(idx.ips_by_id[oob_ref["id"]])
        if h["app_address"]:
            a = idx.ip_on_host(kind, name, h["app_address"])
            if a:
                own.append(a)
            else:
                reports.append(f"{okind} {name}: app_address {h['app_address']} is not on it in NetBox; run task netbox:sync first")
        wanted_moves = dict(h["moves_to"])
        for a in own:
            hp = parity.host_part(a["address"])
            cf_patch("ip", "ipam/ip-addresses/", f"ip {a['address']} ({name})", a,
                     {"moves_to": wanted_moves.pop(hp, None)}, ip_owner=a.get("assigned_object_type"))
        for hp, target in wanted_moves.items():
            reports.append(f"{okind} {name}: {hp} (moves_to {target}) is not one of its IPs in NetBox; not seeding it")

        # extra_addresses on the primary interface.
        for x in h["extra_addresses"]:
            xlabel = f"ip {x['address']} ({name} {x['vlan']})"
            here = idx.ip_on_host(kind, name, x["address"])
            if here:
                if here["address"] != x["address"]:
                    reports.append(f"{xlabel}: NetBox has it as {here['address']}; fix the prefix length by hand")
                elif (here.get("assigned_object_type"), here.get("assigned_object_id")) != (
                    prim.get("assigned_object_type"), prim.get("assigned_object_id")):
                    reports.append(f"{xlabel}: on another interface of {name}; move it by hand")
                continue
            elsewhere = idx.ips_by_host.get(parity.host_part(x["address"])) or []
            if elsewhere:
                reports.append(f"{xlabel}: the address is already in NetBox on {parity.owner_of(elsewhere[0])[1] or 'no host'}; fix by hand")
                continue
            if _tf(obj) or kind != "device":
                reports.append(f"{xlabel}: {name} is a Terraform stack's; add it there, not here")
                continue
            changes.append(Change(
                "POST", "ipam/ip-addresses/", xlabel,
                [("status", None, "active"), ("interface", None, "primary"), ("description", None, f"{name} {x['vlan']}")],
                {
                    "address": x["address"],
                    "status": "active",
                    "description": f"{name} {x['vlan']}",
                    "assigned_object_type": prim.get("assigned_object_type"),
                    "assigned_object_id": prim.get("assigned_object_id"),
                    "tags": [{"slug": SYNC_TAG}],
                },
            ))
    for k in sorted(undefined):
        reports.append(
            f"{BLOCKED}custom field {k} is not defined in NetBox on {', '.join(sorted(undefined[k]))} "
            "objects; apply the netbox stack (inventory_fields.tf) first"
        )
    return changes, reports


def blocked(reports: list[str]) -> bool:
    """True when the plan can't be written as a whole (a field NetBox lacks)."""
    return any(r.startswith(BLOCKED) for r in reports)


def _same(field: str, have, want) -> bool:
    if field == "kea_reservations":
        return bool(have) == bool(want)
    if field == "dhcp_dns_servers":
        return parity._norm_list(have) == parity._norm_list(want)
    if field == "dhcp_lease_time":
        return (None if have is None else int(have)) == (None if want is None else int(want))
    return (have or None) == (want or None)


def _missing(found) -> str:
    return "missing in NetBox" if not found else f"{len(found)} objects match"


def apply(nb, changes: list[Change], out=print) -> int:
    for c in changes:
        nb.request(c.method, c.path, c.body)
        for line in c.lines():
            out(f"done: {line}")
    return 0


def frozen(inventory: Path) -> bool:
    return (inventory / FREEZE_MARKER).exists()


def main(argv: list[str] | None = None, nb=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--inventory", type=Path, default=parity.INVENTORY)
    ap.add_argument("--apply", action="store_true", help="write the changes (needs NETBOX_WRITE_TOKEN and --yes)")
    ap.add_argument("--yes", action="store_true", help="confirm --apply (the task passes it only with CONFIRM=yes)")
    args = ap.parse_args(argv)
    if args.apply and frozen(args.inventory):
        # Phase C froze the YAML: NetBox is the source now, and seeding from
        # the frozen files would overwrite the owner's edits.
        print(f"refused: inventory/{FREEZE_MARKER} exists (the YAML is frozen); the seed is a one-off", file=sys.stderr)
        return 2
    if nb is None:  # tests pass a fake
        if args.apply:
            token = os.environ.get("NETBOX_WRITE_TOKEN")
            missing = "--apply needs NETBOX_WRITE_TOKEN (run through task netbox:seed-inventory)"
        else:
            token = os.environ.get("NETBOX_INVENTORY_TOKEN") or os.environ.get("NETBOX_WRITE_TOKEN")
            missing = "no NetBox token in the environment (run through task netbox:seed-inventory-check)"
        if not token:
            print(missing, file=sys.stderr)
            return 2
        nb = parity.NetBox(os.environ.get("NETBOX_URL", "https://netbox.rtrox.io"), token)
    model = parity.load_yaml_model(args.inventory)
    changes, reports = plan(model, parity.index(parity.fetch(nb)))
    for r in reports:
        print(parity.MAC_ANY.sub("<mac>", f"report: {r}"))
    for c in changes:
        for line in c.lines():
            print(f"{'' if args.apply else 'would '}change {line}" if c.method == "PATCH" else f"{'' if args.apply else 'would '}{line}")
    creates = sum(c.method == "POST" for c in changes)
    print(f"{len(changes) - creates} object(s) to update, {creates} to create, {len(reports)} report(s)")
    if not args.apply:
        print("preview only: task netbox:seed-inventory CONFIRM=yes writes it")
        return 0
    if blocked(reports):
        print("refused: fix the blocked report(s) above first; nothing was written", file=sys.stderr)
        return 1
    if not changes:
        return 0
    if not args.yes:
        print(f"not written: {len(changes)} change(s) planned; rerun with CONFIRM=yes (--yes) to write them",
              file=sys.stderr)
        return 1
    print(f"writing {len(changes)} change(s)")
    return apply(nb, changes)


if __name__ == "__main__":
    sys.exit(main())
