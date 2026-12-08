# Provider versions for this stack (Renovate bumps them and the lock file).
# providers.tf configures routeros; _backend.tf sets required_version.
terraform {
  required_providers {
    # The generated _providers.tf always declares the doppler provider, though
    # this stack writes no secrets.
    doppler = {
      source  = "DopplerHQ/doppler"
      version = "1.24.0"
    }
    routeros = {
      source  = "terraform-routeros/routeros"
      version = "1.99.1"
    }
  }
}
