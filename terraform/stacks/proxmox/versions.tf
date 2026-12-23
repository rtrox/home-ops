# Provider versions for this stack (Renovate bumps them and the lock file).
# The generated _providers.tf configures them; _backend.tf sets required_version.
terraform {
  required_providers {
    # The VMs' internal records (dns.tf).
    dns = {
      source  = "hashicorp/dns"
      version = "3.6.2"
    }
    doppler = {
      source  = "DopplerHQ/doppler"
      version = "1.25.0"
    }
    http = {
      source  = "hashicorp/http"
      version = "3.6.3"
    }
    # The VMs in NetBox (netbox.tf).
    netbox = {
      source  = "e-breuninger/netbox"
      version = "6.0.1"
    }
    proxmox = {
      source  = "bpg/proxmox"
      version = "0.127.0"
    }
  }
}
