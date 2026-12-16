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
      version = "2.111.0"
    }
    # The ZTNet droplet's VM in NetBox (ztnet_netbox.tf).
    netbox = {
      source  = "e-breuninger/netbox"
      version = "6.0.1"
    }
    # RouterOS 7 REST API. Read-only `tf-plan` user until the guarded write
    # user exists (README.md).
    routeros = {
      source  = "terraform-routeros/routeros"
      version = "1.99.1"
    }
  }
}
