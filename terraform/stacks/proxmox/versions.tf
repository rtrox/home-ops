# Provider versions for this stack (Renovate bumps them and the lock file).
# The generated _providers.tf configures them; _backend.tf sets required_version.
terraform {
  required_providers {
    cloudflare = {
      source  = "cloudflare/cloudflare"
      version = "5.29.0"
    }
    doppler = {
      source  = "DopplerHQ/doppler"
      version = "1.24.0"
    }
    http = {
      source  = "hashicorp/http"
      version = "3.6.3"
    }
    proxmox = {
      source  = "bpg/proxmox"
      version = "0.125.0"
    }
    # Only for removed.tf's `removed` block of time_rotating.pve_acme_token: an
    # existing state may still hold it, and init with a readonly lock file
    # then needs the provider. Drop it once that forget has applied everywhere.
    time = {
      source  = "hashicorp/time"
      version = "0.14.2"
    }
  }
}
