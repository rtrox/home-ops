"""Filters for the knot role.

knot_static_ptr_names: the PTR owner names the `tf-apply` key may update in the
apartment's reverse zones (ACL tf-apply-reverse). They are the names the dns
Terraform stack writes (terraform/stacks/dns/internal_reverse.tf), derived from
the same file (inventory/hosts.yaml) by the same rule, so the two agree:

  - every inventory host with an `address` and a `dns_name` in the forward zone
    (`<label>.rtrox.io`, never the apex), plus the hosts named in `extra_hosts`
    by inventory name (knot-primary, which has no dns_name);
  - whose address lies in one of the reverse zones (one per apartment VLAN /16);
  - and not in a /24 a DHCP pool touches (Kea's names, ACL kea-ddns-reverse).

A static address in a pool's /24 is an error, not a skip: `task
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


def _all_hosts(hosts_doc: dict) -> dict:
    """Every host defined under any group of hosts.yaml, keyed by inventory name.

    Parent groups only list children, so each host is defined once (check.py
    enforces it); the dns stack flattens the file the same way.
    """
    hosts: dict = {}
    for group in ((hosts_doc or {}).get("all", {}).get("children") or {}).values():
        for name, h in ((group or {}).get("hosts") or {}).items():
            hosts[name] = h or {}
    return hosts


def knot_static_ptr_names(hosts_doc, reverse_zones, pool_reverse_names, extra_hosts=(), forward_zone="rtrox.io"):
    """Sorted FQDN PTR owner names (d.c.b.a.in-addr.arpa.) of the static hosts.

    hosts_doc: inventory/hosts.yaml, parsed. reverse_zones: the apartment's
    reverse zones (dns_apartment_reverse_zones, with or without the trailing
    dot). pool_reverse_names: the DHCP pools' /24 reverse names
    (knot_kea_ddns_reverse_names). extra_hosts: inventory names added without a
    dns_name (as the dns stack's internal_extra_hosts).
    """
    zones = {_fqdn(z).lower() for z in reverse_zones or []}
    pools = {_fqdn(p).lower() for p in pool_reverse_names or []}
    suffix = "." + forward_zone.rstrip(".")
    hosts = _all_hosts(hosts_doc)

    candidates: dict[str, str] = {}  # inventory name -> address
    for name, h in hosts.items():
        dns = h.get("dns_name")
        if isinstance(dns, str) and dns.endswith(suffix) and dns != forward_zone and h.get("address"):
            candidates[name] = h["address"]
    for name in extra_hosts or []:
        if name not in hosts or not hosts[name].get("address"):
            raise AnsibleFilterError(f"knot_static_ptr_names: extra host {name} is not in hosts.yaml with an address")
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
                f"knot_static_ptr_names: {host}: {a} is in a /24 a DHCP pool touches "
                "(Kea writes its PTR); task inventory:check refuses it too"
            )
        owner = f"{o[3]}.{slash24}"
        if owner in names:
            raise AnsibleFilterError(f"knot_static_ptr_names: {host} and {names[owner]} share the address {a}")
        names[owner] = host
    return sorted(names)


class FilterModule:
    def filters(self):
        return {"knot_static_ptr_names": knot_static_ptr_names}
