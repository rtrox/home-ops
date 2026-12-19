# The apartment router's VLANs, bridge, addresses and static routes (RB5009,
# RouterOS 7), imported unchanged (#2555, step 3, layer 2). Everything below
# mirrors the router as read on 2026-12-16; a plan must show only imports. The
# provider logs in as the read-only `tf-plan` user, so an apply could not change
# the router anyway (README, "The guard requirement").
#
# prevent_destroy on every resource: a destroy would delete live router config.
# Same guard as layer 1.
#
# Import IDs are the objects' names or one `field=value` (the provider looks up
# a non-`*` id by that single filter) where possible: ports by interface, bridge
# VLANs by VLAN id, IPv4 addresses by interface, routes by comment. The
# exception is trusted's ULA address, imported by RouterOS `.id`: its comment
# has a comma, which the importer splits, and the address itself would put the
# ULA in this repo. Ids only matter until the first apply.
#
# Renaming the bridge, a VLAN or a list: rename it on the router first, then in
# code (no diff). The other way round plans a replace (name is ForceNew),
# which prevent_destroy blocks.
#
# Not here:
# - Dynamic entries: the WAN and ZeroTier addresses, the link-local and `lo`
#   IPv6 addresses, the bridge VLAN entry "added by pvid" (VLAN 1), the
#   connected and DHCP/ZeroTier routes.
# - /interface/ethernet (it carries MACs). Bridge ports name ethernet interfaces
#   as plain strings.
# - /interface/bridge/settings and /ipv6/settings: singletons, the provider
#   imports them by passthrough, but they stay out of this layer.
#
# To stop managing one of these, use a `removed` block with
# `lifecycle { destroy = false }`; deleting its key would plan a destroy of
# live router config (blocked by prevent_destroy, but don't rely on that).

locals {
  # Keyed by interface name.
  apartment_vlans = {
    vlan-10-mgmt = {
      vlan_id = 10
      comment = "Management Network"
      address = "172.20.254.1/16"
      addr_cm = "Management Address"
    }
    vlan-100-trusted = {
      vlan_id = 100
      comment = "Trusted Devices"
      address = "172.21.254.1/16"
      addr_cm = "Trusted Address"
    }
    vlan-200-iot = {
      vlan_id = 200
      comment = "IOT Devices"
      address = "172.22.254.1/16"
      addr_cm = "IoT Address"
    }
    vlan-300-guest = {
      vlan_id = 300
      comment = "Guest Devices"
      address = "172.23.254.1/16"
      addr_cm = "Guest Address"
    }
  }

  # Keyed by VLAN id. The tagged and untagged lists are the configured ones
  # (the router also reports current-* values, which the provider ignores).
  apartment_bridge_vlans = {
    "10" = {
      comment  = "Management Network"
      tagged   = ["bridge-lan", "sfp-sfpplus1", "ether5-wifi-trunk", "ether3"]
      untagged = []
    }
    "100" = {
      comment  = "Trusted Devices with Physical Ports"
      tagged   = ["bridge-lan", "ether5-wifi-trunk", "sfp-sfpplus1"]
      untagged = ["ether2", "ether3", "ether4"]
    }
    "200" = {
      comment = "IoT Devices"
      # ether3 is the trunk to the living-room CRS304, which puts its ether2
      # (the basement Apple TV) on IoT (owner, 2026-12-17).
      tagged   = ["bridge-lan", "ether5-wifi-trunk", "sfp-sfpplus1", "ether3"]
      untagged = []
    }
    "300" = {
      comment  = "Guest Devices"
      tagged   = ["bridge-lan", "ether5-wifi-trunk", "sfp-sfpplus1"]
      untagged = []
    }
  }

  # Keyed by interface. Every port is enabled; ether4, ether6 and ether7 are
  # unplugged (RouterOS reports them inactive).
  apartment_bridge_ports = {
    ether5-wifi-trunk = {
      comment           = "Wifi Trunk Port"
      pvid              = 1
      frame_types       = "admit-only-vlan-tagged"
      ingress_filtering = true
    }
    ether2 = {
      comment           = "Ether2 - Trusted"
      pvid              = 100
      frame_types       = "admit-only-untagged-and-priority-tagged"
      ingress_filtering = true
    }
    ether3 = {
      comment           = "Ether3 - Trusted"
      pvid              = 100
      frame_types       = "admit-all"
      ingress_filtering = true
    }
    ether4 = {
      comment           = "Ether4 - Trusted"
      pvid              = 100
      frame_types       = "admit-only-untagged-and-priority-tagged"
      ingress_filtering = true
    }
    sfp-sfpplus1 = {
      comment           = "SFP Trunk to Rack"
      pvid              = 10
      frame_types       = "admit-all"
      ingress_filtering = false
    }
    ether6 = {
      comment           = "Ether6 - Trusted"
      pvid              = 100
      frame_types       = "admit-only-untagged-and-priority-tagged"
      ingress_filtering = true
    }
    ether7 = {
      comment           = "Ether7 - Trusted"
      pvid              = 100
      frame_types       = "admit-only-untagged-and-priority-tagged"
      ingress_filtering = true
    }
  }

  # The three routes to mini's LoadBalancer pool (172.19.32.0/24) via its nodes,
  # an ECMP set (ping-checked). Keyed by comment.
  apartment_routes = {
    "Mini LoadBalancers 1" = { gateway = "172.21.31.1" }
    "Mini LoadBalancers 2" = { gateway = "172.21.31.2" }
    "Mini LoadBalancers 3" = { gateway = "172.21.31.3" }
  }
}

import {
  to = routeros_interface_bridge.apartment_lan
  id = "bridge-lan"
}

resource "routeros_interface_bridge" "apartment_lan" {
  provider = routeros.apartment

  name           = "bridge-lan"
  comment        = "LAN Bridge"
  disabled       = false
  vlan_filtering = true
  protocol_mode  = "rstp"
  igmp_snooping  = false
  dhcp_snooping  = false
  ageing_time    = "5m"
  forward_delay  = "15s"

  lifecycle {
    prevent_destroy = true
  }
}

import {
  for_each = local.apartment_vlans
  to       = routeros_interface_vlan.apartment[each.key]
  id       = each.key
}

resource "routeros_interface_vlan" "apartment" {
  provider = routeros.apartment
  for_each = local.apartment_vlans

  name      = each.key
  interface = routeros_interface_bridge.apartment_lan.name
  vlan_id   = each.value.vlan_id
  comment   = each.value.comment
  disabled  = false

  lifecycle {
    prevent_destroy = true
  }
}

import {
  for_each = local.apartment_bridge_vlans
  to       = routeros_interface_bridge_vlan.apartment[each.key]
  id       = "vlan-ids=${each.key}"
}

resource "routeros_interface_bridge_vlan" "apartment" {
  provider = routeros.apartment
  for_each = local.apartment_bridge_vlans

  bridge   = routeros_interface_bridge.apartment_lan.name
  vlan_ids = [each.key]
  tagged   = each.value.tagged
  untagged = length(each.value.untagged) > 0 ? each.value.untagged : null
  comment  = each.value.comment
  disabled = false

  lifecycle {
    prevent_destroy = true
  }
}

import {
  for_each = local.apartment_bridge_ports
  to       = routeros_interface_bridge_port.apartment[each.key]
  id       = "interface=${each.key}"
}

resource "routeros_interface_bridge_port" "apartment" {
  provider = routeros.apartment
  for_each = local.apartment_bridge_ports

  bridge            = routeros_interface_bridge.apartment_lan.name
  interface         = each.key
  comment           = each.value.comment
  pvid              = each.value.pvid
  frame_types       = each.value.frame_types
  ingress_filtering = each.value.ingress_filtering
  priority          = "0x80"
  disabled          = false

  lifecycle {
    prevent_destroy = true
  }
}

import {
  for_each = local.apartment_vlans
  to       = routeros_ip_address.apartment[each.key]
  id       = "interface=${each.key}"
}

resource "routeros_ip_address" "apartment" {
  provider = routeros.apartment
  for_each = local.apartment_vlans

  address   = each.value.address
  interface = routeros_interface_vlan.apartment[each.key].name
  comment   = each.value.addr_cm
  disabled  = false

  lifecycle {
    prevent_destroy = true
  }
}

# Trusted's ULA: the router is ::1 in the VLAN's /64 (apartment_ula.tf).
# Imported by RouterOS `.id`: the importer splits a `field=value` id at the
# comma in the comment, and the address itself would put the ULA in the repo.
import {
  to = routeros_ipv6_address.apartment_trusted_ula
  id = "*15"
}

resource "routeros_ipv6_address" "apartment_trusted_ula" {
  provider = routeros.apartment

  address         = "${local.apartment_ula_trusted_router}/64"
  interface       = routeros_interface_vlan.apartment["vlan-100-trusted"].name
  comment         = "ULA, router DNS"
  advertise       = true
  auto_link_local = true
  eui_64          = false
  no_dad          = false
  disabled        = false

  lifecycle {
    prevent_destroy = true
  }
}

# Trusted's global /64, cut from the prefix the ISP delegates to the DHCPv6
# client (apartment_wan.tf, pool `wan-pd`). RouterOS stores only the
# pool name and the host part (`::/64`) and shows the expanded ISP prefix in
# `address`; the provider's own diff suppression for from-pool addresses
# treats the read-back `<prefix>::/64` as equal to the configured `::/64`, so
# the ISP prefix never appears here and nothing needs ignore_changes.
import {
  to = routeros_ipv6_address.apartment_trusted_global
  id = "from-pool=wan-pd"
}

resource "routeros_ipv6_address" "apartment_trusted_global" {
  provider = routeros.apartment

  address         = "::/64"
  from_pool       = routeros_ipv6_dhcp_client.apartment_wan.pool_name
  interface       = routeros_interface_vlan.apartment["vlan-100-trusted"].name
  advertise       = true
  auto_link_local = true
  eui_64          = false
  no_dad          = false
  disabled        = false

  lifecycle {
    prevent_destroy = true
  }
}

import {
  for_each = local.apartment_routes
  to       = routeros_ip_route.apartment[each.key]
  id       = "comment=${each.key}"
}

resource "routeros_ip_route" "apartment" {
  provider = routeros.apartment
  for_each = local.apartment_routes

  dst_address   = "172.19.32.0/24"
  gateway       = each.value.gateway
  check_gateway = "ping"
  comment       = each.key
  disabled      = false

  lifecycle {
    prevent_destroy = true
  }
}
