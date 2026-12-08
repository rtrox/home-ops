# Two RouterOS routers, one provider alias each. The REST API is HTTPS only
# (hosturl starts with https://), so the login never crosses the LAN in clear.
#
# Addresses come from the inventory (the trusted VLAN's gateway at each site).
# TODO confirm both are the address the routers' REST API (www-ssl) answers on,
# and that it's in the certificate's SANs; a separate management address would
# go in sites.yaml or hosts.yaml and replace these two lines.
locals {
  inventory_sites = yamldecode(file("${path.module}/../../../inventory/sites.yaml"))

  router_urls = {
    apartment = "https://${local.inventory_sites.sites.apartment.vlans.trusted.router}"
    house     = "https://${local.inventory_sites.sites.house.vlans.trusted.router}"
  }

  router_logins = {
    apartment = jsondecode(var.routeros_apartment)
    house     = jsondecode(var.routeros_house)
  }
}

# Certificate trust. The routers' www-ssl certificates are self-signed (or from
# a private CA), so there are two honest choices:
#   - ca_certificate (preferred): the path to the PEM of the CA (or the
#     self-signed certificate) that signed them. Verification stays on, so a
#     man-in-the-middle on the management path is caught. Cost: the PEM has to
#     exist on the laptop and the runner, and be rotated with the certificates.
#   - insecure = true: skip verification. Nothing to distribute, but the admin
#     password goes to whoever answers on that address. Not the default; flip it
#     only as a temporary, reviewed step while the certificates are being made.
variable "routeros_ca_certificate" {
  description = "Path to the PEM that signed the routers' www-ssl certificates. Null means routeros-ca.pem next to this file (public, so committed)."
  type        = string
  default     = null
}

locals {
  routeros_ca_path = coalesce(var.routeros_ca_certificate, "${path.module}/routeros-ca.pem")
  # Null with insecure: the file is then not needed.
  routeros_ca = var.routeros_insecure ? null : local.routeros_ca_path
}

# A clear warning at plan time while the CA PEM is missing (the provider then
# fails reading it).
check "routeros_ca_present" {
  assert {
    condition     = var.routeros_insecure || fileexists(local.routeros_ca_path)
    error_message = "The routers' CA certificate ${local.routeros_ca_path} is missing: commit the public CA PEM as terraform/stacks/network/routeros-ca.pem (README, TLS to the routers), or set routeros_insecure."
  }
}

variable "routeros_insecure" {
  description = "Skip TLS verification of the routers. Leave false once routeros_ca_certificate is set."
  type        = bool
  default     = false
}

# No resources use this alias yet.
# tflint-ignore: terraform_unused_declarations
provider "routeros" {
  alias          = "apartment"
  hosturl        = local.router_urls["apartment"]
  username       = local.router_logins["apartment"].username
  password       = local.router_logins["apartment"].password
  ca_certificate = local.routeros_ca
  insecure       = var.routeros_insecure
}

# No resources use this alias yet.
# tflint-ignore: terraform_unused_declarations
provider "routeros" {
  alias          = "house"
  hosturl        = local.router_urls["house"]
  username       = local.router_logins["house"].username
  password       = local.router_logins["house"].password
  ca_certificate = local.routeros_ca
  insecure       = var.routeros_insecure
}
