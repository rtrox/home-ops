# Scaffolding for cloud VMs (#2555): the site, cluster type, cluster and VM role
# the `network` stack's ZTNet droplet is written into. This stack owns them
# (laptop-only, the owner's admin token); the network stack looks them up by
# name and may not create them, so the two stacks never depend on each other
# (this stack reads nothing from `network`).
resource "netbox_site" "digitalocean" {
  name        = "digitalocean"
  slug        = "digitalocean"
  status      = "active"
  description = "DigitalOcean (cloud)"
}

resource "netbox_cluster_type" "cloud" {
  name        = "cloud"
  slug        = "cloud"
  description = "Cloud provider regions"
}

resource "netbox_cluster" "digitalocean_sfo3" {
  name            = local.cloud_cluster_name
  cluster_type_id = netbox_cluster_type.cloud.id
  site_id         = netbox_site.digitalocean.id
  status          = "active"
  description     = "DigitalOcean region sfo3"
}

# vm_role lets a VM carry the role (NetBox rejects a device-only role on a VM).
resource "netbox_device_role" "ztnet" {
  name        = "ztnet"
  slug        = "ztnet"
  color_hex   = "ff5722"
  vm_role     = true
  description = "The ZTNet controller droplet"
}

locals {
  # The one cluster the network stack's token may write VMs into (users.tf).
  cloud_cluster_name = "digitalocean-sfo3"
}
