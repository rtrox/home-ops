// TERRAMATE: GENERATED AUTOMATICALLY DO NOT EDIT

provider "doppler" {
}
variable "doppler_write_token_k8s_at_home_min" {
  sensitive = true
  type      = string
}
provider "doppler" {
  alias         = "k8s_at_home_min"
  doppler_token = var.doppler_write_token_k8s_at_home_min
}
provider "cloudflare" {
}
provider "b2" {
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
