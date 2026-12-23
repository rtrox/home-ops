# mini's nodes in NetBox: whatever creates or manages a machine registers it
# (owner, 2026-12-17; the proxmox stack's netbox.tf is the same pattern, #2917).
# mini's three MS-A2 nodes are physical machines managed by topf/Talos
# (clusters/mini/talos/topf.yaml), and this stack is mini's Terraform home, so
# each node's NetBox device, interface, IP and primary IP are written here.
# `task netbox:sync` no longer creates them.
#
# Terraform owns only what it can know: the name, site, description, the
# interface's name, the IP (the inventory address with its VLAN's prefix
# length, dns_name, description) and the primary IP, and the tag
# managed-by-terraform. Everything else on the device is the owner's or another
# writer's, so it is set only when a node is first created (role unmanaged,
# device type generic, status active, as the sync made them) and then ignored:
# see ignore_changes. MACs aren't managed here (Talos doesn't expose them to
# Terraform; the owner or the MAC importer sets them), and nothing here ever
# sends one, so an existing MAC stays (the provider's interface update keeps a
# primary MAC it doesn't manage, upstream issue #961).
#
# The scaffolding (site, role, device type) is looked up and never created:
# `task netbox:sync` and the owner make it. The token (mini-stack, netbox stack
# users.tf) can write only devices named like these nodes, their interfaces
# and the IPs on those interfaces.
locals {
  # The nodes: the inventory hosts in the `mini-nodes` subnet (as the knot
  # role's knot_mini_nodes picks them), checked against topf.yaml's node list
  # below. The netbox stack derives the token's device names the same way.
  netbox_node_inventory = {
    for name, h in local.inventory_all_hosts : name => h
    if try(h.subnet, null) == "mini-nodes"
  }
  inventory_sites = yamldecode(file("${path.module}/../../../../inventory/sites.yaml"))
  topf_nodes = {
    for n in yamldecode(file("${path.module}/../../../../clusters/mini/talos/topf.yaml")).nodes : n.host => n
  }

  # Set at creation only (then ignore_changes): what the sync gave them.
  netbox_node_role        = "unmanaged"
  netbox_node_device_type = "generic"
  # The interface that holds the primary IP, named as the sync named it (it is
  # NetBox's label; Talos calls the link lan0, an alias of eth2).
  netbox_node_interface      = "eth0"
  netbox_node_interface_type = "other"

  # The nodes' current tags in NetBox. Terraform owns only managed-by-terraform:
  # the others (the owner's) are kept as they are, and the sync's old
  # `inventory-sync` is dropped, since the sync no longer owns them. A tag
  # change made between a plan and its apply is lost; re-add it.
  netbox_node_current_tags = {
    for d in data.netbox_devices.mini.devices : d.name => d.tags
  }
  netbox_node_tags = {
    for k in keys(local.netbox_node_inventory) : k => sort(setunion(
      ["managed-by-terraform"],
      setsubtract(try(local.netbox_node_current_tags[k], []), ["inventory-sync"]),
    ))
  }
}

data "netbox_site" "node" {
  for_each = toset([for h in values(local.netbox_node_inventory) : h.site])

  slug = each.key
}

data "netbox_device_role" "node" {
  slug = local.netbox_node_role

  lifecycle {
    # topf.yaml is what manages these machines: the inventory's node list must
    # match it. Checked here, on a data source with exactly one instance, so
    # it also fails when no host is in the mini-nodes subnet (an empty
    # for_each would otherwise plan every node's NetBox entry away unchecked).
    precondition {
      condition     = length(local.netbox_node_inventory) > 0 && toset(keys(local.netbox_node_inventory)) == toset(keys(local.topf_nodes))
      error_message = "The inventory's mini-nodes hosts (${join(", ", sort(keys(local.netbox_node_inventory)))}) are not topf.yaml's nodes (${join(", ", sort(keys(local.topf_nodes)))})."
    }
  }
}

data "netbox_device_type" "node" {
  slug = local.netbox_node_device_type
}

# Read for the tags only (above). Repeating `name` sends it once per value.
data "netbox_devices" "mini" {
  filters = [for k in keys(local.netbox_node_inventory) : { name = "name", value = k }]
}

resource "netbox_device" "node" {
  for_each = local.netbox_node_inventory

  name        = each.key
  site_id     = data.netbox_site.node[each.value.site].id
  description = try(each.value.purpose, null)
  tags        = local.netbox_node_tags[each.key]

  # At creation only, then the owner's (ignore_changes).
  role_id        = data.netbox_device_role.node.id
  device_type_id = data.netbox_device_type.node.id
  status         = "active"
  # The host var the knot role's knot_mini_nodes reads (config_context.subnet)
  # to put the node in Knot's ACLs, as the existing nodes have it.
  local_context_data = jsonencode({ subnet = each.value.subnet })

  lifecycle {
    # The owner's, or another writer's: the role, device type, status and
    # local config context (created unmanaged, generic, active, the `subnet`
    # host var), comments, and every other optional
    # field the stack doesn't set. The provider sends the whole device on an
    # update, so an owner's value would otherwise be planned back to null.
    # The fact play owns serial and platform, discovery the custom field
    # discovered_last_seen (custom_fields).
    ignore_changes = [
      role_id, device_type_id, status,
      serial, platform_id, custom_fields,
      local_context_data, comments,
      tenant_id, asset_tag, location_id, rack_id, rack_face, rack_position,
      airflow, latitude, longitude, cluster_id, config_template_id, owner_id,
      virtual_chassis_id, virtual_chassis_position, virtual_chassis_priority,
    ]

    # Each node's address must be its ip in topf.yaml (the node list itself is
    # checked on data.netbox_device_role.node).
    precondition {
      condition     = try(local.topf_nodes[each.key].ip, null) == each.value.address
      error_message = "${each.key}'s inventory address is not its ip in clusters/mini/talos/topf.yaml."
    }
  }
}

resource "netbox_device_interface" "node" {
  for_each = local.netbox_node_inventory

  name      = local.netbox_node_interface
  device_id = netbox_device.node[each.key].id
  tags      = ["managed-by-terraform"]

  # At creation only, then the owner's (ignore_changes).
  type = local.netbox_node_interface_type

  lifecycle {
    # Every optional field the stack doesn't set, and the type after creation:
    # the provider sends the whole interface on an update, so an owner's value
    # would otherwise be planned back to null. The primary MAC isn't an
    # attribute of this resource, and the update leaves it alone.
    ignore_changes = [
      type, custom_fields, description, label, enabled, mgmt_only, mgmtonly,
      mark_connected, mtu, speed, duplex, mode, wwn, owner_id, module_id,
      bridge_id, lag_device_interface_id, parent_device_interface_id,
      untagged_vlan, untagged_vlan_id, tagged_vlans, tagged_vlan_ids,
      qinq_svlan_id, vlan_translation_policy_id, vrf_id, vdc_ids,
      poe_mode, poe_type, rf_role, rf_channel, rf_channel_frequency,
      rf_channel_width, tx_power, wireless_lan_ids,
    ]
  }
}

# The inventory address with its VLAN's prefix length, as the sync wrote it.
resource "netbox_ip_address" "node" {
  for_each = local.netbox_node_inventory

  ip_address          = "${each.value.address}/${split("/", local.inventory_sites.sites[each.value.site].vlans[each.value.vlan].cidr)[1]}"
  status              = "active"
  dns_name            = try(each.value.dns_name, null)
  description         = try(each.value.purpose, null)
  device_interface_id = netbox_device_interface.node[each.key].id
  tags                = ["managed-by-terraform"]

  lifecycle {
    # Optional fields the stack doesn't set: the owner's.
    ignore_changes = [
      custom_fields, comments, role, tenant_id, vrf_id, owner_id,
      nat_inside_id, nat_inside_address_id,
    ]
  }
}

resource "netbox_primary_ip" "node" {
  for_each = local.netbox_node_inventory

  device_id     = netbox_device.node[each.key].id
  ip_address_id = netbox_ip_address.node[each.key].id
}
