# The Proxmox VMs in NetBox (#2917): whatever makes a machine also registers
# it, so each VM this stack creates gets its NetBox VM, interface, MAC, IP and
# primary IP here, and a destroy removes them. Same pattern as the ZTNet
# droplet (network stack, ztnet_netbox.tf). Templates are not machines and get
# no entry. `task netbox:sync` no longer creates VMs.
#
# Data flows one way, Proxmox -> NetBox: the NetBox resources read the Proxmox
# VMs' shape and MAC, and nothing from NetBox reaches a proxmox_* resource, so
# no NetBox change can make a VM (the runner's above all) show a diff. The
# scaffolding (cluster pve, site, roles, the pve device) is looked up and never
# created: `task netbox:sync` and the owner make it. The token (proxmox-stack,
# netbox stack users.tf) can write only VMs, VM interfaces, MACs and IPs in
# cluster pve with a role from the inventory's `vms` groups.
locals {
  netbox_cluster = "pve"
  # The Proxmox node the VMs run on, as NetBox names its device.
  netbox_pve_device = "${local.pve_node}.rtrox.io"
  # The interface name task netbox:sync gave these VMs (it is NetBox's label;
  # the guest may call it something else).
  netbox_vm_interface = "eth0"

  # One entry per VM, keyed like local.vms (devvm has its own resource). Shape
  # and MAC are read from the Proxmox resources, never the other way round.
  netbox_vms = merge(
    {
      for k, vm in local.vms : k => {
        fqdn   = vm.fqdn
        vcpus  = proxmox_virtual_environment_vm.vm[k].cpu[0].cores
        memory = proxmox_virtual_environment_vm.vm[k].memory[0].dedicated
        disk   = proxmox_virtual_environment_vm.vm[k].disk[0].size
        mac    = proxmox_virtual_environment_vm.vm[k].network_device[0].mac_address
      }
    },
    {
      devvm = {
        fqdn   = "devvm.rtrox.io"
        vcpus  = proxmox_virtual_environment_vm.devvm.cpu[0].cores
        memory = proxmox_virtual_environment_vm.devvm.memory[0].dedicated
        disk   = proxmox_virtual_environment_vm.devvm.disk[0].size
        mac    = proxmox_virtual_environment_vm.devvm.network_device[0].mac_address
      }
    },
  )

  # Each VM's inventory entry: site, VLAN, address, dns_name, purpose.
  netbox_vm_host = { for k, v in local.netbox_vms : k => local.inventory_vm_hosts[v.fqdn] }

  # The role, as task netbox:sync derived it: the inventory group that lists
  # the host itself, other than the groups that say nothing about what a host
  # is (inventory_to_netbox.py META_GROUPS). Exactly one is expected (checked
  # on the VM below); `vms` children such as `runners` are top-level groups.
  netbox_meta_groups = ["all", "pis", "offline", "vms"]
  netbox_vm_roles = {
    for k, v in local.netbox_vms : k => [
      for g, body in local.inventory_groups : g
      if !contains(local.netbox_meta_groups, g) && contains(try(keys(body.hosts), []), v.fqdn)
    ]
  }

  # The VMs' current tags in NetBox. Terraform owns only managed-by-terraform:
  # the others (the owner's `ansible-managed`) are kept as they are, and the
  # sync's old `inventory-sync` is dropped, since the sync no longer owns them.
  # A tag change made between a plan and its apply is lost; re-add it.
  netbox_vm_current_tags = {
    for vm in data.netbox_virtual_machines.pve.virtual_machines : vm.name => vm.tags
  }
  netbox_vm_tags = {
    for k, v in local.netbox_vms : k => sort(setunion(
      ["managed-by-terraform"],
      setsubtract(try(local.netbox_vm_current_tags[v.fqdn], []), ["inventory-sync"]),
    ))
  }
}

data "netbox_cluster" "pve" {
  name = local.netbox_cluster
}

data "netbox_device" "pve" {
  name = local.netbox_pve_device
}

data "netbox_site" "vm" {
  for_each = toset([for h in values(local.netbox_vm_host) : h.site])

  slug = each.key
}

data "netbox_device_role" "vm" {
  for_each = toset(flatten(values(local.netbox_vm_roles)))

  slug = each.key
}

# Read for the tags only (above).
data "netbox_virtual_machines" "pve" {
  filters = [{ name = "cluster_id", value = tostring(data.netbox_cluster.pve.id) }]
}

resource "netbox_virtual_machine" "vm" {
  for_each = local.netbox_vms

  name        = each.value.fqdn
  cluster_id  = data.netbox_cluster.pve.id
  site_id     = data.netbox_site.vm[local.netbox_vm_host[each.key].site].id
  device_id   = data.netbox_device.pve.id
  role_id     = data.netbox_device_role.vm[one(local.netbox_vm_roles[each.key])].id
  status      = "active" # at creation only; then the owner's (ignore_changes)
  description = try(local.netbox_vm_host[each.key].purpose, null)
  tags        = local.netbox_vm_tags[each.key]

  vcpus     = each.value.vcpus
  memory_mb = each.value.memory # MiB in Proxmox; the fact play compares it with the guest's MiB
  # Proxmox sizes disks in GiB, NetBox in MB. The repo's NetBox sets no
  # DISK_BASE_UNIT (default 1000), so times 1000 shows 64 GB as 64 GB, as the
  # network stack does for the droplet.
  disk_size_mb = each.value.disk * 1000

  lifecycle {
    # The fact play (docs/NETBOX.md) owns the platform and the custom fields
    # os_version, kernel and facts_updated; this stack never sets them.
    # The owner owns the status (created `active`), the local config context
    # and comments. The other optional fields this stack doesn't set (tenant,
    # config template, VM type, owner, serial) have no default in the
    # provider, so an owner's value would show as a change back to null:
    # ignored too, the stack never sets them.
    ignore_changes = [
      custom_fields, platform_id,
      status, local_context_data, comments,
      tenant_id, config_template_id, virtual_machine_type_id, owner_id, serial,
    ]

    precondition {
      condition     = length(local.netbox_vm_roles[each.key]) == 1
      error_message = "${each.value.fqdn} must be listed in exactly one inventory group other than ${join(", ", local.netbox_meta_groups)} (its NetBox role)."
    }
    # The role must be one of the `vms` child groups: those are the roles the
    # proxmox-stack token may write (netbox stack, pve_vm_roles).
    precondition {
      condition = alltrue([
        for r in local.netbox_vm_roles[each.key] : contains(try(keys(local.inventory_groups.vms.children), []), r)
      ])
      error_message = "${each.value.fqdn}'s role (${join(", ", local.netbox_vm_roles[each.key])}) is not a child group of vms in inventory/hosts.yaml, so the proxmox-stack token can't write it."
    }
  }
}

resource "netbox_virtual_machine_interface" "vm" {
  for_each = local.netbox_vms

  name               = local.netbox_vm_interface
  virtual_machine_id = netbox_virtual_machine.vm[each.key].id
  tags               = ["managed-by-terraform"]
}

# The MAC Proxmox assigned (never in git; it lives in state and NetBox only).
resource "netbox_mac_address" "vm" {
  for_each = local.netbox_vms

  mac_address                  = each.value.mac
  virtual_machine_interface_id = netbox_virtual_machine_interface.vm[each.key].id
  tags                         = ["managed-by-terraform"]
}

# ...and the interface's primary MAC (a change to the VM interface, which the
# proxmox-stack token's vminterface permission covers).
resource "netbox_virtual_machine_interface_primary_mac_address" "vm" {
  for_each = local.netbox_vms

  virtual_machine_interface_id = netbox_virtual_machine_interface.vm[each.key].id
  mac_address_id               = netbox_mac_address.vm[each.key].id
}

# The inventory address with its VLAN's prefix length, as the sync wrote it.
# dns_name only where the inventory has one (knot-primary has none):
# inventory/netbox.yaml turns it into the host var Ansible compares.
resource "netbox_ip_address" "vm" {
  for_each = local.netbox_vms

  ip_address                   = "${local.netbox_vm_host[each.key].address}/${split("/", local.inventory_sites.sites[local.netbox_vm_host[each.key].site].vlans[local.netbox_vm_host[each.key].vlan].cidr)[1]}"
  status                       = "active"
  dns_name                     = try(local.netbox_vm_host[each.key].dns_name, null)
  description                  = try(local.netbox_vm_host[each.key].purpose, null)
  virtual_machine_interface_id = netbox_virtual_machine_interface.vm[each.key].id
  tags                         = ["managed-by-terraform"]
}

resource "netbox_primary_ip" "vm" {
  for_each = local.netbox_vms

  virtual_machine_id = netbox_virtual_machine.vm[each.key].id
  ip_address_id      = netbox_ip_address.vm[each.key].id
}
