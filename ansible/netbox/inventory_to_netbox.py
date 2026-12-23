#!/usr/bin/env python3
"""Turn inventory/sites.yaml and inventory/hosts.yaml into NetBox desired state.

Prints one JSON document (`task netbox:render`) that sync.yaml loops over, one
list per NetBox kind. Pure: no network, no secrets. It never emits a MAC
address, an SSID or a WAN address: the inventory holds none, and NetBox's
MACAddress objects are entered by hand in the NetBox UI.

Proxmox VMs (the `vms` group) are not emitted: the proxmox Terraform stack
registers them (#2917). Their roles and the `pve` cluster still are. Nor are
mini's nodes (the hosts in the `mini-nodes` subnet): the clusters/mini
Terraform stack registers their devices, interfaces, IPs and primary IPs.
Their role (`unmanaged`) and the `generic` device type still are.

Needs only the standard library and PyYAML.
"""

from __future__ import annotations

import argparse
import ipaddress as ip
import json
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
INVENTORY = REPO / "inventory"

SYNC_TAG = "inventory-sync"
# Groups that say nothing about what a host is.
META_GROUPS = {"all", "pis", "offline", "vms"}
# Hosts that are only an address (a keepalived VIP), not a machine.
VIP_HOSTS = {"dns-vip", "dns-vip-apartment"}
DEFAULT_INTERFACE = "eth0"
# Group that makes a host a Proxmox VM (a parent group, so membership is
# transitive). Those VMs are the proxmox Terraform stack's (#2917): the sync
# creates their roles and the cluster, never the VMs.
VM_GROUP = "vms"
VM_CLUSTER = "pve"
VM_CLUSTER_TYPE = "proxmox"
VM_CLUSTER_SITE = "apartment"
# Hosts in these subnets are Terraform's: the clusters/mini stack registers
# mini's nodes (netbox.tf, picking them by the same subnet), so the sync
# creates no device, interface, IP or primary IP for them, only their role.
TERRAFORM_DEVICE_SUBNETS = {"mini-nodes"}

TAGS = {
    SYNC_TAG: ("Synced from inventory/*.yaml; never edit by hand", "9e9e9e"),
    "gateway": ("A VLAN's router address", "2196f3"),
    "dhcp": ("A DHCP pool", "ff9800"),
}


def tag_list(*extra: str) -> list[str]:
    return [SYNC_TAG, *extra]


def load(inventory: Path) -> tuple[dict, dict]:
    sites = yaml.safe_load((inventory / "sites.yaml").read_text())
    hosts = yaml.safe_load((inventory / "hosts.yaml").read_text())
    return sites, hosts


def load_group_vars(inventory: Path) -> dict[str, dict]:
    out: dict[str, dict] = {}
    gv = inventory / "group_vars"
    if gv.is_dir():
        for f in sorted(gv.glob("*.y*ml")):
            out[f.stem] = yaml.safe_load(f.read_text()) or {}
    return out


# --- hosts.yaml tree ---------------------------------------------------------


def walk_groups(tree: dict) -> tuple[dict[str, dict], dict[str, list[str]], dict[str, list[str]]]:
    """Return (host vars by name, direct hosts per group, child groups per group)."""
    host_vars: dict[str, dict] = {}
    direct: dict[str, list[str]] = {}
    children: dict[str, list[str]] = {}

    def visit(name: str, body: dict | None) -> None:
        body = body or {}
        direct.setdefault(name, [])
        for h, hv in (body.get("hosts") or {}).items():
            host_vars.setdefault(h, hv or {})
            if h not in direct[name]:
                direct[name].append(h)
        for c, cb in (body.get("children") or {}).items():
            children.setdefault(name, [])
            if c not in children[name]:
                children[name].append(c)
            visit(c, cb)

    visit("all", tree["all"])
    return host_vars, direct, children


def members(group: str, direct: dict, children: dict) -> set[str]:
    out = set(direct.get(group, []))
    for c in children.get(group, []):
        out |= members(c, direct, children)
    return out


# --- helpers -----------------------------------------------------------------


def prefix_len(cidr: str) -> int:
    return ip.ip_network(cidr).prefixlen


def site_status(raw: str) -> str:
    # permanent and temporary sites are both live; only a free block is not.
    return "active" if raw in ("permanent", "temporary") else "planned"


def render(inventory: Path = INVENTORY) -> dict:
    sites_doc, hosts_doc = load(inventory)
    group_vars = load_group_vars(inventory)
    host_vars, direct, children = walk_groups(hosts_doc)

    out: dict = {
        "sync_tag": SYNC_TAG,
        "tags": [
            {"name": n, "slug": n, "description": d, "color": c}
            for n, (d, c) in TAGS.items()
        ],
        "rirs": [
            {
                "name": "RFC 1918",
                "slug": "rfc-1918",
                "is_private": True,
                "tags": tag_list(),
            }
        ],
        "sites": [],
        "aggregates": [],
        "prefixes": [],
        "vlans": [],
        "ip_ranges": [],
        "manufacturers": [],
        "device_types": [],
        "device_roles": [],
        "cluster_types": [],
        "clusters": [],
        "devices": [],
        "interfaces": [],
        "ip_addresses": [],
        "primary_ips": [],
    }

    # --- sites.yaml ----------------------------------------------------------
    out["aggregates"].append(
        {"prefix": sites_doc["supernet"], "rir": "rfc-1918", "tags": tag_list()}
    )

    vlan_cidr: dict[tuple[str, str], str] = {}

    for skey, s in sites_doc["sites"].items():
        out["sites"].append(
            {
                "name": s["name"],
                "slug": skey,
                "status": site_status(s["status"]),
                "tags": tag_list(),
            }
        )
        out["prefixes"].append(
            {
                "prefix": s["block"],
                "status": "container",
                "site": skey,
                "description": f"{s['name']} block",
                "vlan": None,
                "tags": tag_list(),
            }
        )
        he = (s.get("ipv6") or {}).get("he_prefix")
        if he:
            out["prefixes"].append(
                {
                    "prefix": he,
                    "status": "container",
                    "site": skey,
                    "description": f"{s['name']} IPv6 tunnel prefix",
                    "vlan": None,
                    "tags": tag_list(),
                }
            )
        # LoadBalancer pools (outside the VLAN tree): the bare prefix. Its role
        # (loadbalancer), moves_to and reserved addresses are seed_inventory.py's
        # (#2920), which changes existing objects; this stays create-only.
        for pkey, pool in (s.get("loadbalancer_pools") or {}).items():
            out["prefixes"].append(
                {
                    "prefix": pool["cidr"],
                    "status": "active",
                    "site": skey,
                    "description": f"{pkey} LoadBalancer pool",
                    "vlan": None,
                    "tags": tag_list(),
                }
            )
        for vkey, v in (s.get("vlans") or {}).items():
            vlan_cidr[(skey, vkey)] = v["cidr"]
            vref = {"name": vkey, "vid": v["id"], "site": skey}
            out["vlans"].append(
                {
                    "name": vkey,
                    "vid": v["id"],
                    "site": skey,
                    "status": "active",
                    "description": v.get("purpose", ""),
                    "tags": tag_list(),
                }
            )
            out["prefixes"].append(
                {
                    "prefix": v["cidr"],
                    "status": "active",
                    "site": skey,
                    "description": v.get("purpose", ""),
                    "vlan": vref,
                    "tags": tag_list(),
                }
            )
            if v.get("ipv6"):
                out["prefixes"].append(
                    {
                        "prefix": v["ipv6"],
                        "status": "active",
                        "site": skey,
                        "description": f"{s['name']} {vkey} IPv6",
                        "vlan": vref,
                        "tags": tag_list(),
                    }
                )
            for sk, sub in (v.get("subnets") or {}).items():
                out["prefixes"].append(
                    {
                        "prefix": sub["cidr"],
                        "status": "active",
                        "site": skey,
                        "description": f"{sk}: {sub.get('purpose', '')}".rstrip(": "),
                        "vlan": vref,
                        "tags": tag_list(),
                    }
                )
            dhcp = v.get("dhcp")
            if dhcp:
                n = prefix_len(v["cidr"])
                out["ip_ranges"].append(
                    {
                        "start_address": f"{dhcp['start']}/{n}",
                        "end_address": f"{dhcp['end']}/{n}",
                        "status": "active",
                        "description": f"{s['name']} {vkey} DHCP",
                        "tags": tag_list("dhcp"),
                        "tag_objects": [{"name": t} for t in tag_list("dhcp")],
                    }
                )
            if v.get("router") and ip.ip_address(v["router"]) not in ip.ip_network(
                v["cidr"]
            ):
                print(
                    f"warning: {skey} {vkey} router is outside {v['cidr']}; not synced",
                    file=sys.stderr,
                )
            elif v.get("router"):
                out["ip_addresses"].append(
                    {
                        "address": f"{v['router']}/{prefix_len(v['cidr'])}",
                        "status": "active",
                        "role": None,
                        "dns_name": None,
                        "description": f"{s['name']} {vkey} gateway",
                        "tags": tag_list("gateway"),
                        "interface": None,
                    }
                )

    # --- hosts.yaml ----------------------------------------------------------
    vm_hosts = members(VM_GROUP, direct, children)
    offline = members("offline", direct, children)
    unmanaged = set(direct.get("unmanaged", []))

    def groups_of(host: str) -> list[str]:
        """Every group the host is in, directly or through a child group."""
        return [g for g in direct if host in members(g, direct, children)]

    def role_of(host: str) -> str:
        if host in unmanaged:
            return "unmanaged"
        for g in direct:  # YAML order
            if g not in META_GROUPS and host in direct[g]:
                return g
        return "unmanaged"

    def iface_of(host: str, hv: dict) -> str:
        if "static_network_interface" in hv:
            return hv["static_network_interface"]
        for g in groups_of(host):
            if "static_network_interface" in group_vars.get(g, {}):
                return group_vars[g]["static_network_interface"]
        return group_vars.get("all", {}).get(
            "static_network_interface", DEFAULT_INTERFACE
        )

    roles: list[str] = []
    out["manufacturers"].append(
        {"name": "Generic", "slug": "generic", "tags": tag_list()}
    )
    out["device_types"].append(
        {
            "model": "generic",
            "slug": "generic",
            "manufacturer": "generic",
            "tags": tag_list(),
        }
    )
    out["cluster_types"].append(
        {"name": VM_CLUSTER_TYPE, "slug": VM_CLUSTER_TYPE, "tags": tag_list()}
    )
    out["clusters"].append(
        {
            "name": VM_CLUSTER,
            "cluster_type": VM_CLUSTER_TYPE,
            "site": VM_CLUSTER_SITE,
            "tags": tag_list(),
        }
    )

    for host, hv in host_vars.items():
        addr = hv.get("address")
        if not addr:
            continue
        skey, vkey = hv["site"], hv["vlan"]
        plen = prefix_len(vlan_cidr[(skey, vkey)])
        primary = f"{addr}/{plen}"
        purpose = hv.get("purpose", "")

        if host in VIP_HOSTS:
            out["ip_addresses"].append(
                {
                    "address": primary,
                    "status": "active",
                    "role": "VIP",
                    "dns_name": hv.get("dns_name"),
                    "description": f"{host}: {purpose}".rstrip(": "),
                    "tags": tag_list(),
                    "interface": None,
                }
            )
            continue

        role = role_of(host)
        if role not in roles:
            roles.append(role)
        # A Proxmox VM is the proxmox stack's (#2917): it registers the VM, its
        # interface, MAC, IP and primary IP itself. The sync only makes sure
        # the role (and the cluster, above) the stack looks up exists.
        if host in vm_hosts:
            continue
        # mini's nodes are the clusters/mini stack's, the same way.
        if hv.get("subnet") in TERRAFORM_DEVICE_SUBNETS:
            continue
        iface = iface_of(host, hv)

        out["devices"].append(
            {
                "name": host,
                "site": skey,
                "role": role,
                "status": "offline" if host in offline else "active",
                "description": purpose,
                "tags": tag_list(),
                "device_type": "generic",
            }
        )
        out["interfaces"].append(
            {"device": host, "name": iface, "type": "other", "tags": tag_list()}
        )

        def add_ip(cidr: str, dns: str | None, desc: str) -> None:
            out["ip_addresses"].append(
                {
                    "address": cidr,
                    "status": "active",
                    "role": None,
                    "dns_name": dns,
                    "description": desc,
                    "tags": tag_list(),
                    "interface": {"name": iface, "device": host},
                }
            )

        add_ip(primary, hv.get("dns_name"), purpose)
        out["primary_ips"].append({"kind": "device", "name": host, "address": primary})
        if hv.get("app_address"):
            add_ip(f"{hv['app_address']}/{plen}", None, f"{host} app address")
        for extra in hv.get("extra_addresses") or []:
            xp = prefix_len(vlan_cidr[(skey, extra["vlan"])])
            add_ip(f"{extra['address']}/{xp}", None, f"{host} {extra['vlan']}")

    out["device_roles"] = [
        {"name": r, "slug": r, "tags": tag_list()} for r in roles
    ]
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--inventory", type=Path, default=INVENTORY)
    ap.add_argument(
        "--counts", action="store_true", help="print object counts per kind"
    )
    args = ap.parse_args()
    doc = render(args.inventory)
    if args.counts:
        for k, v in doc.items():
            if isinstance(v, list):
                print(f"{k}: {len(v)}")
    else:
        json.dump(doc, sys.stdout, indent=2)
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
