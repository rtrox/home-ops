// TERRAMATE: GENERATED AUTOMATICALLY DO NOT EDIT

provider "doppler" {
}
variable "pve_acme_cloudflare_token" {
  sensitive = true
  type      = string
}
provider "proxmox" {
  endpoint = "https://pve.rtrox.io:8006/"
}
