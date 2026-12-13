# PTR records of the static hosts in the apartment's reverse zones (issue
# #2615), written into the hidden Knot primary over RFC 2136 like the forward
# records (internal_zone.tf).
#
# Which addresses: those of the inventory hosts with an rtrox.io dns_name and
# an address, plus knot-primary (internal_zone.tf's hosts from inventory/
# hosts.yaml), that lie in a reverse zone the primary serves (one per apartment
# VLAN /16, as dns_apartment_reverse_zones in inventory/group_vars/all.yaml
# derives them) and not in a /24 a DHCP pool touches: Kea DHCP-DDNS writes
# those PTRs (Knot ACL kea-ddns-reverse), and `task inventory:check` fails on a
# static address there anyway. House addresses (ns1, ns2, avahi, backup,
# unifi) have no reverse zone yet, so no PTR. ztnet is left out: its address
# is public, and it comes from a resource, which would make the for_each keys
# unknown until an apply.
#
# Knot lets the tf-apply key update PTRs at exactly these names and no others
# (ACL tf-apply-reverse in ansible/roles/knot). The role derives that list from
# inventory/hosts.yaml by the same rule (filter_plugins/knot.py); a name here
# that the ACL lacks gets NOTAUTH on apply, so a drift fails loudly and writes
# nothing. Apply the Knot role before this stack writes a new name.
#
# One PTR per address: two hosts on one address would give two resources the
# same key, and the plan fails (check.py refuses duplicate addresses too). The
# provider's create only adds a record, so a PTR already at the name (none
# today) would leave two and the read after the create would fail.
locals {
  apartment_vlans = values(local.inventory_sites.sites.apartment.vlans)

  # "21.172.in-addr.arpa." for 172.21.0.0/16.
  internal_reverse_zones = toset([
    for v in local.apartment_vlans :
    format("%s.%s.in-addr.arpa.", split(".", v.cidr)[1], split(".", v.cidr)[0])
  ])

  # Every /24 a DHCP pool touches, as its first three octets ("172.21.250").
  # The Knot role checks each pool stays inside one /16.
  internal_pool_slash24s = toset(flatten([
    for v in local.apartment_vlans : [
      for c in range(tonumber(split(".", v.dhcp.start)[2]), tonumber(split(".", v.dhcp.end)[2]) + 1) :
      format("%s.%s.%d", split(".", v.dhcp.start)[0], split(".", v.dhcp.start)[1], c)
    ] if try(v.dhcp, null) != null
  ]))

  # Keyed by address. zone: the reverse zone; name: the owner relative to it
  # ("21.1" for 172.21.1.21); ptr: the host's name, fully qualified.
  internal_ptrs = {
    for host, address in merge(local.internal_inventory_hosts, local.internal_inventory_extra_hosts) : address => {
      zone = format("%s.%s.in-addr.arpa.", split(".", address)[1], split(".", address)[0])
      name = format("%s.%s", split(".", address)[3], split(".", address)[2])
      ptr  = "${host}."
    }
    if contains(local.internal_reverse_zones, format("%s.%s.in-addr.arpa.", split(".", address)[1], split(".", address)[0]))
    && !contains(local.internal_pool_slash24s, join(".", slice(split(".", address), 0, 3)))
  }
}

resource "dns_ptr_record" "internal" {
  for_each = local.internal_ptrs

  zone = each.value.zone
  name = each.value.name
  ptr  = each.value.ptr
  ttl  = local.internal_ttl
}
