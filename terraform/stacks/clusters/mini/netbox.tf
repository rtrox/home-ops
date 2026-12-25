# mini's nodes in NetBox: whatever creates or manages a machine registers it
# (owner, 2026-12-17; the proxmox stack's netbox.tf is the same pattern, #2917).
# mini's three MS-A2 nodes are physical machines managed by topf/Talos
# (clusters/mini/talos/topf.yaml), and this stack is mini's Terraform home, so
# each node's NetBox device, interface, IP and primary IP are written here.
# `task netbox:sync` no longer creates them.
#
# Terraform owns only what it can know: the name, site, description, the
# interface's name, the IP (topf's address with its VLAN's prefix length,
# dns_name, description) and the primary IP, and the tag managed-by-terraform.
# Everything else on the device is the owner's or another writer's, so it is
# set only when a node is first created (role unmanaged, device type generic,
# status active, as the sync made them) and then ignored: see ignore_changes.
# MACs aren't managed here (Talos doesn't expose them to Terraform; the owner
# or the MAC importer sets them), and nothing here ever sends one, so an
# existing MAC stays (the provider's interface update keeps a primary MAC it
# doesn't manage, upstream issue #961).
#
# Where each value comes from (#2920, phase C4; all of it came from the frozen
# inventory/hosts.yaml and sites.yaml before):
# - The node list and addresses: topf.yaml, Talos's own config and what
#   actually manages these machines. Not NetBox: this stack writes the nodes'
#   NetBox entries, so reading the list back from there would be circular (a
#   device deleted in the UI would plan its own entry away).
# - The site and the IPs' prefix length: NetBox IPAM, the owner's, never
#   written here. The one IPv4 prefix whose subnet_name is exactly mini-nodes
#   and that holds every topf address gives the site; its VLAN's own prefix
#   (the VLAN's IPv4 prefix with no subnet_name, as the netbox_ipam lookup
#   reads it) gives the prefix length. Fail-closed postconditions bound both.
# - The description, the dns_name (the node's name) and the creation-time
#   `subnet` host var: constants below, the values the inventory had.
#
# The scaffolding (site, role, device type) is looked up and never created:
# `task netbox:sync` and the owner make it. The token (mini-stack, netbox stack
# users.tf) can write only devices named like these nodes, their interfaces
# and the IPs on those interfaces, and view the prefixes.
locals {
  # The nodes: topf.yaml's, by host name (internal_records.tf reads it too).
  topf_nodes = {
    for n in yamldecode(file("${path.module}/../../../../clusters/mini/talos/topf.yaml")).nodes : n.host => n
  }
  # A sanity bound, not a source: change it in the same PR that adds or
  # removes a node in topf.yaml.
  mini_node_count = 3
  # The subnet_name of the nodes' prefix in NetBox, and the knot role's
  # knot_mini_nodes host var.
  mini_nodes_subnet = "mini-nodes"
  # What every node's device and IP are described as.
  netbox_node_description = "Kubernetes (mini)"

  # The nodes' prefix: subnet_name exactly mini-nodes (compared client-side:
  # NetBox's custom-field filter is a substring match), IPv4, and holding
  # every topf address. After the move to the house each site may have one;
  # the addresses pick the right one.
  mini_nodes_prefixes = [
    for p in data.netbox_prefixes.mini_nodes.prefixes : p
    if try(p.custom_fields.subnet_name, "") == local.mini_nodes_subnet && p.family == 4 &&
    alltrue([for n in values(local.topf_nodes) : try(cidrsubnet("${n.ip}/${split("/", p.prefix)[1]}", 0, 0) == p.prefix, false)])
  ]
  # The VLAN's own network: its IPv4 prefix with no subnet_name.
  mini_vlan_prefixes = [
    for p in data.netbox_prefixes.mini_vlan.prefixes : p
    if p.family == 4 && try(coalesce(p.custom_fields.subnet_name, ""), "") == ""
  ]
  # The IPs' prefix length and the devices' site. The data sources'
  # postconditions fail first unless each list has exactly one prefix.
  netbox_node_prefix_length = split("/", local.mini_vlan_prefixes[0].prefix)[1]
  netbox_node_site_id       = local.mini_nodes_prefixes[0].site_id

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
    for k in keys(local.topf_nodes) : k => sort(setunion(
      ["managed-by-terraform"],
      setsubtract(try(local.netbox_node_current_tags[k], []), ["inventory-sync"]),
    ))
  }
}

# The nodes' prefix, filtered client-side above. The postconditions repeat the
# local's filter on `self`: a data source's own condition can't read a local
# built from it.
data "netbox_prefixes" "mini_nodes" {
  filters = [
    { name = "cf_subnet_name", value = local.mini_nodes_subnet },
    { name = "family", value = "4" },
  ]

  lifecycle {
    postcondition {
      condition = length([
        for p in self.prefixes : p.id
        if try(p.custom_fields.subnet_name, "") == local.mini_nodes_subnet && p.family == 4 &&
        alltrue([for n in values(local.topf_nodes) : try(cidrsubnet("${n.ip}/${split("/", p.prefix)[1]}", 0, 0) == p.prefix, false)])
      ]) == 1
      error_message = "NetBox needs exactly one IPv4 prefix with subnet_name exactly ${local.mini_nodes_subnet} that holds every node address in topf.yaml (${join(", ", sort([for n in values(local.topf_nodes) : try(n.ip, "no ip")]))})."
    }
    # A sanity bound: the prefix is active, scoped to a site, on a VLAN, and
    # between a /16 and a /28. A NetBox edit rides along, ungated, with
    # a merge that changes this stack (any other merge gates it, #3051), so a
    # slip could otherwise move the nodes' devices to another site with no
    # review.
    postcondition {
      condition = alltrue([
        for p in self.prefixes :
        p.status == "active" && p.scope_type == "dcim.site" && p.site_id != null && p.vlan_id != null &&
        tonumber(split("/", p.prefix)[1]) >= 16 && tonumber(split("/", p.prefix)[1]) <= 28
        if try(p.custom_fields.subnet_name, "") == local.mini_nodes_subnet && p.family == 4 &&
        alltrue([for n in values(local.topf_nodes) : try(cidrsubnet("${n.ip}/${split("/", p.prefix)[1]}", 0, 0) == p.prefix, false)])
      ])
      error_message = "NetBox's ${local.mini_nodes_subnet} prefix must be active, scoped to a site, on a VLAN, and between a /16 and a /28."
    }
  }
}

# Every IPv4 prefix of the nodes' VLAN, filtered client-side above.
data "netbox_prefixes" "mini_vlan" {
  filters = [
    { name = "vlan_id", value = tostring(local.mini_nodes_prefixes[0].vlan_id) },
    { name = "family", value = "4" },
  ]

  lifecycle {
    postcondition {
      condition = length([
        for p in self.prefixes : p.id
        if p.family == 4 && try(coalesce(p.custom_fields.subnet_name, ""), "") == ""
      ]) == 1
      error_message = "The ${local.mini_nodes_subnet} prefix's VLAN needs exactly one IPv4 prefix with no subnet_name in NetBox (the VLAN's own network)."
    }
    # A sanity bound on the nodes' IPs' prefix length: the VLAN's prefix is
    # active, at the mini-nodes prefix's site, between a /16 and a /24 (the
    # inventory had a /16), and holds the mini-nodes prefix.
    postcondition {
      condition = alltrue([
        for p in self.prefixes :
        p.status == "active" && p.scope_type == "dcim.site" && p.site_id == local.mini_nodes_prefixes[0].site_id &&
        tonumber(split("/", p.prefix)[1]) >= 16 && tonumber(split("/", p.prefix)[1]) <= 24 &&
        tonumber(split("/", p.prefix)[1]) <= tonumber(split("/", local.mini_nodes_prefixes[0].prefix)[1]) &&
        cidrsubnet("${split("/", local.mini_nodes_prefixes[0].prefix)[0]}/${split("/", p.prefix)[1]}", 0, 0) == p.prefix
        if p.family == 4 && try(coalesce(p.custom_fields.subnet_name, ""), "") == ""
      ])
      error_message = "The VLAN prefix of NetBox's ${local.mini_nodes_subnet} prefix must be active, at the same site, between a /16 and a /24, and hold ${local.mini_nodes_prefixes[0].prefix}."
    }
  }
}

data "netbox_device_role" "node" {
  slug = local.netbox_node_role

  lifecycle {
    # The node list is topf.yaml's: exactly local.mini_node_count nodes, each
    # named *.mini.rtrox.io with a distinct IPv4 address. Checked here, on a
    # data source with exactly one instance, so it also fails when topf lists
    # none (an empty for_each would otherwise plan every node's NetBox entry
    # away unchecked).
    precondition {
      condition = (
        length(local.topf_nodes) == local.mini_node_count &&
        alltrue([for h in keys(local.topf_nodes) : endswith(h, ".mini.rtrox.io")]) &&
        alltrue([for n in values(local.topf_nodes) : can(cidrhost("${n.ip}/32", 0)) && !strcontains(n.ip, ":")]) &&
        length(distinct([for n in values(local.topf_nodes) : try(n.ip, "no ip")])) == length(local.topf_nodes)
      )
      error_message = "topf.yaml must list exactly ${local.mini_node_count} nodes (it lists ${join(", ", sort(keys(local.topf_nodes)))}), each named *.mini.rtrox.io with a distinct IPv4 ip. Adding or removing a node? Change local.mini_node_count in the same PR."
    }
  }
}

data "netbox_device_type" "node" {
  slug = local.netbox_node_device_type
}

# Read for the tags only (above). Repeating `name` sends it once per value.
data "netbox_devices" "mini" {
  filters = [for k in keys(local.topf_nodes) : { name = "name", value = k }]
}

resource "netbox_device" "node" {
  for_each = local.topf_nodes

  name        = each.key
  site_id     = local.netbox_node_site_id
  description = local.netbox_node_description
  tags        = local.netbox_node_tags[each.key]

  # At creation only, then the owner's (ignore_changes).
  role_id        = data.netbox_device_role.node.id
  device_type_id = data.netbox_device_type.node.id
  status         = "active"
  # The host var the knot role's knot_mini_nodes reads (config_context.subnet)
  # to put the node in Knot's ACLs, as the existing nodes have it.
  local_context_data = jsonencode({ subnet = local.mini_nodes_subnet })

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
  }
}

resource "netbox_device_interface" "node" {
  for_each = local.topf_nodes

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

# topf's address with its VLAN's prefix length (from NetBox), as the sync
# wrote it. The node's name is its dns_name.
resource "netbox_ip_address" "node" {
  for_each = local.topf_nodes

  ip_address          = "${each.value.ip}/${local.netbox_node_prefix_length}"
  status              = "active"
  dns_name            = each.key
  description         = local.netbox_node_description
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
  for_each = local.topf_nodes

  device_id     = netbox_device.node[each.key].id
  ip_address_id = netbox_ip_address.node[each.key].id
}
