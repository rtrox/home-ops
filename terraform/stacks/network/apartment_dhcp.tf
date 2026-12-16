# The apartment router's DHCP settings (RB5009, RouterOS 7), imported unchanged
# (#2555, step 3, layer 1). Everything below mirrors the router as read on
# 2026-12-16; a plan must show only imports. Layer 1 has no write credential
# (the provider logs in as the read-only `tf-plan` user), so an apply could not
# change the router anyway.
#
# prevent_destroy on every resource: a destroy would delete live router config.
# Same guard as the ZTNet droplet.
#
# The Kea DHCP servers on ns3/ns4 (#2670) answer every VLAN through the router's
# relays. The four per-VLAN servers below are disabled fallbacks since the Kea
# cutover; `dhcp-local` on bridge-lan is the factory-default break-glass server
# and stays enabled. Kea owns the VLANs' pool ranges, so `pool-trusted` is
# narrowed to a /24 that can't overlap Kea's pool if the fallback is ever
# switched on. Leases (static ones too) are not imported: they carry MACs, and
# the leftover static leases are deleted later (#2555, step 2).

locals {
  # Router `.id` values (the import IDs) sit next to each object.
  apartment_pools = {
    pool-mgmt = {
      id     = "*1"
      ranges = ["172.20.250.2-172.20.252.254"]
    }
    pool-trusted = {
      id     = "*2"
      ranges = ["172.21.252.2-172.21.252.254"]
    }
    pool-iot = {
      id     = "*3"
      ranges = ["172.22.250.2-172.22.252.254"]
    }
    pool-guest = {
      id     = "*4"
      ranges = ["172.23.250.2-172.23.252.254"]
    }
    pool-root = {
      id      = "*5"
      ranges  = ["192.168.88.100-192.168.88.200"]
      comment = "pool-root"
    }
  }

  apartment_dhcp_servers = {
    dhcp-mgmt = {
      id         = "*1"
      interface  = "vlan-10-mgmt"
      pool       = "pool-mgmt"
      disabled   = true
      lease_time = "1h"
    }
    dhcp-trusted = {
      id         = "*2"
      interface  = "vlan-100-trusted"
      pool       = "pool-trusted"
      disabled   = true
      lease_time = "1h"
    }
    dhcp-iot = {
      id         = "*3"
      interface  = "vlan-200-iot"
      pool       = "pool-iot"
      disabled   = true
      lease_time = "1h"
    }
    dhcp-guest = {
      id         = "*4"
      interface  = "vlan-300-guest"
      pool       = "pool-guest"
      disabled   = true
      lease_time = "1h"
    }
    dhcp-local = {
      id         = "*5"
      interface  = "bridge-lan"
      pool       = "pool-root"
      disabled   = false
      lease_time = "30m"
      # RouterOS `server-address` (the provider's src_address).
      src_address = "192.168.88.1"
    }
  }

  # By network address. The trusted network's DNS servers are dns-a2 and dns-a1,
  # which #2847 retires: imported as they are.
  apartment_dhcp_networks = {
    "172.20.0.0/16" = {
      id      = "*1"
      comment = "Mgmt Network"
      dns     = ["172.20.254.1"]
      gateway = "172.20.254.1"
    }
    "172.21.0.0/16" = {
      id      = "*2"
      comment = "Trusted Network"
      # TODO(#2847): a follow-up PR points this at the apartment VIP and
      # ns3/ns4 (dns-a1 and dns-a2 are retired). Unchanged here, so the import
      # plan is clean.
      dns     = ["172.19.32.53", "172.21.99.1"]
      gateway = "172.21.254.1"
    }
    "172.22.0.0/16" = {
      id      = "*3"
      comment = "IoT Network"
      dns     = ["172.22.254.1"]
      gateway = "172.22.254.1"
    }
    "172.23.0.0/16" = {
      id      = "*4"
      comment = "Guest Network"
      dns     = ["172.23.254.1"]
      gateway = "172.23.254.1"
    }
  }

  # Relays to Kea on ns3 and ns4 (inventory/hosts.yaml), one per served VLAN;
  # `local` is the VLAN's router address.
  apartment_dhcp_relays = {
    relay-mgmt = {
      id        = "*3"
      interface = "vlan-10-mgmt"
      local     = "172.20.254.1"
    }
    relay-iot = {
      id        = "*2"
      interface = "vlan-200-iot"
      local     = "172.22.254.1"
    }
    relay-guest = {
      id        = "*1"
      interface = "vlan-300-guest"
      local     = "172.23.254.1"
    }
  }
}

import {
  for_each = local.apartment_pools
  to       = routeros_ip_pool.apartment[each.key]
  id       = each.value.id
}

resource "routeros_ip_pool" "apartment" {
  provider = routeros.apartment
  for_each = local.apartment_pools

  name    = each.key
  ranges  = each.value.ranges
  comment = try(each.value.comment, null)

  lifecycle {
    prevent_destroy = true
  }
}

import {
  for_each = local.apartment_dhcp_servers
  to       = routeros_ip_dhcp_server.apartment[each.key]
  id       = each.value.id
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
  src_address               = try(each.value.src_address, null)

  lifecycle {
    prevent_destroy = true
  }
}

import {
  for_each = local.apartment_dhcp_networks
  to       = routeros_ip_dhcp_server_network.apartment[each.key]
  id       = each.value.id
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
  id       = each.value.id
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
