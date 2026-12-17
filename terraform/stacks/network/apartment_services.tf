# The apartment router's management services and discovery settings (RB5009,
# RouterOS 7), imported unchanged (#2555, step 3, layer 3). Mirrors the router
# as read on 2026-12-16; a plan must show only imports. prevent_destroy on every
# resource. Several of these settings are looser than they should be (www on
# port 80, MAC server and neighbor discovery on every interface); this change
# only records what is there, tightening comes later.
#
# /ip/service: imported by name (the provider's default lookup). The services
# are fixed objects: deleting the resource only drops it from state.
#   - `numbers` is Required but the router never returns it, so an imported
#     service would plan an in-place change (null to its name), which the
#     read-only user can't apply. `ignore_changes = [numbers]` keeps the plan
#     at imports only; drop it once a write credential exists and the first
#     apply sets it.
#   - www-ssl's `available-from` is 172.21.0.0/16 on the router. The provider
#     (1.99.1) reads and writes that setting as `address`, so
#     it never sees the router's value and a configured `address` would plan a
#     change. It is left unset here; the restriction lives on the router only
#     until the provider catches up or a write credential lets us set it.
#   - `certificate`, `max_sessions`, `tls_version` and `vrf` are always-present
#     values the provider doesn't diff when unset, so they stay out. The
#     reverse-proxy service (port 443, no certificate) is not here: the
#     provider only accepts the eight built-in names for a service, so
#     validation would reject it.
#
# The four singletons (MAC server and its two sub-services, neighbor discovery
# settings) have no objects to find: the import id is only a placeholder, and
# the provider reads the path directly. Their create would write to the
# router, so they only ever come in by import.

locals {
  # Keyed by the RouterOS service name (also the import id).
  apartment_services = {
    ftp     = { port = 21, disabled = true }
    ssh     = { port = 22, disabled = false }
    telnet  = { port = 23, disabled = true }
    www     = { port = 80, disabled = false }
    www-ssl = { port = 443, disabled = false }
    winbox  = { port = 8291, disabled = false }
    api     = { port = 8728, disabled = true }
    api-ssl = { port = 8729, disabled = true }
  }
}

import {
  for_each = local.apartment_services
  to       = routeros_ip_service.apartment[each.key]
  id       = each.key
}

resource "routeros_ip_service" "apartment" {
  provider = routeros.apartment
  for_each = local.apartment_services

  numbers  = each.key
  port     = each.value.port
  disabled = each.value.disabled

  lifecycle {
    prevent_destroy = true
    # Never returned by the router, so an import would otherwise plan a change.
    ignore_changes = [numbers]
  }
}

# MAC Telnet and MAC WinBox are allowed on every interface ("all"), the MAC
# ping responder is on.
import {
  to = routeros_tool_mac_server.apartment
  id = "."
}

resource "routeros_tool_mac_server" "apartment" {
  provider = routeros.apartment

  allowed_interface_list = "all"

  lifecycle {
    prevent_destroy = true
  }
}

import {
  to = routeros_tool_mac_server_winbox.apartment
  id = "."
}

resource "routeros_tool_mac_server_winbox" "apartment" {
  provider = routeros.apartment

  allowed_interface_list = "all"

  lifecycle {
    prevent_destroy = true
  }
}

import {
  to = routeros_tool_mac_server_ping.apartment
  id = "."
}

resource "routeros_tool_mac_server_ping" "apartment" {
  provider = routeros.apartment

  enabled = true

  lifecycle {
    prevent_destroy = true
  }
}

# Neighbor discovery runs on the `static` interface list in both directions
# (CDP, LLDP, MNDP). The provider's importer for this one looks the id up as a
# RouterOS `.id` unless it starts with `*`, so it gets a `*` placeholder (the
# read ignores it; the singleton has no id).
import {
  to = routeros_ip_neighbor_discovery_settings.apartment
  id = "*0"
}

resource "routeros_ip_neighbor_discovery_settings" "apartment" {
  provider = routeros.apartment

  discover_interface_list  = "static"
  discover_interval        = "30s"
  mode                     = "tx-and-rx"
  protocol                 = ["cdp", "lldp", "mndp"]
  lldp_mac_phy_config      = false
  lldp_max_frame_size      = false
  lldp_vlan_info           = false
  lldp_med_net_policy_vlan = "disabled"

  lifecycle {
    prevent_destroy = true
  }
}
