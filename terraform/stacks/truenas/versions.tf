# Provider versions for this stack (Renovate bumps them and the lock file).
# The generated _providers.tf configures them; _backend.tf sets required_version.
terraform {
  required_providers {
    b2 = {
      source  = "Backblaze/b2"
      version = "0.15.0"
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
    # The NAS's apps address (netbox.tf), read only.
    netbox = {
      source  = "e-breuninger/netbox"
      version = "6.0.1"
    }
    random = {
      source  = "hashicorp/random"
      version = "3.9.1"
    }
    # 3.x needs TrueNAS 25.10+ (the NAS is on 25.10.8 since #2403). Logs in
    # with TRUENAS_USERNAME + TRUENAS_API_KEY (login_ex), not the
    # login_with_api_key that TrueNAS 27 removes.
    truenas = {
      source  = "PjSalty/truenas"
      version = "3.5.0"
    }
  }
}
