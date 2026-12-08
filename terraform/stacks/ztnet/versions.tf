# Provider versions for this stack (Renovate bumps them and the lock file).
# The generated _providers.tf configures digitalocean; _backend.tf sets
# required_version.
terraform {
  required_providers {
    digitalocean = {
      source  = "digitalocean/digitalocean"
      version = "2.109.0"
    }
    # The generated _providers.tf always declares the doppler provider, though
    # this stack writes no secrets.
    doppler = {
      source  = "DopplerHQ/doppler"
      version = "1.24.0"
    }
  }
}
