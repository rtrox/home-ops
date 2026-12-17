# The apartment router's interface lists and their members (RB5009, RouterOS
# 7), imported unchanged (#2555, step 3, layer 2). The firewall (layer 3) refers
# to these lists by name. Mirrors the router as read on 2026-12-16; a plan must
# show only imports. prevent_destroy on every resource.
#
# The four built-in lists (all, none, dynamic, static) are not managed.
# Lists are imported by name. A member has no single field that is unique (the
# same interface sits in several lists), so members are imported by their
# RouterOS `.id`: the provider accepts a `*`-prefixed id as it is. The ids are
# only an import handle (the state keeps the provider's own id) and matter only
# until the first apply. A deleted id fails the import; an id that pointed at
# another member would import it and plan an in-place update, which the
# read-only user and the gated apply can't carry out.
#
# The ZeroTier interface is in no list; it comes with step 6.

locals {
  # Keyed by name.
  apartment_interface_lists = {
    mgmt             = { comment = "Management Interface List" }
    vlan             = { comment = "All VLANs excluding Management" }
    wan              = { comment = "WAN Interface List" }
    mDNS             = {}
    routable-to-zt   = { comment = "interfaces that can access zerotier" }
    routable-from-zt = { comment = "Interfaces that can be accessed via zerotier" }
  }

  # Keyed by "<list>/<interface>"; `id` is the RouterOS `.id` for the import.
  apartment_interface_list_members = {
    "mgmt/ether8-mgmt"                  = { id = "*1", comment = "Dedicated Management Port" }
    "mgmt/vlan-10-mgmt"                 = { id = "*2", comment = "Management VLAN" }
    "vlan/vlan-100-trusted"             = { id = "*3", comment = "Trusted VLAN" }
    "vlan/vlan-200-iot"                 = { id = "*4", comment = "IOT VLAN" }
    "vlan/vlan-300-guest"               = { id = "*5", comment = "Guest VLAN" }
    "wan/ether1-wan"                    = { id = "*6" }
    "mDNS/vlan-100-trusted"             = { id = "*7" }
    "mDNS/vlan-200-iot"                 = { id = "*8" }
    "routable-to-zt/vlan-100-trusted"   = { id = "*9" }
    "routable-to-zt/vlan-10-mgmt"       = { id = "*A" }
    "routable-from-zt/vlan-200-iot"     = { id = "*B" }
    "routable-from-zt/vlan-100-trusted" = { id = "*C" }
    "routable-from-zt/vlan-10-mgmt"     = { id = "*D" }
  }
}

import {
  for_each = local.apartment_interface_lists
  to       = routeros_interface_list.apartment[each.key]
  id       = each.key
}

resource "routeros_interface_list" "apartment" {
  provider = routeros.apartment
  for_each = local.apartment_interface_lists

  name    = each.key
  comment = try(each.value.comment, null)

  lifecycle {
    prevent_destroy = true
  }
}

import {
  for_each = local.apartment_interface_list_members
  to       = routeros_interface_list_member.apartment[each.key]
  id       = each.value.id
}

resource "routeros_interface_list_member" "apartment" {
  provider = routeros.apartment
  for_each = local.apartment_interface_list_members

  list      = routeros_interface_list.apartment[split("/", each.key)[0]].name
  interface = split("/", each.key)[1]
  comment   = try(each.value.comment, null)
  disabled  = false

  lifecycle {
    prevent_destroy = true
  }
}
