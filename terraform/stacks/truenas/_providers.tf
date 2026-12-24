// TERRAMATE: GENERATED AUTOMATICALLY DO NOT EDIT

provider "doppler" {
}
variable "doppler_write_token_hosts_at_home_prd" {
  sensitive = true
  type      = string
}
variable "doppler_write_token_k8s_at_home_min_ci" {
  sensitive = true
  type      = string
}
provider "doppler" {
  alias         = "hosts_at_home_prd"
  doppler_token = var.doppler_write_token_hosts_at_home_prd
}
provider "doppler" {
  alias         = "k8s_at_home_min_ci"
  doppler_token = var.doppler_write_token_k8s_at_home_min_ci
}
variable "kopia_acme_cloudflare_token" {
  sensitive = true
  type      = string
}
variable "kopia_offsite_b2_key" {
  sensitive = true
  type      = string
}
variable "truenas_backup_b2_key" {
  sensitive = true
  type      = string
}
provider "b2" {
}
provider "truenas" {
  url = "https://nas.rtrox.io"
}
variable "garage_admin_token" {
  sensitive = true
  type      = string
}
provider "garage" {
  host   = "garage-admin.nas.rtrox.io"
  scheme = "https"
  token  = var.garage_admin_token
}
provider "dns" {
  update {
    server = "172.21.99.5"
  }
}
provider "netbox" {
  server_url = "https://netbox.rtrox.io"
}
