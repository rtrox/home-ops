# The tags the tooling puts on NetBox objects. Names and slugs match what
# ansible/netbox/sync.yaml and import_macs.py already create (slug = name), so
# the first plan adopts them through imports.tf rather than creating duplicates.
# Colour and description are the ones those scripts set (the two new tags and
# mac-import's colour are this stack's choice); a difference is corrected on
# apply.
locals {
  tags = {
    "managed-by-terraform" = { description = "Created and owned by a Terraform stack; edit the code, not the object", color = "7e57c2" }
    "ansible-managed"      = { description = "Configured by Ansible; selects the host for plays", color = "4caf50" }
    "inventory-sync"       = { description = "Synced from inventory/*.yaml; never edit by hand", color = "9e9e9e" }
    "mac-import"           = { description = "MAC imported from a router lease export", color = "9e9e9e" }
    "gateway"              = { description = "A VLAN's router address", color = "2196f3" }
    "dhcp"                 = { description = "A DHCP pool", color = "ff9800" }
    "dhcp-reservation"     = { description = "On an IP address: Kea gives this address a DHCP reservation (core static hosts never carry it)", color = "ffc107" }
    "discovered"           = { description = "A draft made by task netbox:discover: check it, set name, role and type, then remove this tag and set the status active", color = "00bcd4" }
    "network-collector"    = { description = "Selects the devices task netbox:network reads (with swos or routeros); its token changes only devices with this tag", color = "3f51b5" }
    "swos"                 = { description = "Read by the network collector over SNMP (with network-collector)", color = "3f51b5" }
    "routeros"             = { description = "Read by the network collector over the RouterOS REST API (with network-collector)", color = "3f51b5" }
    "discovered-cable"     = { description = "A cable the network collector made: it may update or remove it; cables without this tag are the owner's", color = "00bcd4" }
    "discovery-ignore"     = { description = "Junk seen on the network: discovery never recreates it or touches it (never deleted)", color = "607d8b" }
  }
}

resource "netbox_tag" "tags" {
  for_each = local.tags

  lifecycle {
    prevent_destroy = true
  }

  name        = each.key
  slug        = each.key
  description = each.value.description
  color_hex   = each.value.color
}
