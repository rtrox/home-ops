# Provider versions for this stack (Renovate bumps them and the lock file).
# The generated _providers.tf configures them; _backend.tf sets required_version.
terraform {
  required_providers {
    # The generated _providers.tf always declares it (no writes here).
    doppler = {
      source  = "DopplerHQ/doppler"
      version = "1.25.0"
    }
    # The ZTNet droplet and its firewall (token scopes: stack README).
    digitalocean = {
      source  = "digitalocean/digitalocean"
      version = "2.114.0"
    }
    # The ZTNet droplet's VM in NetBox (ztnet_netbox.tf).
    netbox = {
      source  = "e-breuninger/netbox"
      version = "6.0.1"
    }
    # RouterOS 7 REST API. Plans as the read-only `tf-plan` user, guarded
    # applies as `tf-apply` (README.md, "The guard").
    routeros = {
      source  = "terraform-routeros/routeros"
      version = "1.99.1"
    }
  }
}
