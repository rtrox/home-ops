# The apartment router's WAN DHCP clients (RB5009, RouterOS 7), imported
# unchanged (#2555, step 3, layer 2). Mirrors the router as read on 2026-12-16;
# a plan must show only imports. prevent_destroy on both: a destroy would cut
# the apartment off the internet.
#
# Both hold only settings (no static address, no prefix hint with a real
# prefix); the lease, the gateway, the DNS and NTP servers and the delegated
# prefix are read-only values the router fills in, and stay out of the code.
# The IPv4 side is CGNAT.
#
# Import IDs are `field=value` (the provider looks up a non-`*` id by one
# filter): the interface for the IPv4 client, the pool name for the DHCPv6-PD
# client.

import {
  to = routeros_ip_dhcp_client.apartment_wan
  id = "interface=ether1-wan"
}

resource "routeros_ip_dhcp_client" "apartment_wan" {
  provider = routeros.apartment

  interface         = "ether1-wan"
  comment           = "Ether1 WAN - CGNAT"
  disabled          = false
  add_default_route = "yes"
  dhcp_options      = "hostname,clientid"
  use_peer_dns      = false
  use_peer_ntp      = false
  use_broadcast     = "both"
  check_gateway     = "none"

  lifecycle {
    prevent_destroy = true
  }
}

# The prefix delegation that fills `whitesky-pool`, which trusted's global
# address is cut from (apartment_network.tf). `prefix_hint` stays unset: the
# provider treats it as always present, so the router's `::/64` is not diffed.
import {
  to = routeros_ipv6_dhcp_client.apartment_wan
  id = "pool-name=whitesky-pool"
}

resource "routeros_ipv6_dhcp_client" "apartment_wan" {
  provider = routeros.apartment

  interface                     = "ether1-wan"
  request                       = ["prefix"]
  pool_name                     = "whitesky-pool"
  pool_prefix_length            = 64
  disabled                      = false
  add_default_route             = true
  use_peer_dns                  = false
  accept_prefix_without_address = true
  validate_server_duid          = true
  check_gateway                 = "none"

  lifecycle {
    prevent_destroy = true
  }
}
