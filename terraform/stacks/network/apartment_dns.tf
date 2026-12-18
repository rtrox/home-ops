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
# `/ip/dns` (the router's own resolver) is below (#2555, batch 1): it forwards
# to Cloudflare's resolvers and answers the VLANs (`allow-remote-requests`; the
# input firewall accepts DNS from every interface except the WAN).
# `/ip/dns/static` is empty.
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

# Provider 1.99.1's `routeros_ip_dns` has no importer, so this is a create: a
# `set` of /ip/dns to exactly the values the router has (read 2026-12-17). The
# DoH settings are optional and not suppressed when unset, so they are pinned
# too. The other settings (cache size, timeouts, ...) are left to the router.
#
# Its Delete writes `allow-remote-requests=no` and clears the servers, which
# would take the apartment's router resolver down. So never remove it from
# code to stop managing it: use `removed { from = routeros_ip_dns.apartment
# lifecycle { destroy = false } }`.
resource "routeros_ip_dns" "apartment" {
  provider = routeros.apartment

  servers               = ["1.1.1.1", "1.0.0.1"]
  allow_remote_requests = true
  use_doh_server        = ""
  verify_doh_cert       = false

  lifecycle {
    prevent_destroy = true
  }
}
