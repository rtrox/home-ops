# The apartment router's IPv6 firewall filter (RB5009, RouterOS 7), imported
# unchanged (#2555, step 3, layer 3). Mirrors the router as read on 2026-12-16;
# a plan must show only imports. prevent_destroy on every rule: deleting one
# would open the router or cut the apartment's IPv6 off. Static rules only.
# The IPv6 address lists, NAT and the mangle and raw tables are empty or not
# managed.
#
# Rule order is the router's, not enforced yet: each chain's rules below are in
# the order the router evaluates them, but nothing here places them (no
# routeros_move_items, since the plan user is read-only). Order gets enforced
# once a write credential exists. Until then a new rule would be appended at the
# end of its chain (after the final drop), so do not add rules here before that.
#
# Rules are imported by RouterOS `.id` (comments are missing or repeat). The id
# is only an import handle and matters only until the first apply; see
# apartment_firewall.tf.

locals {
  # Input chain, in router order.
  apartment_filter6_input = {
    input_accept_established   = { id = "*1", chain = "input", action = "accept", connection_state = "established,related,untracked" }
    input_drop_invalid         = { id = "*2", chain = "input", action = "drop", connection_state = "invalid" }
    input_accept_dhcpv6_client = { id = "*15", chain = "input", action = "accept", comment = "Allow DHCPv6 client", protocol = "udp", dst_port = "546", in_interface = "ether1-wan" }
    input_accept_icmpv6        = { id = "*3", chain = "input", action = "accept", protocol = "icmpv6" }
    input_accept_loopback      = { id = "*4", chain = "input", action = "accept", dst_address = "::1/128" }
    input_accept_dns_udp       = { id = "*5", chain = "input", action = "accept", protocol = "udp", dst_port = "53", in_interface_list = "!wan" }
    input_accept_dns_tcp       = { id = "*6", chain = "input", action = "accept", protocol = "tcp", dst_port = "53", in_interface_list = "!wan" }
    input_accept_mgmt          = { id = "*7", chain = "input", action = "accept", in_interface_list = "mgmt" }
    input_accept_trusted       = { id = "*8", chain = "input", action = "accept", in_interface = "vlan-100-trusted" }
    input_accept_mdns          = { id = "*9", chain = "input", action = "accept", comment = "allow-mDNS", protocol = "udp", dst_address = "ff02::fb/128", dst_port = "5353", in_interface_list = "mDNS" }
    input_drop_all             = { id = "*A", chain = "input", action = "drop" }
  }

  # Forward chain, in router order.
  apartment_filter6_forward = {
    forward_fasttrack              = { id = "*B", chain = "forward", action = "fasttrack-connection", comment = "Fast Track Established Connections", connection_state = "established,related" }
    forward_accept_established     = { id = "*D", chain = "forward", action = "accept", comment = "Accept Established Connections", connection_state = "established,related,untracked" }
    forward_drop_invalid           = { id = "*E", chain = "forward", action = "drop", comment = "Drop Invalid Connections", connection_state = "invalid" }
    forward_accept_icmpv6          = { id = "*F", chain = "forward", action = "accept", comment = "Allow ICMPv6 (PMTUD, NDP)", protocol = "icmpv6" }
    forward_accept_trusted_to_iot  = { id = "*10", chain = "forward", action = "accept", connection_state = "new", in_interface = "vlan-100-trusted", out_interface = "vlan-200-iot" }
    forward_accept_trusted_to_mgmt = { id = "*11", chain = "forward", action = "accept", connection_state = "new", in_interface = "vlan-100-trusted", out_interface = "vlan-10-mgmt" }
    forward_accept_mgmt_to_wan     = { id = "*12", chain = "forward", action = "accept", connection_state = "new", in_interface_list = "mgmt", out_interface_list = "wan" }
    forward_accept_vlans_to_wan    = { id = "*13", chain = "forward", action = "accept", connection_state = "new", in_interface_list = "vlan", out_interface_list = "wan" }
    forward_drop_all               = { id = "*14", chain = "forward", action = "drop", comment = "Drop all other forwarded traffic" }
  }

  # Router order of the filter rules, as data (#2555). The maps above are
  # keyed by name, and Terraform iterates a map in lexical key order, so
  # anything that must follow the router's order (routeros_move_items, once a
  # write credential exists) reads these lists, never keys() or a for over
  # the maps. The check below keeps each list and its map in step.
  apartment_filter6_input_order = [
    "input_accept_established",
    "input_drop_invalid",
    "input_accept_dhcpv6_client",
    "input_accept_icmpv6",
    "input_accept_loopback",
    "input_accept_dns_udp",
    "input_accept_dns_tcp",
    "input_accept_mgmt",
    "input_accept_trusted",
    "input_accept_mdns",
    "input_drop_all",
  ]
  apartment_filter6_forward_order = [
    "forward_fasttrack",
    "forward_accept_established",
    "forward_drop_invalid",
    "forward_accept_icmpv6",
    "forward_accept_trusted_to_iot",
    "forward_accept_trusted_to_mgmt",
    "forward_accept_mgmt_to_wan",
    "forward_accept_vlans_to_wan",
    "forward_drop_all",
  ]
}

import {
  for_each = merge(local.apartment_filter6_input, local.apartment_filter6_forward)
  to       = routeros_ipv6_firewall_filter.apartment[each.key]
  id       = each.value.id
}

resource "routeros_ipv6_firewall_filter" "apartment" {
  provider = routeros.apartment
  for_each = merge(local.apartment_filter6_input, local.apartment_filter6_forward)

  chain              = each.value.chain
  action             = each.value.action
  comment            = try(each.value.comment, null)
  disabled           = try(each.value.disabled, false)
  connection_state   = try(each.value.connection_state, null)
  protocol           = try(each.value.protocol, null)
  dst_address        = try(each.value.dst_address, null)
  dst_port           = try(each.value.dst_port, null)
  in_interface       = try(each.value.in_interface, null)
  in_interface_list  = try(each.value.in_interface_list, null)
  out_interface      = try(each.value.out_interface, null)
  out_interface_list = try(each.value.out_interface_list, null)

  lifecycle {
    prevent_destroy = true
  }
}

check "apartment_filter6_order_complete" {
  assert {
    condition = (
      length(local.apartment_filter6_input_order) == length(local.apartment_filter6_input) &&
      length(setsubtract(local.apartment_filter6_input_order, keys(local.apartment_filter6_input))) == 0 &&
      length(local.apartment_filter6_forward_order) == length(local.apartment_filter6_forward) &&
      length(setsubtract(local.apartment_filter6_forward_order, keys(local.apartment_filter6_forward))) == 0
    )
    error_message = "Every rule in apartment_filter6_input/_forward must appear exactly once in its _order list."
  }
}
