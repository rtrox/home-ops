# The ZTNet droplet as a VM in NetBox (#2555). Data flows one way: this stack
# writes NetBox from digitalocean_droplet.ztnet, and looks the scaffolding (made
# by the netbox stack, cloud.tf there) up by name; it creates none. The token
# (network-stack) can write only VMs, VM interfaces and IPs in the
# digitalocean-sfo3 cluster.
data "netbox_site" "digitalocean" {
  name = "digitalocean"
}

data "netbox_cluster" "digitalocean_sfo3" {
  name = "digitalocean-sfo3"
}

data "netbox_device_role" "ztnet" {
  name = "ztnet"
}

# Tags are set by slug (`managed-by-terraform` exists: netbox stack, tags.tf).
# Not `ansible-managed`: that tag is the owner's explicit step to put a host in
# the Ansible inventory's role groups and plays (docs/NETBOX.md; inventory/
# netbox.yaml puts an untagged host in `unmanaged`). The owner adds it in NetBox
# when the host is ready, and this stack ignores tag changes below.
locals {
  ztnet_netbox_tags = ["managed-by-terraform"]
}

resource "netbox_virtual_machine" "ztnet" {
  name       = digitalocean_droplet.ztnet.name
  cluster_id = data.netbox_cluster.digitalocean_sfo3.id
  site_id    = data.netbox_site.digitalocean.id
  role_id    = data.netbox_device_role.ztnet.id
  status     = "active"
  tags       = local.ztnet_netbox_tags

  vcpus     = digitalocean_droplet.ztnet.vcpus
  memory_mb = digitalocean_droplet.ztnet.memory # MB in both
  # The droplet's disk is in GB, NetBox's in MB. The repo's NetBox sets no
  # DISK_BASE_UNIT (cluster-apps/mini/network/netbox), so it is the default
  # 1000: 10 GB shows as 10 GB, not 10.7.
  disk_size_mb = digitalocean_droplet.ztnet.disk * 1000

  lifecycle {
    # The fact play (docs/NETBOX.md) owns the platform and the custom fields
    # os_version, kernel and facts_updated; this stack never sets them. Tags
    # beyond managed-by-terraform are the owner's (`ansible-managed`).
    ignore_changes = [custom_fields, platform_id, tags]
  }
}

resource "netbox_virtual_machine_interface" "ztnet_eth0" {
  name               = "eth0"
  virtual_machine_id = netbox_virtual_machine.ztnet.id
  tags               = ["managed-by-terraform"]
}

resource "netbox_ip_address" "ztnet" {
  ip_address                   = "${digitalocean_droplet.ztnet.ipv4_address}/32"
  status                       = "active"
  dns_name                     = digitalocean_droplet.ztnet.name
  virtual_machine_interface_id = netbox_virtual_machine_interface.ztnet_eth0.id
  tags                         = ["managed-by-terraform"]
}

resource "netbox_primary_ip" "ztnet" {
  virtual_machine_id = netbox_virtual_machine.ztnet.id
  ip_address_id      = netbox_ip_address.ztnet.id
}
