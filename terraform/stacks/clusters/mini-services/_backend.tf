// TERRAMATE: GENERATED AUTOMATICALLY DO NOT EDIT

terraform {
  required_version = "~> 1.13"
  backend "s3" {
    bucket                      = "tofu-state"
    key                         = "stacks/clusters/mini-services/terraform.tfstate"
    region                      = "auto"
    skip_credentials_validation = true
    skip_metadata_api_check     = true
    skip_region_validation      = true
    skip_requesting_account_id  = true
    skip_s3_checksum            = true
    use_lockfile                = true
    use_path_style              = true
  }
  encryption {
    key_provider "pbkdf2" "main" {
      passphrase = var.state_passphrase
    }
    key_provider "pbkdf2" "previous" {
      passphrase = var.state_passphrase_previous != "" ? var.state_passphrase_previous : var.state_passphrase
    }
    method "aes_gcm" "main" {
      keys = key_provider.pbkdf2.main
    }
    method "aes_gcm" "previous" {
      keys = key_provider.pbkdf2.previous
    }
    state {
      enforced = true
      method   = method.aes_gcm.main
      fallback {
        method = method.aes_gcm.previous
      }
    }
    plan {
      enforced = true
      method   = method.aes_gcm.main
      fallback {
        method = method.aes_gcm.previous
      }
    }
  }
}
variable "state_passphrase" {
  sensitive = true
  type      = string
}
variable "state_passphrase_previous" {
  default   = ""
  sensitive = true
  type      = string
}
