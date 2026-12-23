"""A small inventory and a fake NetBox for the parity and seed tests (no network).

`netbox(seeded=True)` is the NetBox that matches SITES and HOSTS exactly;
`seeded=False` is the same before the #2920 seed (custom fields empty, no
reserved pool IPs). FakeNetBox applies the seed's PATCHes and POSTs in memory.
"""

from __future__ import annotations

import copy
import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load(name: str):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, HERE.parent / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


SITES = {
    "supernet": "10.0.0.0/8",
    "sites": {
        "one": {
            "name": "One",
            "status": "temporary",
            "block": "10.0.0.0/14",
            "vlans": {
                "lan": {
                    "id": 100,
                    "purpose": "Trusted",
                    "cidr": "10.0.0.0/16",
                    "router": "10.0.254.1",
                    "dhcp": {"start": "10.0.250.2", "end": "10.0.252.254"},
                    "dns_servers": ["10.0.99.10", "10.0.99.3"],
                    "lease_time": 86400,
                    "subnets": {
                        "servers": {"cidr": "10.0.1.0/24", "purpose": "Servers"},
                        "nodes": {"cidr": "10.0.31.0/24", "purpose": "Nodes"},
                    },
                },
                "iot": {
                    "id": 200,
                    "purpose": "IoT",
                    "cidr": "10.1.0.0/16",
                    "router": "10.1.254.1",
                    "subnets": {
                        "streaming": {"cidr": "10.1.13.0/24", "purpose": "TVs", "kea_reservations": True},
                    },
                },
                "management": {
                    "id": 10,
                    "purpose": "Mgmt",
                    "cidr": "10.2.0.0/16",
                    "subnets": {"bmc": {"cidr": "10.2.1.0/24", "purpose": "BMCs"}},
                },
            },
            "loadbalancer_pools": {
                "mini": {
                    "cidr": "10.9.32.0/24",
                    "moves_to": "10.5.32.0/24",
                    "reserved": {
                        "envoy-internal": {"address": "10.9.32.1", "moves_to": "10.5.32.1"},
                        "loki": {"address": "10.9.32.200"},
                    },
                },
            },
        },
        "house": {
            "name": "House",
            "status": "permanent",
            "block": "10.4.0.0/14",
            "ipv6": {"he_prefix": "2001:db8::/48"},
            "vlans": {"trusted": {"id": 100, "purpose": "Trusted", "cidr": "10.5.0.0/16", "router": "10.5.0.254",
                                 "ipv6": "2001:db8:0:100::/64"}},
        },
    },
}

HOSTS = {
    "all": {
        "children": {
            "dns": {
                "hosts": {
                    "ns1": {"site": "one", "vlan": "lan", "address": "10.0.99.3", "dns_name": "ns1.example.org",
                            "purpose": "DNS",
                            "extra_addresses": [{"vlan": "iot", "address": "10.1.99.3"}]},
                }
            },
            "pis": {"children": {"dns": None}},
            "vms": {"children": {"guests": None}},
            "guests": {"hosts": {"vm1": {"site": "one", "vlan": "lan", "subnet": "servers",
                                          "address": "10.0.1.30", "purpose": "A VM"}}},
            "unmanaged": {
                "hosts": {
                    "nas": {
                        "site": "one", "vlan": "lan", "subnet": "servers", "address": "10.0.1.12",
                        "app_address": "10.0.1.13", "bmc_address": "10.2.1.12", "dns_name": "nas.example.org",
                        "purpose": "NAS",
                        "moves_to": {"site": "house", "vlan": "trusted", "address": "10.5.1.12",
                                     "app_address": "10.5.1.13", "bmc_address": "10.5.2.12"},
                    },
                    "node1": {"site": "one", "vlan": "lan", "subnet": "nodes", "address": "10.0.31.1",
                              "dns_name": "node1.example.org", "purpose": "Kubernetes",
                              "moves_to": {"site": "house", "vlan": "trusted", "address": "10.5.31.1"}},
                    "dns-vip": {"site": "one", "vlan": "lan", "address": "10.0.99.10", "purpose": "VIP"},
                }
            },
        }
    }
}


def _site(s):
    return {"slug": s}


def _ip(i, address, owner=None, kind="dcim.interface", iface=1, status="active", dns="", desc="",
        tags=(), role=None, moves=None):
    o = {"id": i, "address": address, "status": {"value": status}, "dns_name": dns, "description": desc,
         "tags": [{"slug": t} for t in tags], "role": {"value": role} if role else None,
         "custom_fields": {"moves_to": moves}, "assigned_object_type": None, "assigned_object_id": None,
         "assigned_object": None}
    if owner:
        o["assigned_object_type"] = kind
        o["assigned_object_id"] = iface
        key = "device" if kind == "dcim.interface" else "virtual_machine"
        o["assigned_object"] = {"id": iface, "name": "eth0", key: {"name": owner}}
    return o


def netbox(seeded: bool = True) -> dict:
    """NetBox listings matching SITES and HOSTS (before or after the seed)."""
    s = seeded
    vlans = [
        {"id": 1, "vid": 100, "name": "lan", "site": _site("one"), "description": "Trusted", "tags": [],
         "custom_fields": {"dhcp_router": "10.0.254.1" if s else None,
                           "dhcp_dns_servers": ["10.0.99.10", "10.0.99.3"] if s else None,
                           "dhcp_lease_time": 86400 if s else None}},
        {"id": 2, "vid": 200, "name": "iot", "site": _site("one"), "description": "IoT", "tags": [],
         "custom_fields": {"dhcp_router": "10.1.254.1" if s else None, "dhcp_dns_servers": None, "dhcp_lease_time": None}},
        {"id": 3, "vid": 10, "name": "management", "site": _site("one"), "description": "Mgmt", "tags": [],
         "custom_fields": {"dhcp_router": None, "dhcp_dns_servers": None, "dhcp_lease_time": None}},
        {"id": 4, "vid": 100, "name": "trusted", "site": _site("house"), "description": "Trusted", "tags": [],
         "custom_fields": {"dhcp_router": "10.5.0.254" if s else None, "dhcp_dns_servers": None, "dhcp_lease_time": None}},
    ]

    def pfx(i, prefix, site, vlan=None, kea=False, purpose=None, status="active", role=None, moves=None, name=None):
        return {"id": i, "prefix": prefix, "status": {"value": status}, "scope": _site(site),
                "vlan": {"id": vlan} if vlan else None, "role": {"slug": role} if role else None,
                "tags": [{"slug": "inventory-sync"}], "description": "x",
                "custom_fields": {"kea_reservations": kea, "purpose": purpose, "moves_to": moves,
                                  "subnet_name": name if s else None}}

    prefixes = [
        pfx(10, "10.0.0.0/14", "one", status="container"),
        pfx(11, "10.0.0.0/16", "one", 1),
        pfx(12, "10.0.1.0/24", "one", 1, purpose="Servers" if s else None, name="servers"),
        pfx(13, "10.0.31.0/24", "one", 1, purpose="Nodes" if s else None, name="nodes"),
        pfx(14, "10.1.0.0/16", "one", 2),
        pfx(15, "10.1.13.0/24", "one", 2, kea=s, purpose="TVs" if s else None, name="streaming"),
        pfx(16, "10.2.0.0/16", "one", 3),
        pfx(17, "10.2.1.0/24", "one", 3, purpose="BMCs" if s else None, name="bmc"),
        pfx(18, "10.9.32.0/24", "one", role="loadbalancer" if s else None, moves="10.5.32.0/24" if s else None),
        pfx(19, "10.4.0.0/14", "house", status="container"),
        pfx(20, "10.5.0.0/16", "house", 4),
        pfx(21, "2001:db8::/48", "house", status="container"),
        pfx(22, "2001:db8:0:100::/64", "house", 4),
    ]
    ranges = [{"id": 1, "start_address": "10.0.250.2/16", "end_address": "10.0.252.254/16",
               "tags": [{"slug": "dhcp"}, {"slug": "inventory-sync"}]}]
    tf = ("managed-by-terraform",)
    ips = [
        _ip(101, "10.0.99.3/16", "ns1", iface=1, dns="ns1.example.org", desc="DNS", tags=("inventory-sync",)),
        _ip(102, "10.1.99.3/16", "ns1", iface=1, desc="ns1 iot", tags=("inventory-sync",)),
        _ip(103, "10.0.1.30/16", "vm1", kind="virtualization.vminterface", iface=2, desc="A VM", tags=tf),
        _ip(104, "10.0.1.12/16", "nas", iface=3, dns="nas.example.org", desc="NAS", moves="10.5.1.12" if s else None),
        _ip(105, "10.0.1.13/16", "nas", iface=3, moves="10.5.1.13" if s else None),
        _ip(106, "10.2.1.12/16", "nas", iface=4, moves="10.5.2.12" if s else None),
        _ip(107, "10.0.31.1/16", "node1", iface=5, dns="node1.example.org", desc="Kubernetes", tags=tf,
            moves="10.5.31.1" if s else None),
        _ip(108, "10.0.99.10/16", role="vip", desc="dns-vip: VIP"),
    ]
    if s:
        ips += [
            _ip(109, "10.9.32.1/24", status="reserved", desc="envoy-internal", moves="10.5.32.1"),
            _ip(110, "10.9.32.200/24", status="reserved", desc="loki"),
        ]

    def dev(i, name, role, primary, tags=(), status="active", desc="", oob=None, site="one"):
        return {"id": i, "name": name, "site": _site(site), "role": {"slug": role}, "status": {"value": status},
                "description": desc, "tags": [{"slug": t} for t in tags], "primary_ip4": {"id": primary},
                "oob_ip": {"id": oob} if oob else None, "custom_fields": {"moves_to": None}}

    devices = [
        dev(1, "ns1", "dns", 101, tags=("ansible-managed",), desc="DNS"),
        dev(2, "nas", "unmanaged", 104, desc="NAS", oob=106),
        dev(3, "node1", "unmanaged", 107, tags=tf, desc="Kubernetes"),
    ]
    vms = [{"id": 1, "name": "vm1", "site": _site("one"), "role": {"slug": "guests"}, "status": {"value": "active"},
            "description": "A VM", "tags": [{"slug": "ansible-managed"}, {"slug": "managed-by-terraform"}],
            "primary_ip4": {"id": 103}, "cluster": {"name": "pve"}, "custom_fields": {}}]
    sites = [{"slug": "one", "name": "One", "status": {"value": "active"}},
             {"slug": "house", "name": "House", "status": {"value": "active"}}]
    return {"sites": sites, "aggregates": [{"prefix": "10.0.0.0/8"}], "prefixes": prefixes, "vlans": vlans, "ip_ranges": ranges, "ip_addresses": ips,
            "devices": devices, "vms": vms}


class FakeNetBox:
    """Applies PATCH and POST to listings in memory, as NetBox would (custom fields merge)."""

    PATHS = {"ipam/prefixes/": "prefixes", "ipam/vlans/": "vlans", "ipam/ip-addresses/": "ip_addresses",
             "dcim/devices/": "devices", "virtualization/virtual-machines/": "vms"}

    def __init__(self, data: dict):
        self.data = copy.deepcopy(data)
        self.calls: list[tuple[str, str]] = []

    def list(self, path):
        kind = next(k for k, v in load("inventory_parity").LISTINGS.items() if v == path)
        return copy.deepcopy(self.data.get(kind, []))

    def request(self, method, path, body=None):
        self.calls.append((method, path))
        base = next(p for p in self.PATHS if path.startswith(p))
        objs = self.data[self.PATHS[base]]
        if method == "POST":
            o = _ip(max(x["id"] for x in objs) + 1, body["address"], status=body.get("status", "active"),
                    desc=body.get("description", ""))
            o["custom_fields"].update(body.get("custom_fields") or {})
            if body.get("assigned_object_id"):
                o["assigned_object_type"] = body["assigned_object_type"]
                o["assigned_object_id"] = body["assigned_object_id"]
                owner = next(x for x in self.data["ip_addresses"]
                             if x["assigned_object_id"] == body["assigned_object_id"]
                             and x["assigned_object_type"] == body["assigned_object_type"])
                o["assigned_object"] = copy.deepcopy(owner["assigned_object"])
            o["tags"] = list(body.get("tags") or [])
            objs.append(o)
            return o
        oid = int(path[len(base):].strip("/"))
        o = next(x for x in objs if x["id"] == oid)
        for k, v in body.items():
            if k == "custom_fields":
                o.setdefault("custom_fields", {}).update(v)
            elif k == "status":
                o["status"] = {"value": v}
            else:
                o[k] = v
        return o
