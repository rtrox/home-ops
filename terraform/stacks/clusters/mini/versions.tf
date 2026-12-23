# Provider versions for this stack (Renovate bumps them and the lock file).
# The generated _providers.tf configures them; _backend.tf sets required_version.
terraform {
  required_providers {
    b2 = {
      source  = "Backblaze/b2"
      version = "0.15.0"
    }
    cloudflare = {
      source  = "cloudflare/cloudflare"
      version = "5.30.0"
    }
    dns = {
      source  = "hashicorp/dns"
      version = "3.6.2"
    }
    doppler = {
      source  = "DopplerHQ/doppler"
      version = "1.25.0"
    }
    # On the Terraform registry, not OpenTofu's.
    garage = {
      source  = "registry.terraform.io/arsolitt/garagehq"
      version = "1.3.1"
    }
    # mini's nodes in NetBox (netbox.tf).
    netbox = {
      source  = "e-breuninger/netbox"
      version = "6.0.1"
    }
    random = {
      source  = "hashicorp/random"
      version = "3.9.1"
    }
  }
}
