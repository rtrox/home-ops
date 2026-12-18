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
# drops both from the maps below and moves their state to undeclared addresses
# (the `moved` blocks at the end of this file), so the plan destroys only those
# two and `prevent_destroy` stays on every other pool and server. (A
# lifecycle setting is per resource block, not per instance, so dropping the
# keys alone would trip it.) Checked on the router on 2026-12-17: no leases on
# dhcp-local, no 192.168.88.x address and no DHCP network for it. Leases (static
# ones too) are
# not imported: they carry MACs, and the leftover static leases are deleted
# later.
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
  # servers; Kea on ns3/ns4 serves every VLAN. Each hands out the router itself
  # as DNS (it forwards to 1.1.1.1): the fallback is for when the Pis are down,
  # and then the apartment resolvers are down too (owner, 2026-12-17).
  apartment_dhcp_networks = {
    "172.20.0.0/16" = {
      comment = "Mgmt Network"
      dns     = ["172.20.254.1"]
      gateway = "172.20.254.1"
    }
    "172.21.0.0/16" = {
      comment = "Trusted Network"
      dns     = ["172.21.254.1"]
      gateway = "172.21.254.1"
    }
    "172.22.0.0/16" = {
      comment = "IoT Network"
      dns     = ["172.22.254.1"]
      gateway = "172.22.254.1"
    }
    "172.23.0.0/16" = {
      comment = "Guest Network"
      dns     = ["172.23.254.1"]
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

  lifecycle {
    prevent_destroy = true
  }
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

  lifecycle {
    prevent_destroy = true
  }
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

# dhcp-local and pool-root are destroyed on the router by moving their state to
# addresses no resource declares. The order of the two destroys is not
# enforced (no graph edge between them): if RouterOS refuses to delete the
# pool while the server still uses it, the apply errors on the pool and a
# re-run finishes it. The moved blocks can be deleted after that apply.
moved {
  from = routeros_ip_dhcp_server.apartment["dhcp-local"]
  to   = routeros_ip_dhcp_server.dhcp_local_retired
}

moved {
  from = routeros_ip_pool.apartment["pool-root"]
  to   = routeros_ip_pool.pool_root_retired
}
