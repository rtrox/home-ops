// TERRAMATE: GENERATED AUTOMATICALLY DO NOT EDIT

provider "doppler" {
}
provider "netbox" {
  server_url = "https://netbox.rtrox.io"
}
provider "digitalocean" {
}
variable "routeros_tf_plan" {
  ephemeral = true
  sensitive = true
  type      = string
}
variable "routeros_tf_apply" {
  default   = null
  ephemeral = true
  sensitive = true
  type      = string
}
provider "routeros" {
  alias          = "apartment"
  ca_certificate = "${path.module}/routeros-ca/apartment.pem"
  hosturl        = "https://172.20.254.1"
  insecure       = false
  password       = jsondecode(var.routeros_tf_apply == null ? var.routeros_tf_plan : var.routeros_tf_apply)["apartment"]
  username       = var.routeros_tf_apply == null ? "tf-plan" : "tf-apply"
}
