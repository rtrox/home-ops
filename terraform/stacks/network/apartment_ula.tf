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
}

locals {
  apartment_ula_trusted_router = cidrhost(cidrsubnet(data.netbox_prefix.apartment_ula.prefix, 16, 100), 1)
}
