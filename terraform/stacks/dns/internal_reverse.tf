# PTR records of the static hosts in the apartment's reverse zones (issue
# #2615), written into the hidden Knot primary over RFC 2136 like the forward
# records (internal_zone.tf).
#
# Which addresses: those of the inventory hosts with an rtrox.io dns_name and
# an address, except the Proxmox VMs (internal_zone.tf's hosts from inventory/
# hosts.yaml; the proxmox stack writes the VMs' PTRs, proxmox/dns.tf), that lie in a reverse zone the primary serves (one per apartment
# VLAN /16, as dns_apartment_reverse_zones in inventory/group_vars/all.yaml
# derives them) and not in a /24 a DHCP pool touches or a Kea reservation
# subnet covers (`kea_reservations` in sites.yaml): Kea DHCP-DDNS writes those
# PTRs (Knot ACL kea-ddns-reverse), and `task inventory:check` fails on a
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
  internal_pool_only_slash24s = flatten([
    for v in local.apartment_vlans : [
      for c in range(tonumber(split(".", v.dhcp.start)[2]), tonumber(split(".", v.dhcp.end)[2]) + 1) :
      format("%s.%s.%d", split(".", v.dhcp.start)[0], split(".", v.dhcp.start)[1], c)
    ] if try(v.dhcp, null) != null
  ])

  # Every /24 of a subnet flagged `kea_reservations: true` in sites.yaml (the
  # iot device-class subnets): Kea holds named reservations there and writes
  # their PTRs. A /23 is two /24s; a subnet smaller than a /24 is its whole /24.
  internal_reservation_slash24s = flatten([
    for v in local.apartment_vlans : [
      for s in values(try(v.subnets, {})) : [
        for i in range(pow(2, max(0, 24 - tonumber(split("/", s.cidr)[1])))) :
        join(".", slice(split(".", cidrsubnet(
          format("%s/%d", cidrhost(s.cidr, 0), min(24, tonumber(split("/", s.cidr)[1]))),
          max(0, 24 - tonumber(split("/", s.cidr)[1])),
          i,
        )), 0, 3))
      ] if try(s.kea_reservations, false)
    ]
  ])

  # Kea's /24s: the pools' and the reservation subnets'. No static PTR here.
  internal_pool_slash24s = toset(concat(local.internal_pool_only_slash24s, local.internal_reservation_slash24s))

  # Keyed by address. zone: the reverse zone; name: the owner relative to it
  # ("21.1" for 172.21.1.21); ptr: the host's name, fully qualified.
  internal_ptrs = {
    for host, address in local.internal_inventory_hosts : address => {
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
