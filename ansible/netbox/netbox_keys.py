"""Identity keys and drift rules shared by the sync playbook's filters and the tests.

Each kind of object has one identity key, computed the same way from a desired
object (inventory_to_netbox.py) and from what NetBox's REST API returns. The
playbook creates only the desired objects whose key NetBox doesn't have, and
never updates one that exists. Pure stdlib.
"""

from __future__ import annotations

import re

# kind -> REST path. Order is the creation order in sync.yaml.
# The tag on every object the sync creates (sync.yaml passes the same value).
SYNC_TAG = "inventory-sync"

ENDPOINTS = {
    "tags": "extras/tags",
    "rirs": "ipam/rirs",
    "sites": "dcim/sites",
    "aggregates": "ipam/aggregates",
    "vlans": "ipam/vlans",
    "prefixes": "ipam/prefixes",
    "ip_ranges": "ipam/ip-ranges",
    "manufacturers": "dcim/manufacturers",
    "device_types": "dcim/device-types",
    "device_roles": "dcim/device-roles",
    "cluster_types": "virtualization/cluster-types",
    "clusters": "virtualization/clusters",
    "devices": "dcim/devices",
    "virtual_machines": "virtualization/virtual-machines",
    "interfaces": "dcim/interfaces",
    "vm_interfaces": "virtualization/interfaces",
    "ip_addresses": "ipam/ip-addresses",
}

# Fields the YAML owns: a difference on an existing object is only reported.
DRIFT_FIELDS = {
    "sites": ["status"],
    "vlans": ["status", "description"],
    "prefixes": ["status", "description"],
    "ip_ranges": ["status", "description"],
    "devices": ["status", "description"],
    "virtual_machines": ["status", "description"],
    "ip_addresses": ["status", "description", "dns_name"],
}


def slugify(value: str) -> str:
    """netbox.netbox 3.23.1's `_to_slug` (module_utils/netbox_utils.py)."""
    removed = re.sub(r"[^\-\.\w\s]", "", value)
    return re.sub(r"[\-\.\s]+", "-", removed).strip().lower()


def _name(v):
    """A nested NetBox reference's name, or the value itself."""
    return v.get("name") if isinstance(v, dict) else v


def desired_key(kind: str, o: dict) -> str:
    if kind in ("clusters", "devices", "virtual_machines"):
        return o["name"]
    if kind in ("tags", "rirs", "sites", "manufacturers", "device_roles", "cluster_types"):
        return o["slug"]
    if kind == "device_types":
        return o["slug"]
    if kind in ("aggregates", "prefixes"):
        return o["prefix"]
    if kind == "vlans":
        return f"{o['site']}/{o['vid']}"
    if kind == "ip_ranges":
        return f"{o['start_address']}-{o['end_address']}"
    if kind == "interfaces":
        return f"{o['device']}/{o['name']}"
    if kind == "vm_interfaces":
        return f"{o['virtual_machine']}/{o['name']}"
    if kind == "ip_addresses":
        return o["address"]
    raise KeyError(kind)


def existing_key(kind: str, o: dict) -> str:
    """The same key from a REST API object."""
    if kind in ("clusters", "devices", "virtual_machines"):
        return o["name"]
    if kind in ("tags", "rirs", "sites", "manufacturers", "device_roles", "cluster_types"):
        return o["slug"]
    if kind == "device_types":
        return o["slug"]
    if kind in ("aggregates", "prefixes"):
        return o["prefix"]
    if kind == "vlans":
        site = o.get("site")
        return f"{site['slug'] if site else ''}/{o['vid']}"
    if kind == "ip_ranges":
        return f"{o['start_address']}-{o['end_address']}"
    if kind == "interfaces":
        return f"{o['device']['name']}/{o['name']}"
    if kind == "vm_interfaces":
        return f"{o['virtual_machine']['name']}/{o['name']}"
    if kind == "ip_addresses":
        return o["address"]
    raise KeyError(kind)


def _plain(v):
    if isinstance(v, dict):
        v = v.get("value")
    return "" if v is None else str(v)


def _has_tag(o: dict, tag: str) -> bool:
    return any(t.get("slug") == tag or t.get("name") == tag for t in o.get("tags") or [])


class TruncatedListing(Exception):
    """A listing is paginated or short: absent from it would not mean missing."""


def check_page(kind: str, body: dict) -> list[dict]:
    """The results of a REST list response, or raise if it is not the whole list."""
    results = body.get("results") or []
    if body.get("next") or body.get("count") != len(results):
        raise TruncatedListing(
            f"{kind}: listing is truncated (count {body.get('count')}, "
            f"got {len(results)}, next {'set' if body.get('next') else 'null'})"
        )
    return results


def _gather(want: dict, found: list[dict]) -> dict[str, list[dict]]:
    """found: [{'kind': ..., 'objects': [...]}] -> objects per kind."""
    return {f["kind"]: f["objects"] for f in found}


def names(want: dict, missing_by_kind: dict[str, list]) -> list[str]:
    """"<kind> <key>" per object to create, for the check-mode listing."""
    return [
        f"{kind} {desired_key(kind, o)}"
        for kind, objs in missing_by_kind.items()
        if kind in ENDPOINTS
        for o in objs
    ]


def missing(want: dict, found: list[dict]) -> dict[str, list]:
    """Per kind, the desired objects NetBox doesn't have yet (+ primary IPs to set)."""
    have = _gather(want, found)
    out: dict[str, list] = {}
    for kind in ENDPOINTS:
        keys = {existing_key(kind, o) for o in have.get(kind, [])}
        out[kind] = [o for o in want[kind] if desired_key(kind, o) not in keys]
    # A primary IP is set only where none is set yet: on a device or VM
    # created in this run, or on an existing one the sync created (tagged)
    # whose primary_ip4 is still empty (a run that failed before this step).
    # A primary IP already set, by the sync or by hand, is never replaced, and
    # untagged (hand-made) objects are never touched.
    def unset(kind: str) -> set[str]:
        return {
            o.get("name")
            for o in have.get(kind, [])
            if not o.get("primary_ip4") and _has_tag(o, SYNC_TAG)
        }

    open_ = {
        "device": {o["name"] for o in out["devices"]} | unset("devices"),
        "virtual_machine": {o["name"] for o in out["virtual_machines"]}
        | unset("virtual_machines"),
    }
    out["primary_ips"] = [p for p in want["primary_ips"] if p["name"] in open_[p["kind"]]]
    return out


def report(want: dict, found: list[dict], sync_tag: str) -> list[str]:
    """Warnings, names and field names only: tagged objects that differ or left the YAML."""
    have = _gather(want, found)
    lines: list[str] = []
    for kind in ENDPOINTS:
        if kind in ("tags",):
            continue
        wanted = {desired_key(kind, o): o for o in want[kind]}
        for o in have.get(kind, []):
            if not _has_tag(o, sync_tag):
                continue
            key = existing_key(kind, o)
            w = wanted.get(key)
            if w is None:
                lines.append(f"{kind} {key}: tagged {sync_tag} but no longer in the YAML")
                continue
            for f in DRIFT_FIELDS.get(kind, []):
                if _plain(o.get(f)) != _plain(w.get(f)):
                    lines.append(f"{kind} {key}: {f} differs from the YAML")
    return lines
