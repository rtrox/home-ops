# The apartment's IPv6 ULA prefix, read from NetBox (#2555, step 3).
#
# The prefix lives only in NetBox (a /48 scoped to the Apartment site,
# description "Apartment IPv6 ULA", created by the owner), not in this public
# repo. Each VLAN's /64 is the VLAN id in hex as the fourth group (trusted,
# VLAN 100: :64::/64), and the router is ::1 in it. Shared by the IPv6 ND entry
# (apartment_dns.tf) and the router's ULA address (apartment_network.tf).
data "netbox_prefix" "apartment_ula" {
  family      = 6
  description = "Apartment IPv6 ULA"

  # The /64 math below assumes a /48. A re-scoped prefix would plan wrong
  # in-place address changes, so stop the plan instead.
  lifecycle {
    postcondition {
      condition     = endswith(self.prefix, "/48")
      error_message = "The NetBox prefix \"Apartment IPv6 ULA\" must be a /48."
    }
  }
}

locals {
  apartment_ula_trusted_router = cidrhost(cidrsubnet(data.netbox_prefix.apartment_ula.prefix, 16, 100), 1)
}
