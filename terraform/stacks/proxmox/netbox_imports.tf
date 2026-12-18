# Adopt the NetBox objects `task netbox:sync` made for the VMs before this stack
# owned them (#2917), so the first apply imports them instead of creating
# duplicates. An import block needs NetBox's numeric id, which isn't derivable
# here, so the ids are literals, read from NetBox on 2026-12-17 with a
# view-only token. devvm wasn't in NetBox then: it is created. Neither VM
# interface had a MAC, so the MACs are created.
# After the first apply the entries can stay (importing an already-managed
# resource is a no-op) or be removed.
locals {
  netbox_existing_ids = {
    runner       = { vm = 1, interface = 1, ip = 13 }
    knot-primary = { vm = 3, interface = 3, ip = 17 }
  }
}

import {
  for_each = local.netbox_existing_ids

  to = netbox_virtual_machine.vm[each.key]
  id = tostring(each.value.vm)
}

import {
  for_each = local.netbox_existing_ids

  to = netbox_virtual_machine_interface.vm[each.key]
  id = tostring(each.value.interface)
}

import {
  for_each = local.netbox_existing_ids

  to = netbox_ip_address.vm[each.key]
  id = tostring(each.value.ip)
}

# vm/<id>/<IP version> (the provider's import format).
import {
  for_each = local.netbox_existing_ids

  to = netbox_primary_ip.vm[each.key]
  id = "vm/${each.value.vm}/4"
}
