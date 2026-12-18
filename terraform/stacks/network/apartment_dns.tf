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
# `/ip/dns` (the router's own resolver) is below, imported by the singleton
# placeholder id (#2555, batch 1): it forwards to Cloudflare's resolvers and
# answers the VLANs (`allow-remote-requests`; the input firewall accepts DNS
# from every interface except the WAN). Only the two settings that matter are
# written; the provider doesn't diff the rest when unset. `/ip/dns/static` is
# empty.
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

# The first plan must show an import and no change. If it plans an update, stop:
# the provider's `routeros_ip_dns` had no importer before (the README's layer 1
# note), so the import is checked by that plan, never by an apply.
import {
  to = routeros_ip_dns.apartment
  id = "."
}

resource "routeros_ip_dns" "apartment" {
  provider = routeros.apartment

  servers               = ["1.1.1.1", "1.0.0.1"]
  allow_remote_requests = true

  lifecycle {
    prevent_destroy = true
  }
}
