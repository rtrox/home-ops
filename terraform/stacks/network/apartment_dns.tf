# The apartment router's IPv6 router advertisements (RB5009), imported unchanged
# (#2555, step 3, layer 1).
#
# The default ND entry (`*1`, all interfaces) had `advertise-dns=no` set by hand
# on 2026-12-06 so clients don't take the router as their IPv6 resolver; having
# it here keeps it from drifting back. The router's own `dns` value is kept as
# it is (unused while advertise-dns is off): the router's address in trusted's
# ULA /64.
#
# The apartment's IPv6 ULA prefix lives only in NetBox (a /48 scoped to the
# Apartment site, description "Apartment IPv6 ULA", created by the owner), not
# in this public repo. Each VLAN's /64 is the VLAN id in hex as the fourth
# group (trusted, VLAN 100: :64::/64), and the router is ::1 in it.
#
# Not here: /ip/dns (the resolver settings). The provider's routeros_ip_dns has
# no import (its first apply overwrites the router's settings), so it can't be a
# zero-diff import; see the README. /ip/dns/static is empty.
data "netbox_prefix" "apartment_ula" {
  family      = 6
  description = "Apartment IPv6 ULA"
}

locals {
  apartment_ula_trusted_router = cidrhost(cidrsubnet(data.netbox_prefix.apartment_ula.prefix, 16, 100), 1)
}

import {
  to = routeros_ipv6_neighbor_discovery.apartment_default
  id = "*1"
}

resource "routeros_ipv6_neighbor_discovery" "apartment_default" {
  provider = routeros.apartment

  interface     = "all"
  disabled      = false
  advertise_dns = false
  dns           = local.apartment_ula_trusted_router

  lifecycle {
    prevent_destroy = true
  }
}
