# Adopt the NetBox objects `task netbox:sync` made for mini's nodes before this
# stack owned them, so the first apply imports them instead of creating
# duplicates. An import block needs NetBox's numeric id, which isn't derivable
# here, so the ids are literals, read from NetBox on 2026-12-22 with a
# view-only token: each node's device, the interface `eth0` that holds its
# primary IP, and that IP.
# Delete this file in a follow-up right after the first apply: an import block
# whose target leaves the configuration fails the plan, so while it exists,
# removing a node also needs its entry removed here.
locals {
  netbox_existing_node_ids = {
    "node01.mini.rtrox.io" = { device = 8, interface = 8, ip = 20 }
    "node02.mini.rtrox.io" = { device = 9, interface = 9, ip = 21 }
    "node03.mini.rtrox.io" = { device = 10, interface = 10, ip = 22 }
  }
}

import {
  for_each = local.netbox_existing_node_ids

  to = netbox_device.node[each.key]
  id = tostring(each.value.device)
}

import {
  for_each = local.netbox_existing_node_ids

  to = netbox_device_interface.node[each.key]
  id = tostring(each.value.interface)
}

import {
  for_each = local.netbox_existing_node_ids

  to = netbox_ip_address.node[each.key]
  id = tostring(each.value.ip)
}

# device/<id>/<IP version> (the provider's import format).
import {
  for_each = local.netbox_existing_node_ids

  to = netbox_primary_ip.node[each.key]
  id = "device/${each.value.device}/4"
}
