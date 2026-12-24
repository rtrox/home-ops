# One NetBox user per writer, each in its own group with just the object
# permissions it needs (docs/NETBOX.md, "Who owns what"). None is a superuser
# or staff, and none can delete.
locals {
  writers = {
    netbox-export = {
      description   = "network/netbox-export: reads the inventory objects for the nightly break-glass bundle"
      write_enabled = false
    }
    ansible-facts = {
      description   = "The Ansible fact play: records facts and MACs on devices and VMs"
      write_enabled = true
    }
    kea = {
      description   = "The Kea role on ns3/ns4: reads DHCP reservations (read only)"
      write_enabled = false
    }
    kea-sync = {
      description   = "The Kea reservation sync on ns3/ns4 (its copy lives on the Pis): reads the tagged IPs, their interfaces, MACs, devices and VMs (read only)"
      write_enabled = false
    }
    netbox-discovery = {
      description   = "task netbox:discover: creates draft devices for unknown hosts and stamps last-seen (never deletes)"
      write_enabled = true
    }
    netbox-discovery-cluster = {
      description   = "network/netbox-discovery: the nightly CronJob; like netbox-discovery, but it can change only draft devices (role discovered, status planned), so it can't touch a promoted host"
      write_enabled = true
    }
    netbox-reserve = {
      description   = "task netbox:reserve: adds a Kea reservation IP in a device-class subnet, sets it as the device's primary IPv4 and deletes the device's stale dhcp-status IPs"
      write_enabled = true
    }
    netbox-network = {
      description   = "task netbox:network: the network collector records the MikroTik switches' and RouterOS devices' facts, ports, cables and where hosts sit (deletes only its own tagged cables)"
      write_enabled = true
    }
    ansible-inventory = {
      description   = "Ansible's inventory (netbox.netbox.nb_inventory): reads hosts, roles, IPs and config contexts (read only)"
      write_enabled = false
    }
    network-stack = {
      description   = "The network stack's apply (CI): writes the ZTNet droplet's VM, interface and IP in the cloud cluster only"
      write_enabled = true
    }
    network-stack-plan = {
      description   = "The network stack's CI plan: reads what the stack manages (read only)"
      write_enabled = false
    }
    proxmox-stack = {
      description   = "The proxmox stack's apply (CI or laptop): writes the Proxmox VMs, their interfaces, MACs and IPs in cluster pve only"
      write_enabled = true
    }
    proxmox-stack-plan = {
      description   = "The proxmox stack's CI plan: reads what the stack manages (read only)"
      write_enabled = false
    }
    mini-stack = {
      description   = "The clusters/mini stack's apply (CI or laptop): writes mini's node devices, their interfaces and IPs only"
      write_enabled = true
    }
    mini-stack-plan = {
      description   = "The clusters/mini stack's CI plan: reads what the stack manages (read only)"
      write_enabled = false
    }
    # One user for the truenas stack's plans and applies alike: the stack only
    # reads NetBox (the NAS's apps address), so it has no write user.
    truenas-stack = {
      description   = "The truenas stack's plans and applies (CI or laptop): reads the NAS's device and IP addresses (read only)"
      write_enabled = false
    }
  }

  # The 15 object types the export reads (cluster-apps/mini/network/netbox-export).
  export_types = [
    "dcim.site", "dcim.region", "ipam.vlan", "ipam.vlangroup", "ipam.prefix",
    "ipam.iprange", "ipam.ipaddress", "dcim.device", "dcim.devicerole",
    "dcim.interface", "dcim.macaddress", "virtualization.virtualmachine",
    "virtualization.vminterface", "virtualization.cluster", "extras.tag",
  ]

  # What the fact play and a CI plan read: the dcim, ipam and virtualization
  # models an inventory is made of, and tags. (Not users, tokens, config
  # contexts or other extras.)
  inventory_read_types = [
    "dcim.site", "dcim.region", "dcim.sitegroup", "dcim.location",
    "dcim.manufacturer", "dcim.devicetype", "dcim.devicerole", "dcim.platform",
    "dcim.device", "dcim.interface", "dcim.macaddress",
    "ipam.rir", "ipam.aggregate", "ipam.vrf", "ipam.vlan", "ipam.vlangroup",
    "ipam.prefix", "ipam.iprange", "ipam.ipaddress",
    "virtualization.clustertype", "virtualization.cluster",
    "virtualization.virtualmachine", "virtualization.vminterface",
    "extras.tag",
  ]

  # What the Kea role reads to render reservations: IPs tagged
  # `dhcp-reservation`, their interfaces' MACs, and the prefixes and ranges
  # around them.
  kea_read_types = [
    "dcim.site", "dcim.device", "dcim.interface", "dcim.macaddress",
    "ipam.vlan", "ipam.prefix", "ipam.iprange", "ipam.ipaddress",
    "virtualization.virtualmachine", "virtualization.vminterface",
    "extras.tag",
  ]

  # What the reservation sync reads on the Pis (kea-reservation-sync: the
  # tagged IPs, their interfaces and MACs, the parent devices and VMs, whose
  # tags and role the host-level guard checks), no more: no prefixes, ranges,
  # VLANs or sites, which the apply's token also reads. extras.tag for the
  # `tag=` filter.
  kea_sync_read_types = [
    "ipam.ipaddress", "dcim.interface", "dcim.macaddress", "dcim.device",
    "virtualization.virtualmachine", "virtualization.vminterface", "extras.tag",
  ]

  # The subnets flagged `kea_reservations: true` in sites.yaml (every site): the
  # only addresses task netbox:reserve may create, change or retire.
  reserve_subnets = flatten([
    for site in values(yamldecode(file("${path.module}/../../../inventory/sites.yaml")).sites) : [
      for v in values(try(site.vlans, {})) : [
        for s in values(try(v.subnets, {})) : s.cidr if try(s.kea_reservations, false)
      ]
    ]
  ])
  # A constraint given as a list is an OR of its dicts. `net_host_contained`
  # matches the address's host part, whatever its prefix length (the same
  # lookup as the ip-addresses `parent` filter).
  # Only on an interface of an active `unmanaged` device (a core host is
  # ansible-managed or has another role, and its IPs never match).
  reserve_ip_constraint = jsonencode([
    for c in local.reserve_subnets : {
      address__net_host_contained   = c
      interface__device__status     = "active"
      interface__device__role__slug = "unmanaged"
    }
  ])
  # The device change: active `unmanaged` devices whose primary IPv4 is empty,
  # a `dhcp` lease, or already in a reservation subnet. A core host has a static
  # primary IP outside those, so it can't be changed. NetBox re-checks the saved
  # object, so the new primary (in a flagged subnet) passes.
  reserve_device_constraint = jsonencode(concat(
    [
      { status = "active", role__slug = "unmanaged", primary_ip4__isnull = true },
      { status = "active", role__slug = "unmanaged", primary_ip4__status = "dhcp" },
    ],
    [for c in local.reserve_subnets : { status = "active", role__slug = "unmanaged", primary_ip4__address__net_host_contained = c }]
  ))

  # What the network collector reads: the inventory models, plus cables and the
  # custom-field definitions (to skip a field that doesn't exist).
  network_read_types = concat(local.inventory_read_types, ["dcim.cable", "extras.customfield"])

  # Roles a collected device may carry. The device change below is constrained to
  # them, so a change that moves a collected device into a role an Ansible play
  # targets (dns, proxmox, truenas, ...) is refused with a 403 and rolled back.
  # Add the owner's network role here when one exists.
  network_device_roles = ["unmanaged", "discovered"]

  # What the network stack's provider reads for its 4 resources and 4 data
  # sources (site, cluster, device role, the apartment's ULA prefix; the VM, its
  # interface, IP and primary IP), no more: the cluster's type, the VM's
  # platform (the fact play sets it) and tenant, and tags.
  network_stack_read_types = [
    "dcim.site", "virtualization.cluster", "virtualization.clustertype",
    "dcim.devicerole", "dcim.platform", "virtualization.virtualmachine",
    "virtualization.vminterface", "ipam.ipaddress", "extras.tag", "tenancy.tenant",
    # The apartment's IPv6 ULA prefix (NetBox only, not in the public repo): the
    # network stack derives the router's ULA addresses from it (#2555).
    "ipam.prefix",
    # Definitions only, never values: the provider lists them to type the VM's
    # custom fields on every update once the fact play has written any.
    "extras.customfield",
  ]

  # The one VM the network stack's token may write (the ZTNet droplet).
  cloud_vm_name = "ztnet.rtrox.io"

  # What the proxmox stack's provider reads for its 5 resources and 5 data
  # sources (cluster, pve device, sites, device roles, the cluster's VMs; the
  # VMs, their interfaces, MACs, IPs and primary IPs), no more: the cluster's
  # type, the VM's platform (the fact play sets it) and tenant, and tags.
  proxmox_stack_read_types = [
    "dcim.site", "virtualization.cluster", "virtualization.clustertype",
    "dcim.devicerole", "dcim.platform", "virtualization.virtualmachine",
    "virtualization.vminterface", "ipam.ipaddress", "extras.tag", "tenancy.tenant",
    # The Proxmox node the VMs run on (the VM's device).
    "dcim.device",
    # The VMs' MACs (netbox_mac_address).
    "dcim.macaddress",
    # Definitions only, never values: the provider lists them to type the VM's
    # custom fields on every update once the fact play has written any.
    "extras.customfield",
  ]

  # The cluster the proxmox stack's token may write VMs into, and the roles
  # those VMs may have: the inventory's `vms` child groups (runners,
  # dns_primary, devvms), which are the roles the stack gives them (the group
  # that lists the host). A role is a host's Ansible group, so the token can't
  # move a VM into another play's group. A VM in a new group needs this stack
  # applied first (and the role itself from `task netbox:sync`).
  pve_cluster_name = "pve"
  pve_vm_roles = sort(try(keys(
    yamldecode(file("${path.module}/../../../inventory/hosts.yaml")).all.children.vms.children
  ), []))

  # What the clusters/mini stack's provider reads for its 4 resources and 5
  # data sources (the device role and type, the nodes' devices, the prefixes;
  # the devices, their interfaces, IPs and primary IPs), no more: the device's
  # site, platform (the fact play sets it) and tenant, and tags. The prefixes
  # (#2920 phase C4) are the mini-nodes prefix and its VLAN's, for the site
  # and the IPs' prefix length.
  mini_stack_read_types = [
    "dcim.site", "dcim.devicerole", "dcim.devicetype", "dcim.manufacturer",
    "dcim.platform", "dcim.device", "dcim.interface", "ipam.ipaddress",
    "ipam.prefix", "extras.tag", "tenancy.tenant",
    # Definitions only, never values: the provider lists them to type the
    # device's custom fields on every update (discovery writes one).
    "extras.customfield",
  ]

  # The one device the truenas stack reads (its netbox.tf: the device and the
  # IP addresses on it, for the NAS's apps address). Keep the two in step.
  truenas_nas_device = "nas.rtrox.io"

  # The devices the clusters/mini stack's token may write: mini's nodes, the
  # inventory hosts in the mini-nodes subnet. That stack reads its nodes from
  # clusters/mini/talos/topf.yaml since #2920 phase C4 (the same three names);
  # this list moves off the frozen YAML in this stack's own C4 change. A new
  # node needs this stack applied first, or its apply gets a 403.
  mini_node_names = sort([
    for name, h in merge([
      for g in values(yamldecode(file("${path.module}/../../../inventory/hosts.yaml")).all.children) :
      g.hosts if try(g.hosts, null) != null
    ]...) : name if try(h.subnet, null) == "mini-nodes"
  ])

  # permission key -> writer, actions and object types. The fact play gets no
  # change or add on ipam: an address is the owner's (or Terraform's) to edit.
  permissions = {
    netbox-export-view = {
      writer  = "netbox-export"
      actions = ["view"]
      types   = local.export_types
    }
    ansible-facts-view = {
      writer  = "ansible-facts"
      actions = ["view"]
      types   = local.inventory_read_types
    }
    ansible-facts-change = {
      writer  = "ansible-facts"
      actions = ["change"]
      types   = ["dcim.device", "virtualization.virtualmachine", "dcim.interface"]
    }
    # The platform, manufacturer and device type are add-only: the play
    # replaces the seed's generic device type with the real model and sets the
    # platform (changing the device itself is the change permission above).
    ansible-facts-add = {
      writer  = "ansible-facts"
      actions = ["add"]
      types   = ["dcim.platform", "dcim.manufacturer", "dcim.devicetype"]
    }
    # dcim.macaddress also covers VM interfaces, whose MACs are
    # Terraform-owned (docs/NETBOX.md), so the add is constrained to MACs
    # assigned to a dcim interface.
    ansible-facts-add-mac = {
      writer  = "ansible-facts"
      actions = ["add"]
      types   = ["dcim.macaddress"]
      constraints = jsonencode({
        assigned_object_type__app_label = "dcim"
        assigned_object_type__model     = "interface"
      })
    }
    netbox-discovery-view = {
      writer  = "netbox-discovery"
      actions = ["view"]
      types   = local.inventory_read_types
    }
    # Drafts only. Every add is constrained to a draft (role `discovered`), so
    # the token can't add an address to a real host's interface (and make it
    # primary), create an active or ansible-managed device, or add a Kea
    # reservation. Constraints are Django ORM filters on the new object; the
    # draft's device is created first, and each IP and MAC is created already
    # assigned to the draft's interface, in the same request, so the filter
    # matches. `interface` is the related_query_name of the GenericRelation on
    # dcim.Interface (for ip_addresses and mac_addresses).
    netbox-discovery-add-device = {
      writer      = "netbox-discovery"
      actions     = ["add"]
      types       = ["dcim.device"]
      constraints = jsonencode({ status = "planned", role__slug = "discovered" })
    }
    netbox-discovery-add-interface = {
      writer      = "netbox-discovery"
      actions     = ["add"]
      types       = ["dcim.interface"]
      constraints = jsonencode({ device__role__slug = "discovered" })
    }
    netbox-discovery-add-ip = {
      writer      = "netbox-discovery"
      actions     = ["add"]
      types       = ["ipam.ipaddress"]
      constraints = jsonencode({ interface__device__role__slug = "discovered" })
    }
    netbox-discovery-add-mac = {
      writer      = "netbox-discovery"
      actions     = ["add"]
      types       = ["dcim.macaddress"]
      constraints = jsonencode({ interface__device__role__slug = "discovered" })
    }
    # Change: a draft interface's primary MAC (constrained), and the last-seen
    # stamp on any device, promoted ones included, so the device change is
    # unconstrained: the same power the fact play's token has (it can change a
    # device's role, tags, status or primary IP). No change on VMs (Terraform's
    # and the fact play's), none on ipam, no delete anywhere.
    netbox-discovery-change-interface = {
      writer      = "netbox-discovery"
      actions     = ["change"]
      types       = ["dcim.interface"]
      constraints = jsonencode({ device__role__slug = "discovered" })
    }
    netbox-discovery-change-device = {
      writer  = "netbox-discovery"
      actions = ["change"]
      types   = ["dcim.device"]
    }
    # The cluster's copy of netbox-discovery (the cluster can read its token):
    # the same, except that a device can be changed only while it is a draft.
    # NetBox re-checks the constraints after the save (netbox/api/viewsets/
    # __init__.py perform_update -> mixins.py _validate_objects), so a change
    # that moves a draft out of the constraint (status -> active, another
    # role) is refused with a 403 and rolled back.
    netbox-discovery-cluster-view = {
      writer  = "netbox-discovery-cluster"
      actions = ["view"]
      types   = local.inventory_read_types
    }
    netbox-discovery-cluster-add-device = {
      writer      = "netbox-discovery-cluster"
      actions     = ["add"]
      types       = ["dcim.device"]
      constraints = jsonencode({ status = "planned", role__slug = "discovered" })
    }
    netbox-discovery-cluster-add-interface = {
      writer      = "netbox-discovery-cluster"
      actions     = ["add"]
      types       = ["dcim.interface"]
      constraints = jsonencode({ device__role__slug = "discovered" })
    }
    netbox-discovery-cluster-add-ip = {
      writer      = "netbox-discovery-cluster"
      actions     = ["add"]
      types       = ["ipam.ipaddress"]
      constraints = jsonencode({ interface__device__role__slug = "discovered" })
    }
    netbox-discovery-cluster-add-mac = {
      writer      = "netbox-discovery-cluster"
      actions     = ["add"]
      types       = ["dcim.macaddress"]
      constraints = jsonencode({ interface__device__role__slug = "discovered" })
    }
    netbox-discovery-cluster-change-interface = {
      writer      = "netbox-discovery-cluster"
      actions     = ["change"]
      types       = ["dcim.interface"]
      constraints = jsonencode({ device__role__slug = "discovered" })
    }
    netbox-discovery-cluster-change-device = {
      writer      = "netbox-discovery-cluster"
      actions     = ["change"]
      types       = ["dcim.device"]
      constraints = jsonencode({ status = "planned", role__slug = "discovered" })
    }
    # The network collector (docs/NETBOX.md, "Network collector"). It must not
    # steer the Ansible inventory (inventory/netbox.yaml reads a device's status,
    # role, tags, primary IP and config context), so nothing here is unconstrained
    # on dcim.device: the change reaches only devices that carry the collector's
    # tag AND a role from network_device_roles. A tagged device could still be
    # given `ansible-managed`, another status or primary IP, but only in those
    # roles, and no play targets them (the inventory builds a group per role slug).
    netbox-network-view = {
      writer  = "netbox-network"
      actions = ["view"]
      types   = local.network_read_types
    }
    # task netbox:reserve (ansible/netbox/reserve.py). View: the device's
    # interfaces and primary MAC, tags and prefixes. IP addresses: add and
    # change only inside the reservation subnets (NetBox checks the new object
    # on add and the saved one on change), and delete only there (with the
    # tag) or a `dhcp` status IP (an old router lease, anywhere; no core host's
    # IP has that status), so the token can't touch a static host's address.
    # Retiring an old reservation (REPLACE=true) is the delete in the subnets.
    netbox-reserve-view = {
      writer  = "netbox-reserve"
      actions = ["view"]
      types = [
        "dcim.device", "dcim.interface", "dcim.macaddress", "extras.tag", "ipam.ipaddress", "ipam.prefix",
        "virtualization.virtualmachine",
      ]
    }
    netbox-reserve-ip = {
      writer      = "netbox-reserve"
      actions     = ["add", "change"]
      types       = ["ipam.ipaddress"]
      constraints = local.reserve_ip_constraint
    }
    netbox-reserve-delete-reservation = {
      writer  = "netbox-reserve"
      actions = ["delete"]
      types   = ["ipam.ipaddress"]
      constraints = jsonencode([for c in local.reserve_subnets : {
        address__net_host_contained = c
        tags__slug                  = "dhcp-reservation"
      }])
    }
    netbox-reserve-delete-dhcp = {
      writer      = "netbox-reserve"
      actions     = ["delete"]
      types       = ["ipam.ipaddress"]
      constraints = jsonencode({ status = "dhcp" })
    }
    # The primary IPv4 is a change to the device. NetBox object permissions
    # can't restrict which fields change, so this token can change any field of
    # the devices the constraint admits (see reserve_device_constraint), not
    # only primary_ip4; the script itself refuses planned, ansible-managed and
    # guarded hosts.
    netbox-reserve-change-device = {
      writer      = "netbox-reserve"
      actions     = ["change"]
      types       = ["dcim.device"]
      constraints = local.reserve_device_constraint
    }
    netbox-network-change-device = {
      writer      = "netbox-network"
      actions     = ["change"]
      types       = ["dcim.device"]
      constraints = jsonencode({ tags__slug = "network-collector", role__slug__in = local.network_device_roles })
    }
    # Lookup rows for a platform, the MikroTik manufacturer and a device type the
    # first time a model is seen: add only (as the fact play's).
    netbox-network-add-lookups = {
      writer  = "netbox-network"
      actions = ["add"]
      types   = ["dcim.platform", "dcim.manufacturer", "dcim.devicetype"]
    }
    # Interfaces: only those of the collected devices (tag and role as above). An
    # unconstrained interface change could null a host's primary MAC (a Kea
    # reservation reads it) or rename, disable or re-VLAN a core host's port. The
    # collector records where a host sits on the switch's own port instead
    # (`seen_interfaces`, a multiobject field pointing at the host's interfaces),
    # so it never writes a host's interface.
    netbox-network-add-interface = {
      writer      = "netbox-network"
      actions     = ["add"]
      types       = ["dcim.interface"]
      constraints = jsonencode({ device__tags__slug = "network-collector", device__role__slug__in = local.network_device_roles })
    }
    netbox-network-change-interface = {
      writer      = "netbox-network"
      actions     = ["change"]
      types       = ["dcim.interface"]
      constraints = jsonencode({ device__tags__slug = "network-collector", device__role__slug__in = local.network_device_roles })
    }
    # Only cables it tagged itself: the owner's cables can't be changed or
    # deleted. NetBox re-checks the saved object (see netbox-discovery-cluster),
    # so removing the tag is refused too.
    netbox-network-cable = {
      writer      = "netbox-network"
      actions     = ["add", "change", "delete"]
      types       = ["dcim.cable"]
      constraints = jsonencode({ tags__slug = "discovered-cable" })
    }
    # The network stack (terraform/stacks/network, ztnet_netbox.tf): the one VM,
    # its interface and its IP, nothing else. The primary IP is a change to the
    # VM, so the VM change covers it. NetBox applies a constraint to the new
    # object on add and to the saved one on change (perform_create and
    # perform_update call _validate_objects, netbox/api/viewsets/mixins.py,
    # v4.7.7), so the token can't create a VM in another cluster, role or name,
    # or move this one out. One permission per type, since a constraint applies
    # to the model it is written for. The interface and IP constraints chain
    # through the VM's name and cluster. `vminterface` is the related_query_name
    # of VMInterface.ip_addresses (virtualization/models/virtualmachines.py,
    # v4.7.7). The IP is created already assigned, in the same request, so the
    # filter matches; an unassigned address can't be created by this token.
    network-stack-view = {
      writer  = "network-stack"
      actions = ["view"]
      types   = local.network_stack_read_types
    }
    network-stack-plan-view = {
      writer  = "network-stack-plan"
      actions = ["view"]
      types   = local.network_stack_read_types
    }
    network-stack-vm = {
      writer  = "network-stack"
      actions = ["add", "change", "delete"]
      types   = ["virtualization.virtualmachine"]
      constraints = jsonencode({
        cluster__name = local.cloud_cluster_name
        role__slug    = "ztnet"
        name          = local.cloud_vm_name
      })
    }
    network-stack-vminterface = {
      writer  = "network-stack"
      actions = ["add", "change", "delete"]
      types   = ["virtualization.vminterface"]
      constraints = jsonencode({
        virtual_machine__cluster__name = local.cloud_cluster_name
        virtual_machine__name          = local.cloud_vm_name
      })
    }
    network-stack-ip = {
      writer  = "network-stack"
      actions = ["add", "change", "delete"]
      types   = ["ipam.ipaddress"]
      constraints = jsonencode({
        vminterface__virtual_machine__cluster__name = local.cloud_cluster_name
        vminterface__virtual_machine__name          = local.cloud_vm_name
      })
    }
    # The proxmox stack (terraform/stacks/proxmox, netbox.tf): the VMs it
    # creates, in cluster pve and a role from pve_vm_roles, with their
    # interfaces, MACs and IPs (add, change and delete: a destroy removes the
    # NetBox entry too). Constrained the same way as network-stack (NetBox
    # checks the new object on add and the saved one on change), chained
    # through the VM. The primary IP is a change to the VM, the primary MAC a
    # change to the VM interface. The IP and the MAC
    # are created already assigned to the VM's interface, in the same request,
    # so the filter matches; `vminterface` is the related_query_name of
    # VMInterface.ip_addresses and .mac_addresses (NetBox v4.7.7
    # virtualization/models/virtualmachines.py).
    proxmox-stack-view = {
      writer  = "proxmox-stack"
      actions = ["view"]
      types   = local.proxmox_stack_read_types
    }
    proxmox-stack-plan-view = {
      writer  = "proxmox-stack-plan"
      actions = ["view"]
      types   = local.proxmox_stack_read_types
    }
    proxmox-stack-vm = {
      writer  = "proxmox-stack"
      actions = ["add", "change", "delete"]
      types   = ["virtualization.virtualmachine"]
      constraints = jsonencode({
        cluster__name  = local.pve_cluster_name
        role__slug__in = local.pve_vm_roles
      })
    }
    proxmox-stack-vminterface = {
      writer  = "proxmox-stack"
      actions = ["add", "change", "delete"]
      types   = ["virtualization.vminterface"]
      constraints = jsonencode({
        virtual_machine__cluster__name  = local.pve_cluster_name
        virtual_machine__role__slug__in = local.pve_vm_roles
      })
    }
    proxmox-stack-ip = {
      writer  = "proxmox-stack"
      actions = ["add", "change", "delete"]
      types   = ["ipam.ipaddress"]
      constraints = jsonencode({
        vminterface__virtual_machine__cluster__name  = local.pve_cluster_name
        vminterface__virtual_machine__role__slug__in = local.pve_vm_roles
      })
    }
    proxmox-stack-mac = {
      writer  = "proxmox-stack"
      actions = ["add", "change", "delete"]
      types   = ["dcim.macaddress"]
      constraints = jsonencode({
        vminterface__virtual_machine__cluster__name  = local.pve_cluster_name
        vminterface__virtual_machine__role__slug__in = local.pve_vm_roles
      })
    }
    # The clusters/mini stack (terraform/stacks/clusters/mini, netbox.tf):
    # mini's node devices by name, their interfaces and the IPs on those
    # interfaces (add, change and delete: a destroy removes the NetBox entry
    # too). Constrained the same way as proxmox-stack (NetBox checks the new
    # object on add and the saved one on change), chained through the device's
    # name. The primary IP is a change to the device. The IP is created
    # already assigned to the interface, in the same request, so the filter
    # matches; `interface` is the related_query_name of Interface.ip_addresses
    # (NetBox v4.7.7 dcim/models/device_components.py). No MACs: the stack
    # doesn't manage them.
    mini-stack-view = {
      writer  = "mini-stack"
      actions = ["view"]
      types   = local.mini_stack_read_types
    }
    mini-stack-plan-view = {
      writer  = "mini-stack-plan"
      actions = ["view"]
      types   = local.mini_stack_read_types
    }
    mini-stack-device = {
      writer      = "mini-stack"
      actions     = ["add", "change", "delete"]
      types       = ["dcim.device"]
      constraints = jsonencode({ name__in = local.mini_node_names })
    }
    mini-stack-interface = {
      writer      = "mini-stack"
      actions     = ["add", "change", "delete"]
      types       = ["dcim.interface"]
      constraints = jsonencode({ device__name__in = local.mini_node_names })
    }
    mini-stack-ip = {
      writer      = "mini-stack"
      actions     = ["add", "change", "delete"]
      types       = ["ipam.ipaddress"]
      constraints = jsonencode({ interface__device__name__in = local.mini_node_names })
    }
    # The truenas stack (terraform/stacks/truenas, netbox.tf): view only, and
    # only on the NAS's device and the IPs on its interfaces, the two lists its
    # data sources read (by the device's name, then by its id). One
    # permission per type, since a constraint applies to the model it is
    # written for; `interface` is the related_query_name of
    # Interface.ip_addresses (as mini-stack-ip).
    truenas-stack-device = {
      writer      = "truenas-stack"
      actions     = ["view"]
      types       = ["dcim.device"]
      constraints = jsonencode({ name = local.truenas_nas_device })
    }
    truenas-stack-ip = {
      writer      = "truenas-stack"
      actions     = ["view"]
      types       = ["ipam.ipaddress"]
      constraints = jsonencode({ interface__device__name = local.truenas_nas_device })
    }
    kea-view = {
      writer  = "kea"
      actions = ["view"]
      types   = local.kea_read_types
    }
    kea-sync-view = {
      writer  = "kea-sync"
      actions = ["view"]
      types   = local.kea_sync_read_types
    }
    # The inventory plugin also reads config contexts (host vars such as
    # keepalived_state), the objects a context can be scoped to, and the
    # extra endpoints it queries (rack roles, virtual chassis, cluster
    # groups, services).
    ansible-inventory-view = {
      writer  = "ansible-inventory"
      actions = ["view"]
      types = concat(local.inventory_read_types, [
        "extras.configcontext", "dcim.rack", "dcim.rackrole", "dcim.virtualchassis",
        "tenancy.tenant", "tenancy.tenantgroup", "virtualization.clustergroup", "ipam.service",
      ])
    }
  }
}

resource "netbox_group" "writer" {
  for_each = local.writers

  name        = each.key
  description = each.value.description
}

# NetBox requires a password. Nothing uses it: the account exists for its API
# token, and the password lives only in this (encrypted) state.
resource "random_password" "writer" {
  for_each = local.writers

  length      = 64
  special     = false
  min_numeric = 1
  min_upper   = 1
  min_lower   = 1
}

resource "netbox_user" "writer" {
  for_each = local.writers

  username   = each.key
  password   = random_password.writer[each.key].result
  is_active  = true
  group_ids  = [netbox_group.writer[each.key].id]
  first_name = each.key
}

resource "netbox_permission" "writer" {
  for_each = local.permissions

  name         = each.key
  description  = "Least privilege for ${each.value.writer} (managed by the netbox stack)"
  enabled      = true
  actions      = each.value.actions
  object_types = each.value.types
  group_ids    = [netbox_group.writer[each.value.writer].id]
  constraints  = try(each.value.constraints, null)

  lifecycle {
    precondition {
      condition     = try(each.value.constraints, null) == null || !contains(["[]", "{}", "null"], each.value.constraints)
      error_message = "${each.key}: an empty constraint list is unrestricted in NetBox"
    }
    precondition {
      condition     = length(each.value.types) > 0 && length(each.value.actions) > 0
      error_message = "${each.key}: a permission must name its object types and actions"
    }
    precondition {
      condition     = !startswith(each.key, "netbox-reserve") || length(local.reserve_subnets) > 0
      error_message = "${each.key}: no subnet is flagged kea_reservations in sites.yaml, so its constraints would be empty"
    }
    precondition {
      condition     = !startswith(each.key, "proxmox-stack") || length(local.pve_vm_roles) > 0
      error_message = "${each.key}: inventory/hosts.yaml has no vms child groups, so the VM roles it may write would be empty"
    }
    precondition {
      condition     = !startswith(each.key, "mini-stack") || length(local.mini_node_names) > 0
      error_message = "${each.key}: inventory/hosts.yaml has no host in the mini-nodes subnet, so the device names it may write would be empty"
    }
  }
}

# v2 tokens (the default on NetBox 4.5+, "nbt_<key>.<secret>"); NetBox shows
# the secret only on creation, so it lives in this state and in Doppler.
# Rotate with `-replace` (README).
resource "netbox_token" "writer" {
  for_each = local.writers

  user_id       = netbox_user.writer[each.key].id
  description   = "${each.key} (managed by the netbox stack)"
  write_enabled = each.value.write_enabled
  version       = 2
}

locals {
  # The usable bearer string. If the API already returns the full
  # "nbt_<key>.<secret>", keep it; otherwise assemble it from the key.
  token_value = {
    for k, t in netbox_token.writer :
    k => startswith(t.token, "nbt_") ? t.token : "nbt_${t.key}.${t.token}"
  }
}

# Doppler homes. Each reader's ExternalSecret or task expects a plain string.
resource "doppler_secret" "export_token" {
  provider = doppler.k8s_at_home_min

  project = "k8s-at-home"
  config  = "min"
  name    = "NETBOX_EXPORT_TOKEN"
  value   = local.token_value["netbox-export"]
}

# In tf-at-home/prd, not ansible/prd: CI can read ansible/prd, and this token
# can change any device or VM (role, tags, status, primary IP), so it could
# steer which hosts Ansible targets. Only the laptop reads tf-at-home/prd.
# Default Doppler provider (the owner's token): tf-at-home has no write token.
resource "doppler_secret" "facts_token" {
  project = "tf-at-home"
  config  = "prd"
  name    = "NETBOX_FACTS_TOKEN"
  value   = local.token_value["ansible-facts"]
}

# In tf-at-home/prd for the laptop tasks (`task netbox:discover`): it creates
# draft devices.
resource "doppler_secret" "discovery_token" {
  project = "tf-at-home"
  config  = "prd"
  name    = "NETBOX_DISCOVERY_TOKEN"
  value   = local.token_value["netbox-discovery"]
}

# The drafts-only token (netbox-discovery-cluster) in k8s-at-home/min, for the
# nightly discovery CronJob (network/netbox-discovery). The cluster reads that
# config, so it gets the token that can change only drafts; the full token
# stays in tf-at-home/prd.
resource "doppler_secret" "discovery_token_min" {
  provider = doppler.k8s_at_home_min

  project = "k8s-at-home"
  config  = "min"
  name    = "NETBOX_DISCOVERY_TOKEN"
  value   = local.token_value["netbox-discovery-cluster"]
}

# In tf-at-home/prd for the laptop tasks (`task netbox:network`), like the fact
# play's token.
resource "doppler_secret" "network_token" {
  project = "tf-at-home"
  config  = "prd"
  name    = "NETBOX_NETWORK_TOKEN"
  value   = local.token_value["netbox-network"]
}

# In tf-at-home/prd for the laptop task `task netbox:reserve`, like the
# discovery token (it writes IPs and a device's primary IP).
resource "doppler_secret" "reserve_token" {
  project = "tf-at-home"
  config  = "prd"
  name    = "NETBOX_RESERVE_TOKEN"
  value   = local.token_value["netbox-reserve"]
}

resource "doppler_secret" "kea_token" {
  provider = doppler.ansible_prd

  project = "ansible"
  config  = "prd"
  name    = "NETBOX_KEA_TOKEN"
  value   = local.token_value["kea"]
}

# The reservation sync's own reader: the Kea role copies it to the Pis
# (root-only), so a Pi holds this narrower token, not NETBOX_KEA_TOKEN.
resource "doppler_secret" "kea_sync_token" {
  provider = doppler.ansible_prd

  project = "ansible"
  config  = "prd"
  name    = "NETBOX_KEA_SYNC_TOKEN"
  value   = local.token_value["kea-sync"]
}

resource "doppler_secret" "inventory_token" {
  provider = doppler.ansible_prd

  project = "ansible"
  config  = "prd"
  name    = "NETBOX_INVENTORY_TOKEN"
  value   = local.token_value["ansible-inventory"]
}

# The network stack's token under one key name in three configs, so the stack's
# `provider_keys = { netbox = "NETBOX_NETWORK_STACK_TOKEN" }` finds its own
# credential wherever it runs: write in prd (laptop) and ci-apply (apply job),
# view only in ci (PR plans and drift). Default Doppler provider (tf-at-home has no write token).
# (Not NETBOX_NETWORK_TOKEN: that is the network collector's.)
resource "doppler_secret" "network_stack_token_prd" {
  project = "tf-at-home"
  config  = "prd"
  name    = "NETBOX_NETWORK_STACK_TOKEN"
  value   = local.token_value["network-stack"]
}

resource "doppler_secret" "network_stack_token_apply" {
  project = "tf-at-home"
  config  = "ci-apply"
  name    = "NETBOX_NETWORK_STACK_TOKEN"
  value   = local.token_value["network-stack"]
}

resource "doppler_secret" "network_stack_token_plan" {
  project = "tf-at-home"
  config  = "ci"
  name    = "NETBOX_NETWORK_STACK_TOKEN"
  value   = local.token_value["network-stack-plan"]
}

# The proxmox stack's token, the same way: one key name in three configs, so
# its `provider_keys = { netbox = "NETBOX_PROXMOX_STACK_TOKEN" }` finds it
# wherever it runs: write in prd (laptop) and ci-apply (apply job), view only
# in ci (PR plans and drift).
resource "doppler_secret" "proxmox_stack_token_prd" {
  project = "tf-at-home"
  config  = "prd"
  name    = "NETBOX_PROXMOX_STACK_TOKEN"
  value   = local.token_value["proxmox-stack"]
}

resource "doppler_secret" "proxmox_stack_token_apply" {
  project = "tf-at-home"
  config  = "ci-apply"
  name    = "NETBOX_PROXMOX_STACK_TOKEN"
  value   = local.token_value["proxmox-stack"]
}

resource "doppler_secret" "proxmox_stack_token_plan" {
  project = "tf-at-home"
  config  = "ci"
  name    = "NETBOX_PROXMOX_STACK_TOKEN"
  value   = local.token_value["proxmox-stack-plan"]
}

# The clusters/mini stack's token, the same way: one key name in three
# configs, so its `provider_keys = { netbox = "NETBOX_MINI_STACK_TOKEN" }`
# finds it wherever it runs: write in prd (laptop) and ci-apply (apply job),
# view only in ci (PR plans and drift).
resource "doppler_secret" "mini_stack_token_prd" {
  project = "tf-at-home"
  config  = "prd"
  name    = "NETBOX_MINI_STACK_TOKEN"
  value   = local.token_value["mini-stack"]
}

resource "doppler_secret" "mini_stack_token_apply" {
  project = "tf-at-home"
  config  = "ci-apply"
  name    = "NETBOX_MINI_STACK_TOKEN"
  value   = local.token_value["mini-stack"]
}

resource "doppler_secret" "mini_stack_token_plan" {
  project = "tf-at-home"
  config  = "ci"
  name    = "NETBOX_MINI_STACK_TOKEN"
  value   = local.token_value["mini-stack-plan"]
}

# The truenas stack's token: one key name in three configs, so its
# `provider_keys = { netbox = "NETBOX_TRUENAS_STACK_TOKEN" }` finds it wherever
# it runs (prd for the laptop, ci-apply for the apply job, ci for PR plans and
# drift). The same view-only token in all three: the stack never writes NetBox.
resource "doppler_secret" "truenas_stack_token_prd" {
  project = "tf-at-home"
  config  = "prd"
  name    = "NETBOX_TRUENAS_STACK_TOKEN"
  value   = local.token_value["truenas-stack"]
}

resource "doppler_secret" "truenas_stack_token_apply" {
  project = "tf-at-home"
  config  = "ci-apply"
  name    = "NETBOX_TRUENAS_STACK_TOKEN"
  value   = local.token_value["truenas-stack"]
}

resource "doppler_secret" "truenas_stack_token_plan" {
  project = "tf-at-home"
  config  = "ci"
  name    = "NETBOX_TRUENAS_STACK_TOKEN"
  value   = local.token_value["truenas-stack"]
}
