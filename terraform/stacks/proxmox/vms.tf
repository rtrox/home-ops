# Debian 13 cloud-init template and the VMs cloned from it. Addresses, prefix and
# gateway come from inventory/ (hosts.yaml, sites.yaml); nothing about the network
# is written here, so renumbering a site is an inventory edit.
#
# The runner never manages its own VM: prevent_destroy on the VMs, CI never
# applies a change to the runner's own VM (the apply job refuses it, since it
# would reboot the VM running the apply; apply it from the laptop), and every
# other apply of this stack waits for the owner's approval in tofu-apply-gated
# (the ci-apply-gated tag).
#
# TODO: back these VMs up with vzdump to the NAS (issue #2135).
locals {
  inventory_hosts = yamldecode(file("${path.module}/../../../inventory/hosts.yaml"))
  inventory_sites = yamldecode(file("${path.module}/../../../inventory/sites.yaml"))

  # The VMs are the vms group's own hosts plus those of every group listed
  # under vms.children (e.g. runners), which Ansible defines as
  # top-level groups. One level of children is enough today.
  inventory_groups = local.inventory_hosts.all.children
  inventory_vm_hosts = merge(
    coalesce(try(local.inventory_groups.vms.hosts, null), {}),
    [for child in keys(coalesce(try(local.inventory_groups.vms.children, null), {})) :
    coalesce(try(local.inventory_groups[child].hosts, null), {})]...
  )

  pve_node  = "pve"
  vm_bridge = "vmbr0"
  # Public resolver for the VMs that resolve nothing internal (the Knot primary
  # only serves the zone).
  vm_dns_public = ["1.1.1.1"]
  # The runner resolves through the apartment's resolver Pis: the DNS VIP
  # (dns-vip-apartment, keepalived on ns3/ns4), then ns3 and ns4 on their own
  # addresses, all from the inventory. No public fallback on purpose: its jobs
  # resolve internal-only names (pve, nas, the Knot primary), and a public
  # resolver answers NXDOMAIN for them (the public zone holds no private names).
  # The hosts are named, so a move to the house needs them re-pointed here and
  # in the github-runner role's defaults.
  vm_dns_internal = [
    local.inventory_groups.unmanaged.hosts["dns-vip-apartment"].address,
    local.inventory_groups.dns_apartment_pis.hosts["ns3.rtrox.io"].address,
    local.inventory_groups.dns_apartment_pis.hosts["ns4.rtrox.io"].address,
  ]

  template_vmid = 9000

  # Keys are the short hostnames (also the VM names); fqdn is the inventory key.
  vms = {
    runner = {
      fqdn      = "runner.rtrox.io"
      vmid      = 110
      cores     = 4
      memory    = 8192
      disk_size = 64
      dns       = local.vm_dns_internal
    }
    # The hidden Knot primary of the internal zone: small, since it only holds
    # the zone and answers the secondaries' transfers.
    knot-primary = {
      fqdn      = "knot-primary.rtrox.io"
      vmid      = 121
      cores     = 1
      memory    = 1024
      disk_size = 10
      dns       = local.vm_dns_public
    }
  }

  # Per-VM network, resolved from the inventory: the host's address, and the
  # prefix and gateway of the VLAN it sits in.
  vm_vlan = {
    for name, vm in local.vms : name => local.inventory_sites.sites[
      local.inventory_vm_hosts[vm.fqdn].site
    ].vlans[local.inventory_vm_hosts[vm.fqdn].vlan]
  }

  vm_network = {
    for name, vm in local.vms : name => {
      address = local.inventory_vm_hosts[vm.fqdn].address
      prefix  = tonumber(split("/", local.vm_vlan[name].cidr)[1])
      gateway = local.vm_vlan[name].router
    }
  }

  # The same default user Ansible connects as (one source for both).
  ssh_user = yamldecode(file("${path.module}/../../../inventory/group_vars/all.yaml")).ansible_user
  # One key per line; drop blank lines.
  ssh_keys = [for k in split("\n", data.http.github_keys.response_body) : trimspace(k) if trimspace(k) != ""]
}

data "http" "github_keys" {
  url = "https://github.com/rtrox.keys"

  lifecycle {
    postcondition {
      condition     = self.status_code == 200 && length(trimspace(self.response_body)) > 0
      error_message = "Fetching the GitHub SSH keys failed or returned none."
    }
  }
}

# Debian 13 "trixie" genericcloud, pinned to a dated build (not "latest").
# Checksum from
# https://cloud.debian.org/images/cloud/trixie/20261116-2664/SHA512SUMS
resource "proxmox_download_file" "debian13" {
  node_name = local.pve_node
  # `local` is a dir datastore with the `import` content type enabled.
  datastore_id       = "local"
  content_type       = "import"
  file_name          = "debian-13-genericcloud-amd64-20261116-2664.qcow2"
  url                = "https://cloud.debian.org/images/cloud/trixie/20261116-2664/debian-13-genericcloud-amd64-20261116-2664.qcow2"
  checksum           = "37cb32b320820417eb04b335afcf489bfb4cecce4a957190d09cb2bffbe02b56a1cadd62d78c6ead92aa7839d5ea65e4260f994bbb4b54490df59fdf11ee1d97"
  checksum_algorithm = "sha512"
}

resource "proxmox_virtual_environment_vm" "debian13_template" {
  node_name = local.pve_node
  vm_id     = local.template_vmid
  name      = "debian-13-cloud"
  template  = true
  started   = false

  description = "Debian 13 cloud-init template, managed by OpenTofu (terraform/stacks/proxmox)."
  tags        = ["debian13", "template"]

  machine       = "q35"
  bios          = "seabios"
  scsi_hardware = "virtio-scsi-single"

  cpu {
    cores = 2
    type  = "host"
  }

  memory {
    dedicated = 2048
  }

  agent {
    enabled = true
    # The cloud image ships without qemu-guest-agent (Ansible installs it), so
    # don't wait for it to report an IP on create or refresh. Once installed,
    # the agent works without a Terraform change.
    wait_for_ip {
      disabled = true
    }
  }

  disk {
    datastore_id = "local-lvm"
    interface    = "scsi0"
    import_from  = proxmox_download_file.debian13.id
    size         = 8 # GiB; clones grow it (see local.vms)
    iothread     = true
    discard      = "on"
  }

  network_device {
    bridge = local.vm_bridge
    model  = "virtio"
  }

  # Cloud images expect a serial console.
  serial_device {
    device = "socket"
  }

  vga {
    type = "serial0"
  }

  # Creates the cloud-init drive, which clones inherit.
  initialization {
    datastore_id = "local-lvm"
  }

  operating_system {
    type = "l26"
  }

  lifecycle {
    prevent_destroy = true
  }
}

resource "proxmox_virtual_environment_vm" "vm" {
  for_each = local.vms

  node_name = local.pve_node
  vm_id     = each.value.vmid
  name      = each.key

  description = "${each.value.fqdn}, managed by OpenTofu (terraform/stacks/proxmox)."
  tags        = ["debian13"]

  machine       = "q35"
  bios          = "seabios"
  scsi_hardware = "virtio-scsi-single"
  on_boot       = true

  clone {
    vm_id        = proxmox_virtual_environment_vm.debian13_template.vm_id
    datastore_id = "local-lvm"
    full         = true
  }

  cpu {
    cores = each.value.cores
    type  = "host"
  }

  memory {
    dedicated = each.value.memory
  }

  agent {
    enabled = true
    # The cloud image ships without qemu-guest-agent (Ansible installs it), so
    # don't wait for it to report an IP on create or refresh. Once installed,
    # the agent works without a Terraform change.
    wait_for_ip {
      disabled = true
    }
  }

  disk {
    datastore_id = "local-lvm"
    interface    = "scsi0"
    size         = each.value.disk_size
    iothread     = true
    discard      = "on"
  }

  network_device {
    bridge = local.vm_bridge
    model  = "virtio"
  }

  serial_device {
    device = "socket"
  }

  vga {
    type = "serial0"
  }

  initialization {
    datastore_id = "local-lvm"

    dns {
      servers = each.value.dns
    }

    ip_config {
      ipv4 {
        address = "${local.vm_network[each.key].address}/${local.vm_network[each.key].prefix}"
        gateway = local.vm_network[each.key].gateway
      }
    }

    user_account {
      username = local.ssh_user
      keys     = local.ssh_keys
    }
  }

  lifecycle {
    prevent_destroy = true
    # cloud-init's user and keys apply at first boot only. Changing them later
    # (e.g. a new key on GitHub) would reboot the VM and, because Proxmox
    # derives the cloud-init instance-id from the user-data, re-run cloud-init
    # as a new instance (new SSH host keys). Ansible manages keys after boot.
    # ip_config and dns stay managed, so renumbering via the inventory works.
    # Either change updates the VM in place, but the provider stops and starts
    # it to apply it. Proxmox's instance-id is sha1(user-data + network-config),
    # so the new network config makes the next boot a new instance: cloud-init
    # re-runs host-key generation, package_upgrade (ciupgrade defaults to 1)
    # and ssh_authorized_keys, not just the network config. Apply from the
    # laptop for the runner.
    ignore_changes = [initialization[0].user_account]

    precondition {
      # A plain Linux username: rejects empty, null and a templated value.
      condition     = can(regex("^[a-z_][a-z0-9_-]{0,31}$", coalesce(local.ssh_user, "")))
      error_message = "ansible_user in inventory/group_vars/all.yaml is empty."
    }
  }
}

# --- devvm (#2801): NixOS from the flake in nix/, not cloud-init ---
#
# The image is the flake's devvm-base, built and published by the
# devvm-image workflow as a release (nix/README.md). Pointing this at a newer
# release replaces the download and, through replace_triggered_by, the
# template (import_from alone is only read at create); never the VM, which
# copied the disk once. Apply an image bump from the laptop: deleting the old
# file needs Datastore.Allocate, which CI's apply role doesn't have.
# The address, user and SSH keys are in the image (nix/hosts/devvm), so the
# VM has no cloud-init drive.
locals {
  devvm_image = {
    release = "devvm-image-e13bbd6"
    sha512  = "a0b416f81b420f9224470329c738d137a804fa65a4b70220d51596a5080ba862a4bdbdb17935171ec45045f84122b190cb9d221b5c224b53b5da28f0a986403c"
  }
  devvm_template_vmid = 9001
}

resource "proxmox_download_file" "devvm_nixos" {
  node_name          = local.pve_node
  datastore_id       = "local"
  content_type       = "import"
  file_name          = "${local.devvm_image.release}.qcow2"
  url                = "https://github.com/rtrox/home-ops/releases/download/${local.devvm_image.release}/devvm-base.qcow2"
  checksum           = local.devvm_image.sha512
  checksum_algorithm = "sha512"
}

resource "proxmox_virtual_environment_vm" "devvm_template" {
  node_name = local.pve_node
  vm_id     = local.devvm_template_vmid
  name      = "nixos-devvm"
  template  = true
  started   = false

  description = "NixOS devvm base image (${local.devvm_image.release}), managed by OpenTofu (terraform/stacks/proxmox)."
  tags        = ["nixos", "template"]

  machine       = "q35"
  bios          = "seabios"
  scsi_hardware = "virtio-scsi-single"

  cpu {
    cores = 2
    type  = "host"
  }

  memory {
    dedicated = 2048
  }

  agent {
    enabled = true
    wait_for_ip {
      disabled = true
    }
  }

  # The image boots from scsi0 (/dev/sda in the flake's GRUB config).
  disk {
    datastore_id = "local-lvm"
    interface    = "scsi0"
    import_from  = proxmox_download_file.devvm_nixos.id
    size         = 8 # GiB, the image's size; the VM grows it
    iothread     = true
    discard      = "on"
  }

  network_device {
    bridge = local.vm_bridge
    model  = "virtio"
  }

  # The flake puts the kernel console and GRUB's menu on ttyS0.
  serial_device {
    device = "socket"
  }

  vga {
    type = "serial0"
  }

  operating_system {
    type = "l26"
  }

  # No prevent_destroy: an image bump replaces it on purpose (the stack is
  # always gated, so the owner approves that).
  lifecycle {
    replace_triggered_by = [proxmox_download_file.devvm_nixos]
  }
}

resource "proxmox_virtual_environment_vm" "devvm" {
  node_name = local.pve_node
  vm_id     = 130
  name      = "devvm"

  description = "devvm.rtrox.io, NixOS from nix/ (#2801), managed by OpenTofu (terraform/stacks/proxmox)."
  tags        = ["nixos"]

  machine       = "q35"
  bios          = "seabios"
  scsi_hardware = "virtio-scsi-single"
  on_boot       = true

  clone {
    vm_id        = proxmox_virtual_environment_vm.devvm_template.vm_id
    datastore_id = "local-lvm"
    full         = true
  }

  cpu {
    cores = 4
    type  = "host"
  }

  memory {
    dedicated = 16384
  }

  # The image has the guest agent; not waiting on it keeps a slow first boot
  # from timing out the apply.
  agent {
    enabled = true
    wait_for_ip {
      disabled = true
    }
  }

  disk {
    datastore_id = "local-lvm"
    interface    = "scsi0"
    size         = 120
    iothread     = true
    discard      = "on"
  }

  network_device {
    bridge = local.vm_bridge
    model  = "virtio"
  }

  serial_device {
    device = "socket"
  }

  vga {
    type = "serial0"
  }

  lifecycle {
    prevent_destroy = true

    precondition {
      condition     = try(local.inventory_vm_hosts["devvm.rtrox.io"].address, "") != ""
      error_message = "devvm.rtrox.io is missing from the vms groups in inventory/hosts.yaml."
    }
  }
}
