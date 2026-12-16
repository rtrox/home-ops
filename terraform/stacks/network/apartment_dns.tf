# The apartment router's IPv6 router advertisements (RB5009), imported unchanged
# (#2555, step 3, layer 1).
#
# The default ND entry (`*1`, all interfaces) had `advertise-dns=no` set by hand
# on 2026-12-06 so clients don't take the router as their IPv6 resolver; having
# it here keeps it from drifting back. The router's own `dns` value is kept as
# it is (unused while advertise-dns is off): the router's address in trusted's
# ULA /64.
#
# The apartment's IPv6 ULA prefix comes from NetBox (apartment_ula.tf), not
# this public repo.
#
# Not here: /ip/dns (the resolver settings). The provider's routeros_ip_dns has
# no import (its first apply overwrites the router's settings), so it can't be a
# zero-diff import; see the README. /ip/dns/static is empty.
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
