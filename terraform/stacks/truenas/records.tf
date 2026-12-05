# The main NAS's inventory, for its internal service names
# (internal_records.tf). Its public records are gone: nas, backup and the *.nas
# names live only in the internal zone. The apps address comes from
# inventory/hosts.yaml, so the NAS's move back to the house is an inventory
# edit (stack.tm.hcl watches the file).
locals {
  inventory_hosts = yamldecode(file("${path.module}/../../../inventory/hosts.yaml"))

  # Every host defined under any group, keyed by its inventory name (as in the
  # dns stack's host_records.tf).
  inventory_all_hosts = merge([
    for group in values(local.inventory_hosts.all.children) :
    group.hosts if try(group.hosts, null) != null
  ]...)

  # The main NAS's apps address (inventory app_address, an interface alias;
  # the TrueNAS UI is bound to `address` only). The ingress app publishes 443
  # here (nas_ingress.tf), Kopia its metrics port, and the kopia, s3 and
  # garage-admin names point at it.
  nas_app_address = try(local.inventory_all_hosts["nas.rtrox.io"].app_address, null)
}
