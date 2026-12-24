"""Filters for the knot role.

knot_static_ptr_names: the PTR owner names the `tf-apply` key may update in the
apartment's reverse zones (ACL tf-apply-reverse). They are the names the dns
and proxmox Terraform stacks write between them (terraform/stacks/dns/
internal_reverse.tf for the hosts, terraform/stacks/proxmox/dns.tf for the
VMs, #2919), derived from the same hosts (the NetBox inventory since #2920
C3; the dns stack's frozen inventory/hosts.yaml matches it, by parity, until
it reads NetBox in C4) by the same rule, so they agree:

  - every inventory host with an `address` and a `dns_name` in the forward zone
    (`<label>.rtrox.io`, never the apex), plus the hosts named in `extra_hosts`
    by inventory name (knot-primary, which has no dns_name);
  - whose address lies in one of the reverse zones (one per apartment VLAN /16);
  - and not in a /24 a DHCP pool touches or a `kea_reservations` subnet covers
    (Kea's names, ACL kea-ddns-reverse).

A static address in such a /24 is an error, not a skip: `task
inventory:check` already refuses it, and the role must never hand tf-apply a
name Kea may write. Errors name addresses and hosts only.
"""

from __future__ import annotations

import ipaddress

try:
    from ansible.errors import AnsibleFilterError
except ImportError:  # the unit tests run without Ansible
    class AnsibleFilterError(Exception):
        pass


def _fqdn(name: str) -> str:
    name = str(name)
    return name if name.endswith(".") else name + "."


def knot_static_ptr_names(hosts, reverse_zones, pool_reverse_names, extra_hosts=(), forward_zone="rtrox.io"):
    """Sorted FQDN PTR owner names (d.c.b.a.in-addr.arpa.) of the static hosts.

    hosts: {inventory name: {address, dns_name}}, one entry per host (the
    role's knot_static_ptr_hosts builds it from the NetBox inventory; empty
    strings for a missing address or dns_name). reverse_zones: the apartment's
    reverse zones (dns_apartment_reverse_zones, with or without the trailing
    dot). pool_reverse_names: the DHCP pools' /24 reverse names
    (knot_kea_ddns_reverse_names). extra_hosts: inventory names added without a
    dns_name (knot-primary, a VM: the proxmox stack writes its PTR).
    """
    zones = {_fqdn(z).lower() for z in reverse_zones or []}
    pools = {_fqdn(p).lower() for p in pool_reverse_names or []}
    suffix = "." + forward_zone.rstrip(".")
    if not isinstance(hosts, dict):
        raise AnsibleFilterError(f"knot_static_ptr_names: hosts must be a mapping, not {type(hosts).__name__}")
    hosts = {str(n): (h or {}) for n, h in hosts.items()}

    candidates: dict[str, str] = {}  # inventory name -> address
    for name, h in hosts.items():
        dns = h.get("dns_name")
        if isinstance(dns, str) and dns.endswith(suffix) and dns != forward_zone and h.get("address"):
            candidates[name] = h["address"]
    for name in extra_hosts or []:
        if name not in hosts or not hosts[name].get("address"):
            raise AnsibleFilterError(f"knot_static_ptr_names: extra host {name} is not in the inventory with an address")
        candidates[name] = hosts[name]["address"]

    names: dict[str, str] = {}  # PTR owner -> inventory name
    for host, address in sorted(candidates.items()):
        try:
            a = ipaddress.IPv4Address(str(address))
        except ValueError as e:
            raise AnsibleFilterError(f"knot_static_ptr_names: {host}: {address} is not an IPv4 address") from e
        o = str(a).split(".")
        if f"{o[1]}.{o[0]}.in-addr.arpa." not in zones:
            continue  # not an apartment address: no reverse zone for it yet
        slash24 = f"{o[2]}.{o[1]}.{o[0]}.in-addr.arpa."
        if slash24 in pools:
            raise AnsibleFilterError(
                f"knot_static_ptr_names: {host}: {a} is in a /24 a DHCP pool touches or a kea_reservations subnet covers "
                "(Kea writes its PTR); task inventory:check refuses it too"
            )
        owner = f"{o[3]}.{slash24}"
        if owner in names:
            raise AnsibleFilterError(f"knot_static_ptr_names: {host} and {names[owner]} share the address {a}")
        names[owner] = host
    return sorted(names)


def knot_reservation_reverse_names(vlans):
    """The /24 reverse names of the subnets that may hold Kea reservations.

    vlans: a site's VLANs in sites.yaml's shape (the netbox_ipam lookup's
    `site_vlans`). A subnet with `kea_reservations: true` is covered /24 by
    /24 (a /23 is two, a /25 is its whole /24), sorted by address,
    e.g. 172.22.10.0/23 gives 10.22.172.in-addr.arpa. and
    11.22.172.in-addr.arpa. Kea publishes the reserved devices' PTRs there
    (ACL kea-ddns-reverse), so they join the DHCP pools' /24s and are never
    static-PTR names.

    A flagged subnet must be in a VLAN that declares DHCP (Kea serves it), no
    larger than a /16 (one reverse zone per VLAN /16), and share no /24 with
    that VLAN's pool (the pool's names are already covered; a shared /24 is a
    NetBox data mistake).
    """
    out: list[str] = []
    for vname, v in (vlans or {}).items():
        flagged = {n: s for n, s in (v.get("subnets") or {}).items() if s.get("kea_reservations")}
        if not flagged:
            continue
        if not v.get("dhcp"):
            raise AnsibleFilterError(f"knot_reservation_reverse_names: VLAN {vname} has kea_reservations subnets but no dhcp")
        pool_prefix = ".".join(v["dhcp"]["start"].split(".")[:2])
        pool = set(range(int(v["dhcp"]["start"].split(".")[2]), int(v["dhcp"]["end"].split(".")[2]) + 1))
        for sname, s in flagged.items():
            try:
                net = ipaddress.IPv4Network(s["cidr"])
            except (KeyError, ValueError) as e:
                raise AnsibleFilterError(f"knot_reservation_reverse_names: {vname}/{sname}: bad cidr") from e
            if net.prefixlen < 16:
                raise AnsibleFilterError(f"knot_reservation_reverse_names: {vname}/{sname}: {net} is larger than a /16")
            parent = net if net.prefixlen <= 24 else net.supernet(new_prefix=24)
            for n24 in parent.subnets(new_prefix=24):
                o = str(n24.network_address).split(".")
                if ".".join(o[:2]) == pool_prefix and int(o[2]) in pool:
                    raise AnsibleFilterError(
                        f"knot_reservation_reverse_names: {vname}/{sname}: {n24} is in the DHCP pool's /24s"
                    )
                name = f"{o[2]}.{o[1]}.{o[0]}.in-addr.arpa."
                if name not in out:
                    out.append(name)
    # By address, whatever order NetBox lists the VLANs' subnets in, so a
    # recreated prefix can't reorder the ACL (and restart Knot).
    return sorted(out, key=lambda n: tuple(int(x) for x in reversed(n.split(".")[:3])))


class FilterModule:
    def filters(self):
        return {
            "knot_static_ptr_names": knot_static_ptr_names,
            "knot_reservation_reverse_names": knot_reservation_reverse_names,
        }
