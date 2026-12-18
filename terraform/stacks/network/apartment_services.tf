# The apartment router's MAC server and discovery settings (RB5009,
# RouterOS 7), imported unchanged (#2555, step 3, layer 3). Mirrors the router
# as read on 2026-12-16; a plan must show only imports. prevent_destroy on every
# resource. Batch 1 of the follow-ups (#2555) tightens MAC Telnet and MAC WinBox
# to the `mgmt` interface list (the dedicated management port ether8-mgmt and
# the management VLAN, see apartment_interface_lists.tf); everything else here
# is as recorded. Neighbor discovery stays on `static` for now: the NetBox
# network collector builds the router's cables from LLDP on its trunk and
# access ports, so narrowing it waits for an owner decision (e.g. a dedicated
# list of infrastructure ports that leaves out the WAN).
#
# /ip/service is not imported: provider 1.99.1 reads a service by name, but
# its importer stores the RouterOS `.id` as the resource ID, so every import
# fails with "Cannot import non-existent remote object". The services are
# fixed objects whose create is a `set`, so they come into code with the write
# credential as creates that set the router's current values (ftp, telnet, api
# and api-ssl disabled; ssh, www, www-ssl (available-from 172.21.0.0/16) and
# winbox enabled; reverse-proxy, which the provider's name validation rejects,
# stays out). Check then that www-ssl's available-from round-trips: 1.99.1
# calls it `address` and has no drift mapping for it.
#
# The four singletons (MAC server and its two sub-services, neighbor discovery
# settings) have no objects to find: the import id is only a placeholder, and
# the provider reads the path directly. Their create would write to the
# router, so they only ever come in by import.

# MAC Telnet and MAC WinBox were allowed on every interface ("all"); now only
# on the `mgmt` list, so a client on the trusted, IoT or guest VLAN (or the
# WAN) can no longer reach the router at layer 2. The MAC ping responder is on.
import {
  to = routeros_tool_mac_server.apartment
  id = "."
}

resource "routeros_tool_mac_server" "apartment" {
  provider = routeros.apartment

  allowed_interface_list = "mgmt"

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

  allowed_interface_list = "mgmt"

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
# (CDP, LLDP, MNDP). The provider's importer for this one looks the id up by
# `name` and passes an id starting with `*` through unchecked, so it gets a
# `*` placeholder (the read ignores it; the singleton has no id).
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
