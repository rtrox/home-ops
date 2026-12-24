"""Filters for the kea role: subnets from NetBox's IPAM (the netbox_ipam
lookup gives the VLANs in the shape inventory/sites.yaml had, #2920 C3),
reservations from NetBox, and the guard that keeps core static hosts out of
them.

Nothing here prints or returns a MAC except kea_subnets (the config itself),
kea_netbox_reservations (the list the template reads) and kea_reservation_lists /
kea_reservations_json (the include files' content); the role runs them under
no_log and the reservation sync (files/kea-reservation-sync, which imports this
file on the host) never logs them. Errors name addresses and hosts only.
"""

from __future__ import annotations

import ipaddress
import json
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


# The client class a reservation with a `hostname` joins (reservation
# `client-classes`). Defined in the Dhcp4 config (templates/kea-dhcp4.conf.j2)
# with no test, so nothing else ever joins it. The ddns-tuning expression
# returns '' for its members, which leaves the reservation's hostname alone.
RESERVED_CLASS = "named-reservation"
_LABEL_FULL = re.compile(LABEL_RE + r"\Z")


def kea_reservation_hostname(name):
    """A NetBox device or VM name as the DNS label Kea publishes, or None.

    The first label of the name (`sonos-kitchen.rtrox.io` gives
    `sonos-kitchen`), lower-cased, only if it is a valid DNS label (letters,
    digits and inner hyphens, at most 63 characters). Anything else (empty,
    underscores, spaces) gives None, so the reservation carries no hostname
    and the client's name or the generated `dhcp-<address>` applies.
    """
    if not isinstance(name, str):
        return None
    label = name.strip().split(".", 1)[0].lower()
    return label if _LABEL_FULL.match(label) else None


# Labels many devices send (phones, tablets, ESP boards): under
# check-with-dhcid only the first of them would get the name. Regexes, matched
# against the lower-cased label, as a whole (no `^`/`$` needed, but harmless).
DEFAULT_GENERIC_NAMES = [
    "^iphone$", "^ipad$", "^watch$", "^android-[0-9a-f]+$", "^esp-[0-9a-f]+$",
    "^galaxy-.*$", "^macbook(-(pro|air))?$",
]
# `-<octet>-<octet>` is at most 8 characters, so a base of 55 keeps the label
# within 63.
_BASE_MAX = 63 - len("-255-255")


def _lower_pattern(pattern):
    """Lower-case a regex, except the characters an escape (`\\D`) names."""
    out, escaped = [], False
    for ch in str(pattern):
        out.append(ch if escaped else ch.lower())
        escaped = ch == "\\" and not escaped
    return "".join(out)


def kea_generic_names_regex(generic_names):
    """The generic-name regexes as one alternation for Kea's match(), or ''.

    Case-insensitive: the label is lower-cased before it is tested, so the
    patterns are lower-cased here (escapes kept). Each must compile and may
    not contain a single quote (it sits inside Kea's quoted string).
    """
    parts = []
    for pattern in generic_names or []:
        if not isinstance(pattern, str) or not pattern or "'" in pattern:
            raise AnsibleFilterError(f"kea_ddns_generic_names: not a usable regex: {pattern!r}")
        pattern = _lower_pattern(pattern)
        try:
            re.compile(pattern)
        except re.error as e:
            raise AnsibleFilterError(f"kea_ddns_generic_names: {pattern!r} is not a regex: {e}")
        parts.append(f"(?:{pattern})")
    return "|".join(parts)


def kea_hostname_expr(prefix="dhcp", generic_names=DEFAULT_GENERIC_NAMES):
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

    A valid label that matches one of `generic_names` (regexes, case-insensitive,
    e.g. `^iphone$`) is not unique to its client, and under check-with-dhcid
    only the first client to register it would get the name. It gets the
    requested address's last two octets appended, `iphone-250-14`, the base
    cut to keep the label within 63 characters. Other labels stay as they are.

    The hook replaces the hostname Kea formed (the reservation's, if there is
    one) with a non-empty result (Kea 3.0, ddns_tuning_callouts.cc, ddns4_update:
    `!calc_hostname.empty() && calc_hostname != hostname`). So a client in the
    RESERVED_CLASS (its reservation carries a hostname) gets '' and keeps the
    reserved name; it is evaluated after the reservation's classes are added.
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
    kept = f"lcase({label})"
    generic = kea_generic_names_regex(generic_names)
    if generic:
        tail = " + '-' + ".join(f"uint8totext(substring({addr}, {i}, 1))" for i in (2, 3))
        kept = (
            f"ifelse(match('{generic}', {kept}), "
            f"substring({kept}, 0, {_BASE_MAX}) + '-' + {tail}, {kept})"
        )
    # '' only when the client sent no name option at all; once it sent one, the
    # result is never empty, so Kea's own name (the client's FQDN) never wins.
    return (
        f"ifelse(member('{RESERVED_CLASS}'), '', "
        f"ifelse(not option[81].exists and not option[12].exists, '', "
        f"ifelse(match('{LABEL_RE}', {label}), {kept}, {generated})))"
    )


def kea_subnets(site_vlans, serve, reservations=None, keep_hostnames=None, suffix="apt.rtrox.io.", prefix="dhcp",
                generic_names=DEFAULT_GENERIC_NAMES):
    """One subnet4 entry per VLAN named in `serve`, in VLAN-id order.

    The subnet id is the VLAN id, so it never changes when the list does (Kea
    keys leases by subnet id). Pools send DDNS updates. The subnet itself
    doesn't (the global default is off), unless the VLAN has a subnet flagged
    `kea_reservations` in NetBox: a reservation outside the pool can only
    sit in one of those (kea_reservation_misplaced fails any other), whose PTRs
    Knot lets the kea-ddns key write, so the subnet sends updates too. Only the
    pool and the reservations are ever handed out, so this widens nothing
    else. It depends on the site's VLANs only, never on the reservations, so
    everything but each subnet's `reservations` list is the same whatever
    NetBox holds: the reservation sync (files/kea-reservation-sync) rewrites
    only those lists (kea_reservation_lists, the include files).

    A reservation carries `hostname` (the NetBox name's first label, see
    kea_reservation_hostname) and joins RESERVED_CLASS, so the ddns-tuning
    expression leaves that name alone. Two reservations of one VLAN may not
    share a hostname.

    Names go under a per-VLAN suffix, <vlan>.<suffix>. VLANs in
    `keep_hostnames` keep the client's first label (ddns-tuning expression,
    `when-not-present`, generic ones suffixed, see kea_hostname_expr); the
    others always get a generated name (`always`).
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
        # subnet-name is the key Stork shows as the subnet's name (its list view
        # and filters, and the Grafana leases dashboard); description is the
        # VLAN's purpose.
        context = {"vlan": name, "subnet-name": name}
        if v.get("purpose"):
            context["description"] = str(v["purpose"])
        if keep:
            context["ddns-tuning"] = {"hostname-expr": kea_hostname_expr(prefix, generic_names)}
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
        bad = kea_reservation_misplaced(mine, {name: v})
        if bad:
            raise AnsibleFilterError(
                "reservations outside the pool and the kea_reservations subnets: "
                + "; ".join(f"{b['address']} ({b['host']}): {b['reason']}" for b in bad)
            )
        if mine:
            out, seen = [], {}
            for r in sorted(mine, key=lambda r: _ip(r["address"])):
                entry = {
                    "hw-address": r["mac"],
                    "ip-address": str(_ip(r["address"])),
                    "user-context": {"host": r["host"]},
                }
                hostname = kea_reservation_hostname(r["host"])
                if hostname:
                    if hostname in seen:
                        raise AnsibleFilterError(
                            f"VLAN {name}: {r['address']} ({r['host']}) and {seen[hostname]} both give the DNS name {hostname}"
                        )
                    seen[hostname] = f"{r['address']} ({r['host']})"
                    entry["hostname"] = hostname
                    entry["client-classes"] = [RESERVED_CLASS]
                out.append(entry)
            subnet["reservations"] = out
        if any(s.get("kea_reservations") for s in (v.get("subnets") or {}).values()):
            subnet["ddns-send-updates"] = True
        subnets.append(subnet)
    return subnets


# The include files. Each served subnet's `reservations` is read from
# <dir>/<vlan>.json through Kea's <?include "<path>"?> directive (a parser
# directive, valid in place of any JSON value: checked with kea-dhcp4 -t on
# Kea 3.0.5). The template writes a marker string where the directive goes
# (to_nice_json can't emit one) and kea_include_directives swaps it in.
INCLUDE_MARK = "@@kea-include:"
_INCLUDE_RE = re.compile(r'"' + re.escape(INCLUDE_MARK) + r'(/[A-Za-z0-9._/-]+)@@"')
_VLAN_FILE = re.compile(r"^[a-z0-9-]+$")


def kea_reservation_path(directory, vlan):
    """The include file of one VLAN's reservations: <directory>/<vlan>.json."""
    if not _VLAN_FILE.match(str(vlan)):
        raise AnsibleFilterError(f"VLAN name {vlan!r} can't name an include file")
    if not re.match(r"^/[A-Za-z0-9._/-]+$", str(directory)):
        raise AnsibleFilterError(f"kea_reservations_dir {directory!r} must be an absolute plain path")
    return f"{str(directory).rstrip('/')}/{vlan}.json"


def kea_reservation_paths(vlans, directory):
    """The include files of these VLANs."""
    return [kea_reservation_path(directory, v) for v in vlans]


def kea_reservation_lists(subnets):
    """{vlan: reservations} for every subnet kea_subnets rendered, [] if none."""
    return {s["user-context"]["vlan"]: list(s.get("reservations") or []) for s in subnets}


def kea_reservations_json(reservations):
    """One include file's text. The apply and the sync both write exactly this,
    so the sync can tell a change by comparing text."""
    return json.dumps(list(reservations), indent=2, sort_keys=True) + "\n"


def kea_subnets_with_includes(subnets, directory):
    """The subnets with each `reservations` replaced by the include marker."""
    out = []
    for s in subnets:
        s = dict(s)
        s["reservations"] = INCLUDE_MARK + kea_reservation_path(directory, s["user-context"]["vlan"]) + "@@"
        out.append(s)
    return out


def kea_include_directives(text):
    """Swap each JSON string marker for Kea's <?include "<path>"?> directive."""
    return _INCLUDE_RE.sub(lambda m: f'<?include "{m.group(1)}"?>', text)


def kea_include_paths(text):
    """The paths of the <?include?> directives in a Kea config's text."""
    return re.findall(r'<\?include\s*"([^"]+)"\s*\?>', text)


def kea_reservation_misplaced(reservations, site_vlans, serve=None):
    """Reservations that are neither in their VLAN's pool nor in one of its
    subnets flagged `kea_reservations` (NetBox).

    Only reservations inside one of the served VLANs' CIDRs are looked at
    (`serve` defaults to every VLAN in site_vlans); others aren't rendered.
    Knot lets the kea-ddns key write PTRs only in the pools' /24s and the
    flagged subnets' /24s, and core hosts live in the other subnets, so a
    reservation elsewhere in a served VLAN is refused.
    Returns [{address, host, reason}], never a MAC.
    """
    hits = []
    for name in (serve if serve is not None else site_vlans):
        v = site_vlans[name]
        net = ipaddress.ip_network(v["cidr"])
        start, end = ipaddress.ip_address(v["dhcp"]["start"]), ipaddress.ip_address(v["dhcp"]["end"])
        flagged = [
            ipaddress.ip_network(s["cidr"], strict=False)
            for s in (v.get("subnets") or {}).values() if s.get("kea_reservations")
        ]
        for r in reservations:
            ip = _ip(r["address"])
            if ip not in net or start <= ip <= end or any(ip in f for f in flagged):
                continue
            hits.append({
                "address": str(ip), "host": r.get("host", "?"),
                "reason": f"not in the {name} pool or a kea_reservations subnet of it",
            })
    return hits


def _slug(value):
    """A role slug or group name, compared with - and _ as one."""
    return str(value or "").strip().lower().replace("-", "_")


def _guarded_host(parent, host, guard_roles, guard_hosts, managed_tag):
    """Why NetBox says this device or VM is a core host, or ''. Read live from
    the fetched object (its tags, role and name), whatever its status."""
    tags = {_slug(t.get("slug") if isinstance(t, dict) else t) for t in parent.get("tags") or []}
    if managed_tag and _slug(managed_tag) in tags:
        return f"tagged {managed_tag}"
    role = parent.get("role") or {}
    slug = _slug(role.get("slug") if isinstance(role, dict) else role)
    if slug and slug in {_slug(r) for r in guard_roles or []}:
        return f"role {slug} is guarded"
    names = {str(h).lower() for h in guard_hosts or []}
    if str(parent.get("name") or host).lower() in names:
        return "a host kea_guard_hosts names"
    return ""


def kea_netbox_reservations(ip_results, dcim_interfaces, vm_interfaces, devices, vms, guard_cluster,
                            guard_roles=None, guard_hosts=None, managed_tag="ansible-managed"):
    """Join NetBox's tagged IPs with their interfaces' primary MACs.

    ip_results: the IPs tagged dhcp-reservation (queried with status=active).
    dcim_interfaces, vm_interfaces: their interfaces. devices, vms: the
    interfaces' parent devices and VMs, fetched by id.

    The host-level guard runs here, live from NetBox, so the apply and the
    reservation sync check it the same way: a parent device or VM tagged
    `managed_tag` (ansible-managed), with a role in `guard_roles`
    (kea_guard_roles) or named in `guard_hosts` (kea_guard_hosts) is a problem,
    whatever its status. The address-level guard (kea_core_conflicts) reads
    the inventory instead.

    Returns {reservations: [{address, mac, host, interface}], problems: [str]}.
    A problem (naming the address and host only, never a MAC) is:
      - an IP that isn't `active` (the query asks for active ones only; one
        that slips through fails rather than reserves);
      - an IP with no interface, or whose interface's parent device or VM is
        missing, guarded (above) or isn't `active` (discovery creates
        `planned` devices);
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
        guarded = _guarded_host(parent, host, guard_roles, guard_hosts, managed_tag)
        if guarded:
            problems.append(f"{addr} ({host}): {guarded} (core, never DHCP)")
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


def kea_guard_sources(hosts, sites, guard_roles, guard_hosts, guard_subnets, served_vlans, site, expected=None,
                      require_moves_to=False):
    """What a reservation may never take, from the inventory and NetBox's IPAM.

    hosts: [{name, role, managed, virtual, addresses: [...], vips: [...]}],
    one per inventory host, any NetBox status (built in tasks/guard.yaml);
    virtual: a Proxmox guest (the `vms` group, is_virtual in cluster pve).
    Guarded hosts: tagged ansible-managed (any status), or whose NetBox role
    is in guard_roles, or named in guard_hosts, or a Proxmox guest. Their addresses, and every
    host's keepalived VIPs, are guarded addresses.
    sites: every site's VLANs and LoadBalancer pools in sites.yaml's shape
    (the netbox_ipam lookup's `sites`).
    Guarded networks: every subnet named in guard_subnets (all
    sites), every LoadBalancer pool (cidr and moves_to).
    Guarded addresses also: every VLAN's router (all sites), and the served
    VLANs' dns_servers.

    expected (kea_guard_expected): {site: {subnets: [names], pools: [names]}},
    what each site must still have, so deleting one site's copy of a guarded
    subnet (or a whole site, or a pool) can't shrink the guard silently.
    require_moves_to: every expected pool must have a moves_to (the guard
    covers the pool's future range too, as it did from sites.yaml).

    Returns {addresses: [{address, host}], networks: [{cidr, label}],
    problems: [str]}. A problem is an expected source that came back empty: no
    guarded host, a guard_hosts name the inventory lacks, a guarded host with
    no address, a guard_subnets name no site has, no LoadBalancer pool, a VLAN
    of this site with no router, an expected site, subnet or pool missing, or
    an expected pool without moves_to. The role fails on any rather than guard
    less.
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
                problems.append(f"VLAN {vname} of {sname} has no router (dhcp_router) in NetBox")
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
        problems.append("no LoadBalancer pool (prefix with role loadbalancer) in NetBox")
    for sname, want in (expected or {}).items():
        s = sites.get(sname)
        if s is None:
            problems.append(f"kea_guard_expected: site {sname} is not in NetBox (no VLAN or LoadBalancer pool)")
            continue
        have = {n for v in (s.get("vlans") or {}).values() for n in (v.get("subnets") or {})}
        for subname in (want or {}).get("subnets") or []:
            if subname not in guard_subnets:
                problems.append(f"kea_guard_expected: {sname} subnet {subname} is not in kea_guard_subnets")
            elif subname not in have:
                problems.append(f"kea_guard_expected: site {sname} has no subnet named {subname} in NetBox")
        pools = s.get("loadbalancer_pools") or {}
        for pname in (want or {}).get("pools") or []:
            if pname not in pools:
                problems.append(f"kea_guard_expected: site {sname} has no LoadBalancer pool {pname} in NetBox "
                                "(a prefix with role loadbalancer, described '<name> LoadBalancer pool')")
            elif require_moves_to and not pools[pname].get("moves_to"):
                problems.append(f"kea_guard_expected: LoadBalancer pool {pname} of {sname} has no moves_to in NetBox")
    site_vlans = (sites.get(site) or {}).get("vlans") or {}
    for vname in served_vlans:
        for d in (site_vlans.get(vname) or {}).get("dns_servers") or []:
            addresses.append({"address": d, "host": f"a {vname} DNS server"})
    return {"addresses": addresses, "networks": networks, "problems": problems}


def _pool_slash24s(v):
    """The /24s the VLAN's DHCP pool touches, first to last."""
    start, end = ipaddress.ip_address(v["dhcp"]["start"]), ipaddress.ip_address(v["dhcp"]["end"])
    n = ipaddress.ip_network(f"{start}/24", strict=False)
    last = ipaddress.ip_network(f"{end}/24", strict=False)
    out = [n]
    while n != last and len(out) <= 256:
        n = ipaddress.ip_network(f"{n.broadcast_address + 1}/24")
        out.append(n)
    return out


def kea_pool_conflicts(site_vlans, serve, guard_addresses, guard_networks, inventory_addresses, reserved=()):
    """Static or core addresses in a /24 a served VLAN's DHCP pool touches.

    inventory/check.py's rule (no host or reserved address in a /24 a pool
    touches: Kea writes every PTR there, Knot ACL kea-ddns-reverse), applied
    to what Kea is given: the served VLANs' pools (from NetBox), against
    guard_addresses ([{address, host}], kea_guard.addresses: core hosts, VIPs,
    routers, DNS servers), guard_networks ([{cidr, label}], kea_guard.networks:
    the infrastructure subnets and LoadBalancer pools, which may not even
    overlap such a /24) and inventory_addresses ([{address, host}], every
    inventory host's addresses, whatever its role or status). Addresses in
    `reserved` (the dhcp-reservation addresses, which may sit in the pool) are
    left out of the inventory's. Entries that aren't IPv4 addresses (an
    ansible_host can be a name) are skipped.

    Returns [{vlan, what, where}], never a MAC.
    """
    skip = set()
    for r in reserved or []:
        try:
            skip.add(str(_ip(r)))
        except ValueError:
            continue
    hits = []
    for vname in sorted(set(serve), key=lambda n: int(site_vlans[n]["id"])):
        v = site_vlans[vname]
        if not v.get("dhcp"):
            continue
        nets = _pool_slash24s(v)
        for kind, entries in (("core", guard_addresses), ("inventory", inventory_addresses)):
            for e in entries or []:
                try:
                    a = _ip(e["address"])
                except (KeyError, ValueError):
                    continue
                if kind == "inventory" and str(a) in skip:
                    continue
                for n in nets:
                    if a in n:
                        hits.append({"vlan": vname, "what": f"{a} ({e.get('host', '?')})",
                                     "where": f"{n}, a /24 the {vname} pool touches"})
                        break
        for g in guard_networks or []:
            try:
                gn = ipaddress.ip_network(g["cidr"], strict=False)
            except (KeyError, ValueError):
                continue
            for n in nets:
                if gn.overlaps(n):
                    hits.append({"vlan": vname, "what": f"{gn} ({g.get('label', '?')})",
                                 "where": f"{n}, a /24 the {vname} pool touches"})
                    break
    seen, out = set(), []
    for h in hits:
        k = (h["vlan"], h["what"])
        if k not in seen:
            seen.add(k)
            out.append(h)
    return out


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
    # The expressions test membership of RESERVED_CLASS, and Kea checks that a
    # class a template-test names is defined.
    return {"Dhcp4": {"client-classes": [{"name": RESERVED_CLASS}] + [
        {"name": f"ddns-expr-{i}", "template-test": e} for i, e in enumerate(exprs)
    ]}}


class FilterModule:
    def filters(self):
        return {
            "kea_subnets": kea_subnets,
            "kea_reservation_misplaced": kea_reservation_misplaced,
            "kea_reservation_hostname": kea_reservation_hostname,
            "kea_hostname_expr": kea_hostname_expr,
            "kea_generic_names_regex": kea_generic_names_regex,
            "kea_netbox_reservations": kea_netbox_reservations,
            "kea_core_conflicts": kea_core_conflicts,
            "kea_guard_sources": kea_guard_sources,
            "kea_pool_conflicts": kea_pool_conflicts,
            "kea_expr_check_config": kea_expr_check_config,
            "kea_reservation_path": kea_reservation_path,
            "kea_reservation_paths": kea_reservation_paths,
            "kea_reservation_lists": kea_reservation_lists,
            "kea_reservations_json": kea_reservations_json,
            "kea_subnets_with_includes": kea_subnets_with_includes,
            "kea_include_directives": kea_include_directives,
        }
