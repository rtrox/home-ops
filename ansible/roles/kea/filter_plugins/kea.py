"""Filters for the kea role: subnets from sites.yaml, reservations from NetBox,
and the guard that keeps core static hosts out of them.

Nothing here prints or returns a MAC except kea_subnets (the config itself) and
kea_netbox_reservations (the list the template reads), and both run under
no_log in the role. Errors name addresses and hosts only.
"""

from __future__ import annotations

import ipaddress
import re

from ansible.errors import AnsibleFilterError

MAC_RE = re.compile(r"^([0-9a-f]{2}:){5}[0-9a-f]{2}$")


def _ip(value: str) -> ipaddress.IPv4Address:
    # NetBox addresses carry a prefix length (172.23.10.5/16).
    return ipaddress.ip_interface(str(value)).ip


def kea_subnets(site_vlans, serve, reservations=None):
    """One subnet4 entry per VLAN named in `serve`, in VLAN-id order.

    The subnet id is the VLAN id, so it never changes when the list does (Kea
    keys leases by subnet id). Pools send DDNS updates; the subnet itself
    doesn't (the global default is off), so a reservation outside the pool gets
    no DNS update: its PTR would fall outside what Knot lets the kea-ddns key
    write.
    """
    reservations = reservations or []
    unknown = [v for v in serve if v not in site_vlans]
    if unknown:
        raise AnsibleFilterError(f"kea_serve_vlans names VLANs this site doesn't have: {unknown}")
    subnets = []
    for name in sorted(set(serve), key=lambda n: int(site_vlans[n]["id"])):
        v = site_vlans[name]
        net = ipaddress.ip_network(v["cidr"])
        start, end = ipaddress.ip_address(v["dhcp"]["start"]), ipaddress.ip_address(v["dhcp"]["end"])
        if start not in net or end not in net or start > end:
            raise AnsibleFilterError(f"VLAN {name}: pool {start}-{end} is not inside {net}")
        if ipaddress.ip_address(v["router"]) not in net:
            raise AnsibleFilterError(f"VLAN {name}: router {v['router']} is not inside {net}")
        subnet = {
            "id": int(v["id"]),
            "subnet": str(net),
            "user-context": {"vlan": name},
            "valid-lifetime": int(v["lease_time"]),
            "pools": [{"pool": f"{start} - {end}", "ddns-send-updates": True}],
            "option-data": [
                {"name": "routers", "data": str(v["router"])},
                {"name": "domain-name-servers", "data": ", ".join(str(s) for s in v["dns_servers"])},
            ],
        }
        mine = [r for r in reservations if _ip(r["address"]) in net]
        if mine:
            subnet["reservations"] = [
                {
                    "hw-address": r["mac"],
                    "ip-address": str(_ip(r["address"])),
                    "user-context": {"host": r["host"]},
                }
                for r in sorted(mine, key=lambda r: _ip(r["address"]))
            ]
        subnets.append(subnet)
    return subnets


def kea_netbox_reservations(ip_results, dcim_interfaces, vm_interfaces):
    """Join NetBox's tagged IPs with their interfaces' primary MACs.

    Returns {reservations: [{address, mac, host, interface}], problems: [str]}.
    A problem (naming the address and host only, never a MAC) is an IP with no
    interface, an interface with no valid primary MAC, or an address or MAC
    reserved twice; the role fails on any. Problems are returned, not raised,
    so the role can print them from a task that holds no MACs.
    """
    ifaces = {("dcim.interface", i["id"]): i for i in dcim_interfaces}
    ifaces.update({("virtualization.vminterface", i["id"]): i for i in vm_interfaces})
    out, problems = [], []
    for ip in ip_results:
        addr = str(_ip(ip["address"]))
        key = (ip.get("assigned_object_type"), ip.get("assigned_object_id"))
        iface = ifaces.get(key)
        if iface is None:
            problems.append(f"{addr}: not assigned to an interface")
            continue
        parent = iface.get("device") or iface.get("virtual_machine") or {}
        host = parent.get("name") or "?"
        mac = ((iface.get("primary_mac_address") or {}).get("mac_address") or "").lower().replace("-", ":")
        if not MAC_RE.match(mac):
            problems.append(f"{addr} ({host}): its interface has no valid primary MAC")
            continue
        out.append({"address": addr, "mac": mac, "host": host, "interface": iface.get("name", "?")})
    seen_addr, seen_mac = {}, {}
    for r in out:
        if r["address"] in seen_addr:
            problems.append(f"{r['address']}: tagged twice ({seen_addr[r['address']]}, {r['host']})")
        seen_addr[r["address"]] = r["host"]
        if r["mac"] in seen_mac:
            problems.append(f"{r['address']} ({r['host']}): same MAC as {seen_mac[r['mac']]}")
        seen_mac[r["mac"]] = f"{r['address']} ({r['host']})"
    return {"reservations": out, "problems": problems}


def kea_core_conflicts(reservations, core_addresses, core_networks):
    """Reservations that hit a core static host.

    core_addresses: [{address, host}] (host addresses and VIPs).
    core_networks: [{cidr, label}] (mini-nodes subnets, LoadBalancer pools).
    Returns [{address, host, reason}], never a MAC.
    """
    by_addr = {}
    for c in core_addresses:
        try:
            by_addr.setdefault(str(_ip(c["address"])), c["host"])
        except (KeyError, ValueError):
            continue  # empty, or a name (ansible_host can be one), not an address
    nets = [(ipaddress.ip_network(n["cidr"], strict=False), n["label"]) for n in core_networks if n.get("cidr")]
    hits = []
    for r in reservations:
        ip = _ip(r["address"])
        if str(ip) in by_addr:
            hits.append({"address": str(ip), "host": r["host"], "reason": f"core host {by_addr[str(ip)]}"})
            continue
        for net, label in nets:
            if ip in net:
                hits.append({"address": str(ip), "host": r["host"], "reason": f"inside {label} {net}"})
                break
    return hits


class FilterModule:
    def filters(self):
        return {
            "kea_subnets": kea_subnets,
            "kea_netbox_reservations": kea_netbox_reservations,
            "kea_core_conflicts": kea_core_conflicts,
        }
