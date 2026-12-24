# The main NAS's apps address, read from NetBox (#2920, phase C4; it came
# from inventory/hosts.yaml's `app_address`, now frozen). The ingress app
# publishes 443 there (nas_ingress.tf), Kopia and the exporters their metrics
# ports, and the kopia, s3, garage-admin and metrics names under .nas point at
# it (internal_records.tf). It is an interface alias: the TrueNAS UI is bound
# to the NAS's primary address only. So the NAS's move back to the house is a
# NetBox edit, which this stack picks up at its next plan (CI's nightly drift
# run, or any PR or merge that plans it).
#
# Read only, with the view-only truenas-stack token (netbox stack users.tf):
# this stack writes nothing to NetBox. NetBox down fails every plan of the
# stack, CI's included: it fails closed, never falls back to an old address
# (README, "When NetBox is down").
#
# Matched exactly, client-side (NetBox's own filters can be loose): the one
# device named nas.rtrox.io, and on its interfaces the one IP whose
# description is "nas.rtrox.io app address", the marker the inventory seed
# wrote (ansible/netbox/inventory_to_netbox.py) and the laptop DNS check reads
# (.taskfiles/dns/internal_names.py). The checks below also want it active
# IPv4 and neither the primary nor the OOB (BMC) address, and the device's
# primary IPv4 to carry the dns_name nas.rtrox.io.
locals {
  netbox_nas_device     = "nas.rtrox.io"
  netbox_nas_app_marker = "${local.netbox_nas_device} app address"

  netbox_nas_devices = [
    for d in data.netbox_devices.nas.devices : { id = d.id, primary_ip4_id = d.primary_ip4_id, oob_ip_id = d.oob_ip_id }
    if d.name == local.netbox_nas_device
  ]

  # The marked IP on the NAS's own interfaces (not a VM's, not an FHRP
  # group's).
  netbox_nas_app_ips = [
    for a in data.netbox_ip_addresses.nas.ip_addresses : a.ip_address
    if a.assigned_object_type == "dcim.interface" &&
    try(a.assigned_object.device.name, null) == local.netbox_nas_device &&
    a.description == local.netbox_nas_app_marker
  ]

  # The bare address (NetBox stores it with its prefix length). null unless
  # exactly one IP matches; the data source's postconditions fail first, and
  # the resources' preconditions check it again.
  nas_app_address = (
    length(local.netbox_nas_app_ips) == 1
    ? split("/", local.netbox_nas_app_ips[0])[0]
    : null
  )
}

data "netbox_devices" "nas" {
  filters = [{ name = "name", value = local.netbox_nas_device }]

  lifecycle {
    postcondition {
      condition     = length([for d in self.devices : d.id if d.name == local.netbox_nas_device]) == 1
      error_message = "NetBox has no single device named exactly ${local.netbox_nas_device}."
    }
  }
}

# Every IP on the NAS's interfaces, filtered client-side above. The
# postconditions repeat the locals' filters on `self`: a data source's own
# condition can't read a local built from it.
data "netbox_ip_addresses" "nas" {
  filters = [{ name = "device_id", value = tostring(local.netbox_nas_devices[0].id) }]

  lifecycle {
    postcondition {
      condition = (
        length([for a in self.ip_addresses : a.id if a.description == local.netbox_nas_app_marker]) == 1 &&
        length([
          for a in self.ip_addresses : a.id
          if a.assigned_object_type == "dcim.interface" &&
          try(a.assigned_object.device.name, null) == local.netbox_nas_device &&
          a.description == local.netbox_nas_app_marker &&
          a.family == 4 && a.status == "active" &&
          a.id != local.netbox_nas_devices[0].primary_ip4_id &&
          a.id != coalesce(local.netbox_nas_devices[0].oob_ip_id, -1)
        ]) == 1
      )
      error_message = "NetBox needs exactly one IP described \"${local.netbox_nas_app_marker}\" on ${local.netbox_nas_device}: an active IPv4 address on one of its interfaces, neither its primary nor its OOB address."
    }
    postcondition {
      condition = length([
        for a in self.ip_addresses : a.id
        if a.assigned_object_type == "dcim.interface" &&
        try(a.assigned_object.device.name, null) == local.netbox_nas_device &&
        a.id == coalesce(local.netbox_nas_devices[0].primary_ip4_id, -1) &&
        a.dns_name == local.netbox_nas_device
      ]) == 1
      error_message = "${local.netbox_nas_device}'s primary IPv4 in NetBox must be on one of its interfaces, with the dns_name ${local.netbox_nas_device}."
    }
    # A sanity bound: the apps address must sit in the primary's network (same
    # prefix length and network). A NetBox edit is applied, ungated, by the next
    # merge of any ci-apply stack, so a typo here would otherwise move the *.nas
    # records and rebind the apps with no review.
    postcondition {
      condition = length(distinct([
        for a in self.ip_addresses : cidrsubnet(a.ip_address, 0, 0)
        if a.description == local.netbox_nas_app_marker ||
        a.id == coalesce(local.netbox_nas_devices[0].primary_ip4_id, -1)
      ])) == 1
      error_message = "${local.netbox_nas_device}'s apps address (\"${local.netbox_nas_app_marker}\") must be in the same network and prefix length as its primary IPv4."
    }
  }
}
