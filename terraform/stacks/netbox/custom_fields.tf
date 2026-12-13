# Custom fields the Ansible fact play fills (docs/NETBOX.md, "Who owns what").
locals {
  custom_fields = {
    os_version = {
      type         = "text"
      label        = "OS version"
      description  = "Operating system and version, from the host's own facts"
      object_types = ["dcim.device", "virtualization.virtualmachine"]
    }
    kernel = {
      type         = "text"
      label        = "Kernel"
      description  = "Running kernel release, from the host's own facts"
      object_types = ["dcim.device", "virtualization.virtualmachine"]
    }
    cpu_model = {
      type         = "text"
      label        = "CPU model"
      description  = "CPU model string, from the host's own facts"
      object_types = ["dcim.device"]
    }
    memory_mb = {
      type         = "integer"
      label        = "Memory (MB)"
      description  = "Installed memory in MB, from the host's own facts"
      object_types = ["dcim.device"]
    }
    facts_updated = {
      type         = "datetime"
      label        = "Facts updated"
      description  = "When the fact play last wrote these fields"
      object_types = ["dcim.device", "virtualization.virtualmachine"]
    }
  }
}

resource "netbox_custom_field" "facts" {
  for_each = local.custom_fields

  lifecycle {
    prevent_destroy = true
  }

  name         = each.key
  type         = each.value.type
  label        = each.value.label
  description  = each.value.description
  object_types = each.value.object_types
  group_name   = "Ansible facts"
}

# What the discovery tool (ansible/netbox/discovery.py) stamps each time it
# sees a device on the network. Interfaces aren't stamped: the device carries it.
resource "netbox_custom_field" "discovered_last_seen" {
  lifecycle {
    prevent_destroy = true
  }

  name         = "discovered_last_seen"
  type         = "datetime"
  label        = "Discovered last seen"
  description  = "When discovery last saw this device on the network (router leases or ARP)"
  object_types = ["dcim.device"]
  group_name   = "Discovery"
}

# The network collector (ansible/netbox/network_collector.py): the host
# interfaces last seen in a switch port's MAC table (an edge port only). It sits
# on the switch's own port, so the collector never writes a host's interface or
# device. Find a host's port with `?cf_seen_interfaces=<interface id>`.
resource "netbox_custom_field" "seen_interfaces" {
  lifecycle {
    prevent_destroy = true
  }

  name                = "seen_interfaces"
  type                = "multiobject"
  related_object_type = "dcim.interface"
  label               = "Seen interfaces"
  description         = "Host interfaces whose MAC the network collector last saw on this (edge) port"
  object_types        = ["dcim.interface"]
  group_name          = "Discovery"
}

# Consecutive collector runs a `discovered-cable` cable has gone unseen; the
# collector removes it at its limit.
resource "netbox_custom_field" "discovered_cable_misses" {
  lifecycle {
    prevent_destroy = true
  }

  name         = "discovered_cable_misses"
  type         = "integer"
  label        = "Discovered cable misses"
  description  = "Consecutive network collector runs this cable was not seen (reset when seen)"
  object_types = ["dcim.cable"]
  group_name   = "Discovery"
}

# Drafts need a role (NetBox requires one on every device). The owner replaces
# it on promotion. The `generic` manufacturer and device type a draft gets
# already exist (seeded by `task netbox:sync`), so they are not managed here.
resource "netbox_device_role" "discovered" {
  name      = "discovered"
  slug      = "discovered"
  color_hex = "00bcd4"
}
