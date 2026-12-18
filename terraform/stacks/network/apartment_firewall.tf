# The apartment router's IPv4 firewall (RB5009, RouterOS 7), imported unchanged
# (#2555, step 3, layer 3): the filter rules, the one source NAT rule, the two
# raw rules and the address lists they use. Mirrors the router as read on
# 2026-12-16; a plan must show only imports. prevent_destroy on every resource:
# deleting a rule would open the router or cut the apartment off.
#
# Only static entries are here. Dynamic ones (the "special dummy rule" rows that
# show the fasttrack counters, services the router adds itself) stay out.
#
# Rule order is enforced (batch 1 of the follow-ups, #2555): the
# `apartment_filter_input_order` and `_forward_order` lists below are the
# router's order, and a `routeros_move_items` per chain (at the end of this
# file) places the rules in it. A new rule is created at the end of the filter
# table (after the final drop), then moved: to add one, put its map entry in
# `apartment_filter_input` or `_forward` AND its key in the right place of the
# chain's `_order` list (a precondition on the move fails the plan if a rule
# is in only one), and the same apply creates it and moves it. (Remove the
# live-order precondition first; see the moves at the end of this file.) The
# NAT table has one rule and the raw table two (both disabled), so neither has
# an order list.
#
# Rules are imported by RouterOS `.id` (comments are missing or repeat, and no
# other field is unique). The id is only an import handle (the state keeps the
# provider's own id) and matters only until the first apply. A deleted id fails
# the import; an id that pointed at another rule would import it and plan an
# in-place update, which the read-only user and the gated apply can't carry out.
#
# `disabled` is always set (false unless a rule says otherwise): the provider
# doesn't diff an unset `disabled`, so without it a rule disabled on the router
# would never show as drift. `log` and `log-prefix` stay unset (all false or
# empty on the router; not diffed when unset), and `invalid`, `bytes` and
# `packets` are read-only. A key the resource blocks don't map is silently
# ignored, so add the attribute to the block when a rule needs a new matcher.
# Renaming a key later needs a `moved` block (prevent_destroy refuses the
# destroy otherwise).

locals {
  # Input chain (traffic to the router itself), in router order.
  apartment_filter_input = {
    input_accept_established = { id = "*1", chain = "input", action = "accept", connection_state = "established,related,untracked" }
    input_drop_invalid       = { id = "*2", chain = "input", action = "drop", connection_state = "invalid" }
    input_accept_icmp        = { id = "*3", chain = "input", action = "accept", protocol = "icmp" }
    input_accept_loopback    = { id = "*4", chain = "input", action = "accept", dst_address = "127.0.0.1" }
    input_accept_dns_udp     = { id = "*6", chain = "input", action = "accept", protocol = "udp", dst_port = "53", in_interface_list = "!wan" }
    input_accept_dns_tcp     = { id = "*7", chain = "input", action = "accept", protocol = "tcp", dst_port = "53", in_interface_list = "!wan" }
    input_accept_mgmt        = { id = "*A", chain = "input", action = "accept", in_interface_list = "mgmt" }
    input_accept_trusted     = { id = "*B", chain = "input", action = "accept", in_interface = "vlan-100-trusted" }
    input_accept_zerotier    = { id = "*1A", chain = "input", action = "accept", in_interface = "zerotier1" }
    input_accept_mdns        = { id = "*18", chain = "input", action = "accept", comment = "allow-mDNS", protocol = "udp", dst_address = "224.0.0.251", dst_port = "5353", in_interface_list = "mDNS" }
    input_drop_all           = { id = "*C", chain = "input", action = "drop" }
  }

  # Forward chain, in router order.
  apartment_filter_forward = {
    forward_fasttrack                 = { id = "*D", chain = "forward", action = "fasttrack-connection", comment = "Fast Track Established Connections", connection_state = "established,related" }
    forward_accept_established        = { id = "*F", chain = "forward", action = "accept", comment = "Accept Established Connections", connection_state = "established,related,untracked" }
    forward_accept_lb_dsr             = { id = "*22", chain = "forward", action = "accept", comment = "Allow DSR Traffic to Loadbalancer IPs", connection_state = "invalid", dst_address_list = "addr-list-mini-loadbalancers", in_interface_list = "vlan" }
    forward_drop_invalid              = { id = "*10", chain = "forward", action = "drop", comment = "Drop Invalid Connections", connection_state = "invalid" }
    forward_accept_mgmt_to_wan        = { id = "*13", chain = "forward", action = "accept", connection_state = "new", in_interface_list = "mgmt", out_interface_list = "wan" }
    forward_accept_vlans_to_wan       = { id = "*14", chain = "forward", action = "accept", connection_state = "new", in_interface_list = "vlan", out_interface_list = "wan" }
    forward_accept_trusted_to_mgmt    = { id = "*12", chain = "forward", action = "accept", connection_state = "new", in_interface = "vlan-100-trusted", out_interface = "vlan-10-mgmt" }
    forward_accept_trusted_to_iot     = { id = "*11", chain = "forward", action = "accept", connection_state = "new", in_interface = "vlan-100-trusted", out_interface = "vlan-200-iot" }
    forward_accept_to_zerotier        = { id = "*1E", chain = "forward", action = "accept", in_interface_list = "routable-to-zt", out_interface = "zerotier1" }
    forward_accept_from_zerotier      = { id = "*1B", chain = "forward", action = "accept", in_interface = "zerotier1", out_interface_list = "routable-from-zt" }
    forward_accept_to_lb              = { id = "*21", chain = "forward", action = "accept", dst_address_list = "addr-list-mini-loadbalancers", in_interface_list = "vlan" }
    forward_accept_port_forward       = { id = "*15", chain = "forward", action = "accept", comment = "Allow Port Forwarding", connection_nat_state = "dstnat" }
    forward_accept_dns_udp            = { id = "*24", chain = "forward", action = "accept", comment = "Allow DNS to the apartment resolvers", connection_state = "new", protocol = "udp", dst_address_list = "addr-list-apartment-dns", dst_port = "53", in_interface_list = "vlan" }
    forward_accept_dns_tcp            = { id = "*25", chain = "forward", action = "accept", comment = "Allow DNS to the apartment resolvers (TCP)", connection_state = "new", protocol = "tcp", dst_address_list = "addr-list-apartment-dns", dst_port = "53", in_interface_list = "vlan" }
    forward_accept_dhcp_renewals      = { id = "*26", chain = "forward", action = "accept", comment = "Allow DHCP renewals to the apartment Kea", connection_state = "new", protocol = "udp", dst_address_list = "addr-list-apartment-dns", dst_port = "67", in_interface_list = "vlan" }
    forward_accept_mgmt_dns_udp       = { id = "*27", chain = "forward", action = "accept", comment = "Allow DNS to the apartment resolvers (mgmt)", connection_state = "new", protocol = "udp", dst_address_list = "addr-list-apartment-dns", dst_port = "53", in_interface_list = "mgmt" }
    forward_accept_mgmt_dns_tcp       = { id = "*28", chain = "forward", action = "accept", comment = "Allow DNS to the apartment resolvers (mgmt, TCP)", connection_state = "new", protocol = "tcp", dst_address_list = "addr-list-apartment-dns", dst_port = "53", in_interface_list = "mgmt" }
    forward_accept_mgmt_dhcp_renewals = { id = "*29", chain = "forward", action = "accept", comment = "Allow DHCP renewals to the apartment Kea (mgmt)", connection_state = "new", protocol = "udp", dst_address_list = "addr-list-apartment-dns", dst_port = "67", in_interface_list = "mgmt" }
    forward_drop_all                  = { id = "*16", chain = "forward", action = "drop", comment = "Drop all other forwarded traffic" }
  }

  # Router order of the filter rules, as data (#2555). The maps above are
  # keyed by name, and Terraform iterates a map in lexical key order, so
  # anything that must follow the router's order (the routeros_move_items
  # below) reads these lists, never keys() or a for over
  # the maps. The preconditions on the moves keep each list and its map in step.
  apartment_filter_input_order = [
    "input_accept_established",
    "input_drop_invalid",
    "input_accept_icmp",
    "input_accept_loopback",
    "input_accept_dns_udp",
    "input_accept_dns_tcp",
    "input_accept_mgmt",
    "input_accept_trusted",
    "input_accept_zerotier",
    "input_accept_mdns",
    "input_drop_all",
  ]
  apartment_filter_forward_order = [
    "forward_fasttrack",
    "forward_accept_established",
    "forward_accept_lb_dsr",
    "forward_drop_invalid",
    "forward_accept_mgmt_to_wan",
    "forward_accept_vlans_to_wan",
    "forward_accept_trusted_to_mgmt",
    "forward_accept_trusted_to_iot",
    "forward_accept_to_zerotier",
    "forward_accept_from_zerotier",
    "forward_accept_to_lb",
    "forward_accept_port_forward",
    "forward_accept_dns_udp",
    "forward_accept_dns_tcp",
    "forward_accept_dhcp_renewals",
    "forward_accept_mgmt_dns_udp",
    "forward_accept_mgmt_dns_tcp",
    "forward_accept_mgmt_dhcp_renewals",
    "forward_drop_all",
  ]

  # Keyed by a stable name; `id` is the RouterOS `.id` for the import.
  apartment_address_lists = {
    mini_loadbalancers = { id = "*2", list = "addr-list-mini-loadbalancers", address = "172.19.32.0/24", comment = "Mini LoadBalancer IPs" }
    apartment_dns_vip  = { id = "*3", list = "addr-list-apartment-dns", address = "172.21.99.10", comment = "DNS VIP" }
    apartment_dns_ns3  = { id = "*4", list = "addr-list-apartment-dns", address = "172.21.99.3", comment = "ns3" }
    apartment_dns_ns4  = { id = "*5", list = "addr-list-apartment-dns", address = "172.21.99.4", comment = "ns4" }
  }

  apartment_nat = {
    srcnat_masquerade_wan = { id = "*1", chain = "srcnat", action = "masquerade", comment = "NAT for Internet Access", out_interface = "ether1-wan" }
  }

  # Both rules are disabled on the router.
  apartment_raw = {
    prerouting_accept_lb_dsr         = { id = "*2", chain = "prerouting", action = "accept", comment = "Loadbalancer DSR Traffic", dst_address = "172.19.32.0/24", in_interface_list = "vlan", disabled = true }
    prerouting_notrack_lb_dsr_return = { id = "*3", chain = "prerouting", action = "notrack", comment = "Loadbalancer DSR return traffic", src_address = "172.19.32.0/24", disabled = true }
  }
}

import {
  for_each = local.apartment_address_lists
  to       = routeros_ip_firewall_addr_list.apartment[each.key]
  id       = each.value.id
}

resource "routeros_ip_firewall_addr_list" "apartment" {
  provider = routeros.apartment
  for_each = local.apartment_address_lists

  list     = each.value.list
  address  = each.value.address
  comment  = try(each.value.comment, null)
  disabled = try(each.value.disabled, false)

  lifecycle {
    prevent_destroy = true
  }
}

import {
  for_each = merge(local.apartment_filter_input, local.apartment_filter_forward)
  to       = routeros_ip_firewall_filter.apartment[each.key]
  id       = each.value.id
}

resource "routeros_ip_firewall_filter" "apartment" {
  provider = routeros.apartment
  for_each = merge(local.apartment_filter_input, local.apartment_filter_forward)

  chain                = each.value.chain
  action               = each.value.action
  comment              = try(each.value.comment, null)
  disabled             = try(each.value.disabled, false)
  connection_state     = try(each.value.connection_state, null)
  connection_nat_state = try(each.value.connection_nat_state, null)
  protocol             = try(each.value.protocol, null)
  dst_address          = try(each.value.dst_address, null)
  dst_address_list     = try(each.value.dst_address_list, null)
  dst_port             = try(each.value.dst_port, null)
  in_interface         = try(each.value.in_interface, null)
  in_interface_list    = try(each.value.in_interface_list, null)
  out_interface        = try(each.value.out_interface, null)
  out_interface_list   = try(each.value.out_interface_list, null)

  lifecycle {
    prevent_destroy = true
  }
}

import {
  for_each = local.apartment_nat
  to       = routeros_ip_firewall_nat.apartment[each.key]
  id       = each.value.id
}

resource "routeros_ip_firewall_nat" "apartment" {
  provider = routeros.apartment
  for_each = local.apartment_nat

  chain         = each.value.chain
  action        = each.value.action
  comment       = try(each.value.comment, null)
  disabled      = try(each.value.disabled, false)
  out_interface = try(each.value.out_interface, null)

  lifecycle {
    prevent_destroy = true
  }
}

import {
  for_each = local.apartment_raw
  to       = routeros_ip_firewall_raw.apartment[each.key]
  id       = each.value.id
}

resource "routeros_ip_firewall_raw" "apartment" {
  provider = routeros.apartment
  for_each = local.apartment_raw

  chain             = each.value.chain
  action            = each.value.action
  comment           = try(each.value.comment, null)
  disabled          = try(each.value.disabled, false)
  src_address       = try(each.value.src_address, null)
  dst_address       = try(each.value.dst_address, null)
  in_interface_list = try(each.value.in_interface_list, null)

  lifecycle {
    prevent_destroy = true
  }
}

data "routeros_ip_firewall" "apartment_input" {
  provider = routeros.apartment

  rules {
    filter = { chain = "input", dynamic = "false" }
  }
}

resource "routeros_move_items" "apartment_filter_input" {
  provider = routeros.apartment

  resource_path = "/ip/firewall/filter"
  sequence      = [for k in local.apartment_filter_input_order : routeros_ip_firewall_filter.apartment[k].id]

  lifecycle {
    # Every rule is in its chain's order list exactly once, and the list names
    # no rule that is not in the map.
    precondition {
      condition = (
        length(local.apartment_filter_input_order) == length(local.apartment_filter_input) &&
        length(distinct(local.apartment_filter_input_order)) == length(local.apartment_filter_input_order) &&
        length(setsubtract(local.apartment_filter_input_order, keys(local.apartment_filter_input))) == 0
      )
      error_message = "Every rule in apartment_filter_input must appear exactly once in apartment_filter_input_order, and vice versa."
    }

    # For the first apply (move_items has no read, so a plan can't show the
    # order unchanged): the live rules of this chain, in the router's order,
    # must be the recorded order. A mismatch fails the plan instead of
    # reordering the firewall. Remove it, with the data source above, right
    # after the first apply and before the next rule add or reorder: a new
    # rule's id is unknown at plan, so with this in place the apply would fail
    # after creating the rule (#2555).
    precondition {
      condition     = [for r in data.routeros_ip_firewall.apartment_input.rules : r.id if !r.dynamic] == [for k in local.apartment_filter_input_order : routeros_ip_firewall_filter.apartment[k].id]
      error_message = "The IPv4 filter input chain on the router is not in the recorded order (apartment_filter_input_order). Compare them before applying."
    }
  }
}

data "routeros_ip_firewall" "apartment_forward" {
  provider = routeros.apartment

  rules {
    filter = { chain = "forward", dynamic = "false" }
  }
}

resource "routeros_move_items" "apartment_filter_forward" {
  provider = routeros.apartment

  resource_path = "/ip/firewall/filter"
  sequence      = [for k in local.apartment_filter_forward_order : routeros_ip_firewall_filter.apartment[k].id]

  lifecycle {
    # Every rule is in its chain's order list exactly once, and the list names
    # no rule that is not in the map.
    precondition {
      condition = (
        length(local.apartment_filter_forward_order) == length(local.apartment_filter_forward) &&
        length(distinct(local.apartment_filter_forward_order)) == length(local.apartment_filter_forward_order) &&
        length(setsubtract(local.apartment_filter_forward_order, keys(local.apartment_filter_forward))) == 0
      )
      error_message = "Every rule in apartment_filter_forward must appear exactly once in apartment_filter_forward_order, and vice versa."
    }

    # For the first apply (move_items has no read, so a plan can't show the
    # order unchanged): the live rules of this chain, in the router's order,
    # must be the recorded order. A mismatch fails the plan instead of
    # reordering the firewall. Remove it, with the data source above, right
    # after the first apply and before the next rule add or reorder: a new
    # rule's id is unknown at plan, so with this in place the apply would fail
    # after creating the rule (#2555).
    precondition {
      condition     = [for r in data.routeros_ip_firewall.apartment_forward.rules : r.id if !r.dynamic] == [for k in local.apartment_filter_forward_order : routeros_ip_firewall_filter.apartment[k].id]
      error_message = "The IPv4 filter forward chain on the router is not in the recorded order (apartment_filter_forward_order). Compare them before applying."
    }
  }
}
