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
