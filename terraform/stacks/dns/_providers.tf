// TERRAMATE: GENERATED AUTOMATICALLY DO NOT EDIT

provider "doppler" {
}
variable "doppler_write_token_ansible_prd" {
  sensitive = true
  type      = string
}
provider "doppler" {
  alias         = "ansible_prd"
  doppler_token = var.doppler_write_token_ansible_prd
}
provider "cloudflare" {
}
provider "dns" {
  update {
    server = "172.21.99.5"
  }
}
