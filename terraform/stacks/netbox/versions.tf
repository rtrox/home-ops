# Provider versions for this stack (Renovate bumps them and the lock file).
# The generated _providers.tf configures them; _backend.tf sets required_version.
terraform {
  required_providers {
    doppler = {
      source  = "DopplerHQ/doppler"
      version = "1.24.0"
    }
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
