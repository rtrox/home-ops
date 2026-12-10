"""Filters for the kea role: subnets from sites.yaml, reservations from NetBox,
and the guard that keeps core static hosts out of them.

Nothing here prints or returns a MAC except kea_subnets (the config itself) and
kea_netbox_reservations (the list the template reads), and both run under
no_log in the role. Errors name addresses and hosts only.
"""

from __future__ import annotations

import ipaddress
import re

try:
    from ansible.errors import AnsibleFilterError
except ImportError:  # the unit tests run without Ansible
    class AnsibleFilterError(Exception):
        pass

MAC_RE = re.compile(r"^([0-9a-f]{2}:){5}[0-9a-f]{2}$")


def _ip(value: str) -> ipaddress.IPv4Address:
    # NetBox addresses carry a prefix length (172.23.10.5/16).
    return ipaddress.ip_interface(str(value)).ip


# A single DNS label: letters, digits and inner hyphens, at most 63 characters.
# Kea's match() is a full match (std::regex_match), so no anchors.
LABEL_RE = "[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?"


def kea_hostname_expr(prefix="dhcp"):
    """A libdhcp_ddns_tuning hostname-expr that keeps only the client's first label.

    The client's candidate name is the FQDN option's (81) domain name if it
    has one, else the Host Name option's (12). Option 81's text form is
    `... domain-name='<name>' (full|partial)`, so the name is the second field
    split on a single quote (0x27). Only its first label is kept:
      - no name option at all: '' (the hook changes nothing, and Kea's
        ddns-replace-client-name `when-not-present` generates
        <prefix>-<address>);
      - a valid label: that label, lower-cased; the hook qualifies a single
        label with the subnet's ddns-qualifying-suffix;
      - anything else (empty, escapes, underscores, too long): <prefix>-<address>,
        the same name Kea would generate, from the requested address (option
        50, INIT/SELECTING) or ciaddr (renewing). The hook's result is not
        sanitised by Kea, so nothing unchecked may reach it.
    A client's FQDN is therefore never used as is: its domain part is dropped.
    """
    fqdn_label = "split(split(option[81].text, 0x27, 2), '.', 1)"
    host_label = "split(option[12].text, '.', 1)"
    # Option 81's first label if it has one, else option 12's (Windows can send
    # an empty FQDN alongside a host name).
    label = (
        f"ifelse(option[81].exists and not ({fqdn_label} == ''), {fqdn_label}, "
        f"ifelse(option[12].exists, {host_label}, ''))"
    )
    addr = "ifelse(option[50].exists, option[50].hex, pkt4.ciaddr)"
    octets = " + '-' + ".join(f"uint8totext(substring({addr}, {i}, 1))" for i in range(4))
    generated = f"'{prefix}-' + {octets}"
    # '' only when the client sent no name option at all; once it sent one, the
    # result is never empty, so Kea's own name (the client's FQDN) never wins.
    return (
        f"ifelse(not option[81].exists and not option[12].exists, '', "
        f"ifelse(match('{LABEL_RE}', {label}), lcase({label}), {generated}))"
    )


def kea_subnets(site_vlans, serve, reservations=None, keep_hostnames=None, suffix="apt.rtrox.io.", prefix="dhcp"):
    """One subnet4 entry per VLAN named in `serve`, in VLAN-id order.

    The subnet id is the VLAN id, so it never changes when the list does (Kea
    keys leases by subnet id). Pools send DDNS updates; the subnet itself
    doesn't (the global default is off), so a reservation outside the pool gets
    no DNS update: its PTR would fall outside what Knot lets the kea-ddns key
    write.

    Names go under a per-VLAN suffix, <vlan>.<suffix>. VLANs in
    `keep_hostnames` keep the client's first label (ddns-tuning expression,
    `when-not-present`); the others always get a generated name (`always`).
    """
    reservations = reservations or []
    keep_hostnames = keep_hostnames or []
    unknown = [v for v in list(serve) + list(keep_hostnames) if v not in site_vlans]
    if unknown:
        raise AnsibleFilterError(f"kea_serve_vlans or kea_ddns_keep_hostnames names VLANs this site doesn't have: {unknown}")
    if not re.match(r"^[a-z0-9-]+$", prefix):
        raise AnsibleFilterError(f"kea_ddns_generated_prefix must be one lower-case label: {prefix}")
    subnets = []
    for name in sorted(set(serve), key=lambda n: int(site_vlans[n]["id"])):
        v = site_vlans[name]
        net = ipaddress.ip_network(v["cidr"])
        start, end = ipaddress.ip_address(v["dhcp"]["start"]), ipaddress.ip_address(v["dhcp"]["end"])
        if start not in net or end not in net or start > end:
            raise AnsibleFilterError(f"VLAN {name}: pool {start}-{end} is not inside {net}")
        if ipaddress.ip_address(v["router"]) not in net:
            raise AnsibleFilterError(f"VLAN {name}: router {v['router']} is not inside {net}")
        keep = name in keep_hostnames
        context = {"vlan": name}
        if keep:
            context["ddns-tuning"] = {"hostname-expr": kea_hostname_expr(prefix)}
        subnet = {
            "id": int(v["id"]),
            "subnet": str(net),
            "user-context": context,
            "ddns-qualifying-suffix": f"{name}.{suffix.rstrip('.')}.",
            "ddns-replace-client-name": "when-not-present" if keep else "always",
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


def kea_netbox_reservations(ip_results, dcim_interfaces, vm_interfaces, devices, vms, guard_cluster):
    """Join NetBox's tagged IPs with their interfaces' primary MACs.

    ip_results: the IPs tagged dhcp-reservation (queried with status=active).
    dcim_interfaces, vm_interfaces: their interfaces. devices, vms: the
    interfaces' parent devices and VMs, fetched by id.

    Returns {reservations: [{address, mac, host, interface}], problems: [str]}.
    A problem (naming the address and host only, never a MAC) is:
      - an IP that isn't `active` (the query asks for active ones only; one
        that slips through fails rather than reserves);
      - an IP with no interface, or whose interface's parent device or VM is
        missing or isn't `active` (discovery creates `planned` devices);
      - a VM of the guard_cluster (Proxmox guests are core, static hosts), or a
        VM with no cluster (fail closed: can't tell it isn't a guest);
      - an interface with no valid primary MAC;
      - an address or MAC reserved twice.
    The role fails on any. Problems are returned, not raised, so the role can
    print them from a task that holds no MACs.
    """
    problems = []
    if not guard_cluster:
        problems.append("kea_guard_vm_cluster is empty (fail closed: Proxmox guests couldn't be told apart)")
    devices = {d["id"]: d for d in (devices or [])}
    vms = {v["id"]: v for v in (vms or [])}
    ifaces = {("dcim.interface", i["id"]): i for i in dcim_interfaces}
    ifaces.update({("virtualization.vminterface", i["id"]): i for i in vm_interfaces})
    out = []
    for ip in ip_results:
        addr = str(_ip(ip["address"]))
        ip_status = _status(ip)
        if ip_status != "active":
            problems.append(f"{addr}: IP status is {ip_status or 'unknown'}, not active")
            continue
        key = (ip.get("assigned_object_type"), ip.get("assigned_object_id"))
        iface = ifaces.get(key)
        if iface is None:
            problems.append(f"{addr}: not assigned to an interface")
            continue
        if iface.get("device"):
            ref, parents, kind = iface["device"], devices, "device"
        elif iface.get("virtual_machine"):
            ref, parents, kind = iface["virtual_machine"], vms, "VM"
        else:
            problems.append(f"{addr}: its interface has no device or VM")
            continue
        host = ref.get("name") or "?"
        parent = parents.get(ref.get("id"))
        if parent is None:
            problems.append(f"{addr} ({host}): {kind} not found in NetBox")
            continue
        parent_status = _status(parent)
        if parent_status != "active":
            problems.append(f"{addr} ({host}): {kind} status is {parent_status or 'unknown'}, not active")
            continue
        if kind == "VM":
            cluster = (parent.get("cluster") or {}).get("name")
            if not cluster:
                problems.append(f"{addr} ({host}): VM with no cluster in NetBox (can't tell it isn't a Proxmox guest)")
                continue
            if cluster == guard_cluster:
                problems.append(f"{addr} ({host}): VM in cluster {guard_cluster} (a Proxmox guest is core, never DHCP)")
                continue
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


def _status(obj):
    """NetBox's status, {value, label} in the API, or a plain string."""
    s = obj.get("status")
    if isinstance(s, dict):
        s = s.get("value")
    return str(s) if s else ""


def kea_guard_sources(hosts, sites, guard_roles, guard_hosts, guard_subnets, served_vlans, site):
    """What a reservation may never take, from the inventory and sites.yaml.

    hosts: [{name, role, managed, virtual, addresses: [...], vips: [...]}],
    one per inventory host, any NetBox status (built in tasks/guard.yaml);
    virtual: a Proxmox guest (the `vms` group, is_virtual in cluster pve).
    Guarded hosts: tagged ansible-managed (any status), or whose NetBox role
    is in guard_roles, or named in guard_hosts, or a Proxmox guest. Their addresses, and every
    host's keepalived VIPs, are guarded addresses.
    Guarded networks: every sites.yaml subnet named in guard_subnets (all
    sites), every LoadBalancer pool (cidr and moves_to).
    Guarded addresses also: every VLAN's router (all sites), and the served
    VLANs' dns_servers.

    Returns {addresses: [{address, host}], networks: [{cidr, label}],
    problems: [str]}. A problem is an expected source that came back empty: no
    guarded host, a guard_hosts name the inventory lacks, a guarded host with
    no address, a guard_subnets name no site has, no LoadBalancer pool, a VLAN
    of this site with no router. The role fails on any rather than guard less.
    """
    problems, addresses, networks = [], [], []
    by_name = {h["name"]: h for h in hosts}
    for name in guard_hosts:
        if name not in by_name:
            problems.append(f"kea_guard_hosts: {name} is not in the inventory")
    guarded = [
        h for h in hosts
        if h.get("managed") or h.get("virtual") or h.get("role") in guard_roles or h["name"] in guard_hosts
    ]
    if not guarded:
        problems.append("no guarded host (no ansible-managed host, none in kea_guard_roles or kea_guard_hosts)")
    if not any(h.get("virtual") for h in hosts):
        problems.append("no Proxmox guest in the inventory (the vms group is empty)")
    for h in guarded:
        addrs = [a for a in h.get("addresses", []) if a]
        if not addrs:
            problems.append(f"guarded host {h['name']} has no address")
        addresses += [{"address": a, "host": h["name"]} for a in addrs]
    for h in hosts:
        addresses += [{"address": a, "host": f"the VIP of {h['name']}"} for a in h.get("vips", []) if a]
    found = set()
    for sname, s in sites.items():
        for vname, v in (s.get("vlans") or {}).items():
            if v.get("router"):
                addresses.append({"address": v["router"], "host": f"the {sname} {vname} router"})
            elif sname == site:
                problems.append(f"VLAN {vname} of {sname} has no router in sites.yaml")
            for subname, sub in (v.get("subnets") or {}).items():
                if subname in guard_subnets:
                    found.add(subname)
                    networks.append({"cidr": sub["cidr"], "label": f"{sname} {vname} {subname}"})
        for pname, p in (s.get("loadbalancer_pools") or {}).items():
            for c in (p.get("cidr"), p.get("moves_to")):
                if c:
                    networks.append({"cidr": c, "label": f"{sname} LoadBalancer pool {pname}"})
    for subname in guard_subnets:
        if subname not in found:
            problems.append(f"kea_guard_subnets: no site has a subnet named {subname}")
    if not any("LoadBalancer" in n["label"] for n in networks):
        problems.append("no LoadBalancer pool in sites.yaml")
    site_vlans = (sites.get(site) or {}).get("vlans") or {}
    for vname in served_vlans:
        for d in (site_vlans.get(vname) or {}).get("dns_servers") or []:
            addresses.append({"address": d, "host": f"a {vname} DNS server"})
    return {"addresses": addresses, "networks": networks, "problems": problems}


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
            hits.append({"address": str(ip), "host": r["host"], "reason": f"address of {by_addr[str(ip)]}"})
            continue
        for net, label in nets:
            if ip in net:
                hits.append({"address": str(ip), "host": r["host"], "reason": f"inside {label} {net}"})
                break
    return hits


def kea_expr_check_config(exprs):
    """A throwaway kea-dhcp4 config that only parses `exprs`.

    Each expression becomes a client class's `template-test`, which kea-dhcp4
    parses (string mode, the parser ddns-tuning uses) under -t. Holds no
    secret and no MAC.
    """
    return {"Dhcp4": {"client-classes": [
        {"name": f"ddns-expr-{i}", "template-test": e} for i, e in enumerate(exprs)
    ]}}


class FilterModule:
    def filters(self):
        return {
            "kea_subnets": kea_subnets,
            "kea_hostname_expr": kea_hostname_expr,
            "kea_netbox_reservations": kea_netbox_reservations,
            "kea_core_conflicts": kea_core_conflicts,
            "kea_guard_sources": kea_guard_sources,
            "kea_expr_check_config": kea_expr_check_config,
        }
