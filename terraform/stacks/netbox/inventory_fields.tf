# The inventory's YAML-only data (#2920, phase A): schema only, the values are
# seeded later. Field names are the contract the readers will use.
locals {
  inventory_custom_fields = {
    kea_reservations = {
      type          = "boolean"
      label         = "Kea reservations"
      description   = "Kea may serve NetBox reservations in this subnet"
      object_types  = ["ipam.prefix"]
      default_value = "false"
    }
    purpose = {
      type         = "text"
      label        = "Purpose"
      description  = "What the subnet is for (the inventory's purpose)"
      object_types = ["ipam.prefix"]
    }
    # Added in phase B (after the first apply of this file): the subnet's key in
    # sites.yaml (mini-nodes, streaming, ...), which Kea's guard
    # (kea_guard_subnets), reserve.py's classes and the mini-nodes selections
    # key on. NetBox otherwise has it only inside the description.
    subnet_name = {
      type         = "text"
      label        = "Subnet name"
      description  = "The subnet's name in the inventory (e.g. mini-nodes); readers select subnets by it"
      object_types = ["ipam.prefix"]
    }
    # JSON, not text: a typed list of address strings that NetBox validates as
    # JSON, so readers don't split a comma-separated string.
    dhcp_dns_servers = {
      type         = "json"
      label        = "DHCP DNS servers"
      description  = "JSON list of IP addresses the VLAN's DHCP clients get as DNS servers"
      object_types = ["ipam.vlan"]
    }
    dhcp_lease_time = {
      type         = "integer"
      label        = "DHCP lease time (s)"
      description  = "DHCP lease time for the VLAN, in seconds"
      object_types = ["ipam.vlan"]
    }
    dhcp_router = {
      type         = "text"
      label        = "DHCP router"
      description  = "Default gateway IP address the VLAN's DHCP clients get"
      object_types = ["ipam.vlan"]
    }
    moves_to = {
      type         = "text"
      label        = "Moves to"
      description  = "Planned address or prefix after the phase 8 move to the house (empty if it stays)"
      object_types = ["dcim.device", "ipam.ipaddress", "ipam.prefix"]
    }
  }
}

resource "netbox_custom_field" "inventory" {
  for_each = local.inventory_custom_fields

  lifecycle {
    prevent_destroy = true
  }

  name         = each.key
  type         = each.value.type
  label        = each.value.label
  description  = each.value.description
  object_types = each.value.object_types
  default      = try(each.value.default_value, null)
  group_name   = "Inventory"
}

# The role of mini's LoadBalancer pool prefix (a prefix outside the VLAN tree).
# The built-in IP role `vip` already exists as a choice, so none is made for the
# VIP addresses.
resource "netbox_ipam_role" "loadbalancer" {
  name = "loadbalancer"
  slug = "loadbalancer"
}
