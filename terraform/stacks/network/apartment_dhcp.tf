# The apartment router's DHCP settings (RB5009, RouterOS 7), imported unchanged
# (#2555, step 3, layer 1). Everything below mirrors the router as read on
# 2026-12-16; a plan must show only imports. Layer 1 has no write credential
# (the provider logs in as the read-only `tf-plan` user), so an apply could not
# change the router anyway.
#
# prevent_destroy on every resource: a destroy would delete live router config.
# Same guard as the ZTNet droplet.
#
# The Kea DHCP servers on ns3/ns4 (#2670) answer every VLAN: trusted directly
# (ns3/ns4 sit on it), the others through the router's relays. The four
# per-VLAN servers below are disabled fallbacks since the Kea cutover. Every
# fallback pool overlaps Kea's range for that VLAN (pool-trusted was narrowed
# during the cutover, then Kea widened over it), so enable one only with Kea
# stopped and its leases (24 h) expired, or it hands out addresses Kea already
# leased. `dhcp-local` on bridge-lan (a leftover factory-default server with
# its pool `pool-root`) was enabled but not a working break-glass path:
# bridge-lan has no 192.168.88.0/24 address and there is no network entry for
# it. Owner decision (Dec 2026): remove it. Batch 1 of the follow-ups (#2555)
# drops both from the maps below, which plans their destroy; since a lifecycle
# setting is per resource block, not per instance, `prevent_destroy` is off on
# the pool and server resources until that apply has run (a follow-up puts it
# back). Leases (static ones too) are
# not imported: they carry MACs, and the leftover static leases are deleted
# later.
#
# The fallback servers' networks hand out the apartment's resolvers, the same
# addresses Kea gives each VLAN, so a fallback lease works like a Kea one.
#
# Import IDs are the objects' names (the provider looks up a non-`*` id by
# name, or by `field=value`), not RouterOS `.id`s, which change if an object is
# re-created.
#
# To stop managing one of these, use a `removed` block with
# `lifecycle { destroy = false }`; deleting its key would plan a destroy of
# live router config (blocked by prevent_destroy, but don't rely on that).

locals {
  apartment_pools = {
    pool-mgmt = {
      ranges = ["172.20.250.2-172.20.252.254"]
    }
    pool-trusted = {
      ranges = ["172.21.252.2-172.21.252.254"]
    }
    pool-iot = {
      ranges = ["172.22.250.2-172.22.252.254"]
    }
    pool-guest = {
      ranges = ["172.23.250.2-172.23.252.254"]
    }
  }

  apartment_dhcp_servers = {
    dhcp-mgmt = {
      interface  = "vlan-10-mgmt"
      pool       = "pool-mgmt"
      disabled   = true
      lease_time = "1h"
    }
    dhcp-trusted = {
      interface  = "vlan-100-trusted"
      pool       = "pool-trusted"
      disabled   = true
      lease_time = "1h"
    }
    dhcp-iot = {
      interface  = "vlan-200-iot"
      pool       = "pool-iot"
      disabled   = true
      lease_time = "1h"
    }
    dhcp-guest = {
      interface  = "vlan-300-guest"
      pool       = "pool-guest"
      disabled   = true
      lease_time = "1h"
    }
  }

  # By network address. These are the router's own (disabled) fallback DHCP
  # servers; Kea on ns3/ns4 serves every VLAN. Each hands out the same DNS
  # servers Kea does: `domain-name-servers` is the VLAN's `dns_servers` in
  # inventory/sites.yaml (rendered by ansible/roles/kea/filter_plugins/kea.py),
  # the same three for all four VLANs: the apartment DNS VIP, then ns3 and
  # ns4. Keep this in step with sites.yaml.
  apartment_fallback_dns = ["172.21.99.10", "172.21.99.3", "172.21.99.4"]

  apartment_dhcp_networks = {
    "172.20.0.0/16" = {
      comment = "Mgmt Network"
      dns     = local.apartment_fallback_dns
      gateway = "172.20.254.1"
    }
    "172.21.0.0/16" = {
      comment = "Trusted Network"
      dns     = local.apartment_fallback_dns
      gateway = "172.21.254.1"
    }
    "172.22.0.0/16" = {
      comment = "IoT Network"
      dns     = local.apartment_fallback_dns
      gateway = "172.22.254.1"
    }
    "172.23.0.0/16" = {
      comment = "Guest Network"
      dns     = local.apartment_fallback_dns
      gateway = "172.23.254.1"
    }
  }

  # Relays to Kea on ns3 and ns4 (inventory/hosts.yaml), one per relayed VLAN
  # (trusted has none: ns3/ns4 are on it); `local` is the VLAN's router address.
  apartment_dhcp_relays = {
    relay-mgmt = {
      interface = "vlan-10-mgmt"
      local     = "172.20.254.1"
    }
    relay-iot = {
      interface = "vlan-200-iot"
      local     = "172.22.254.1"
    }
    relay-guest = {
      interface = "vlan-300-guest"
      local     = "172.23.254.1"
    }
  }
}

import {
  for_each = local.apartment_pools
  to       = routeros_ip_pool.apartment[each.key]
  id       = each.key
}

resource "routeros_ip_pool" "apartment" {
  provider = routeros.apartment
  for_each = local.apartment_pools

  name    = each.key
  ranges  = each.value.ranges
  comment = try(each.value.comment, null)
}

import {
  for_each = local.apartment_dhcp_servers
  to       = routeros_ip_dhcp_server.apartment[each.key]
  id       = each.key
}

resource "routeros_ip_dhcp_server" "apartment" {
  provider = routeros.apartment
  for_each = local.apartment_dhcp_servers

  name                      = each.key
  interface                 = each.value.interface
  address_pool              = routeros_ip_pool.apartment[each.value.pool].name
  disabled                  = each.value.disabled
  lease_time                = each.value.lease_time
  dynamic_lease_identifiers = "client-mac,client-id"
}

import {
  for_each = local.apartment_dhcp_networks
  to       = routeros_ip_dhcp_server_network.apartment[each.key]
  id       = "address=${each.key}"
}

resource "routeros_ip_dhcp_server_network" "apartment" {
  provider = routeros.apartment
  for_each = local.apartment_dhcp_networks

  address    = each.key
  comment    = each.value.comment
  dns_server = each.value.dns
  gateway    = each.value.gateway

  lifecycle {
    prevent_destroy = true
  }
}

import {
  for_each = local.apartment_dhcp_relays
  to       = routeros_ip_dhcp_relay.apartment[each.key]
  id       = each.key
}

resource "routeros_ip_dhcp_relay" "apartment" {
  provider = routeros.apartment
  for_each = local.apartment_dhcp_relays

  name            = each.key
  interface       = each.value.interface
  local_address   = each.value.local
  dhcp_server     = "172.21.99.3,172.21.99.4" # ns3, ns4
  dhcp_server_vrf = "main"
  add_relay_info  = false
  delay_threshold = "none"
  disabled        = false

  lifecycle {
    prevent_destroy = true
  }
}
