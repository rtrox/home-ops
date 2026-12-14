// TERRAMATE: GENERATED AUTOMATICALLY DO NOT EDIT

provider "doppler" {
}
provider "digitalocean" {
}
variable "routeros_tf_plan" {
  sensitive = true
  type      = string
}
provider "routeros" {
  ca_certificate = "${path.module}/routeros-ca/apartment.pem"
  hosturl        = "https://172.20.254.1"
  insecure       = false
  password       = jsondecode(var.routeros_tf_plan)["apartment"]
  username       = "tf-plan"
}
