# Provider versions for this stack (Renovate bumps them and the lock file).
# The generated _providers.tf configures them; _backend.tf sets required_version.
terraform {
  required_providers {
    # The generated _providers.tf always declares it (no writes here).
    doppler = {
      source  = "DopplerHQ/doppler"
      version = "1.24.0"
    }
    # The ZTNet droplet (read-only token until the apply credentials exist).
    digitalocean = {
      source  = "digitalocean/digitalocean"
      version = "2.111.0"
    }
    # RouterOS 7 REST API. Read-only `tf-plan` user until the guarded write
    # user exists (README.md).
    routeros = {
      source  = "terraform-routeros/routeros"
      version = "1.99.1"
    }
  }
}
