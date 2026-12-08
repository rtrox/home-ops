# The apartment MikroTik. The REST API is HTTPS only (hosturl starts with
# https://), so the login never crosses the LAN in clear.
#
# The address is the trusted VLAN's gateway in the inventory.
# TODO confirm it is the address the router's REST API (www-ssl) answers on and
# that it is in the certificate's IP SANs; a separate management address would
# go in sites.yaml or hosts.yaml and replace this line.
locals {
  inventory_sites = yamldecode(file("${path.module}/../../../../inventory/sites.yaml"))

  router_url   = "https://${local.inventory_sites.sites.apartment.vlans.trusted.router}"
  router_login = jsondecode(var.routeros_apartment)

  routeros_ca_path = coalesce(var.routeros_ca_certificate, "${path.module}/routeros-ca.pem")
  # Null with insecure: the file is then not needed.
  routeros_ca = var.routeros_insecure ? null : local.routeros_ca_path
}

# Certificate trust (shared notes: ../README.md, "TLS to the routers"). Two
# honest choices:
#   - the CA PEM (default): routeros-ca.pem next to this file, committed (the CA
#     is public). Verification stays on, so a rogue device at the router's
#     address can't harvest the admin login.
#   - routeros_insecure = true: skip verification. Nothing to distribute, but
#     the password goes to whoever answers. Only a temporary, reviewed step.
variable "routeros_ca_certificate" {
  description = "Path to the PEM that signed the router's www-ssl certificate. Null means routeros-ca.pem next to this file."
  type        = string
  default     = null

  # Fails the plan (not validate, which has no values yet) while the file is
  # missing. Creates nothing, so a plan shows no change for it.
  validation {
    condition     = var.routeros_insecure || fileexists(coalesce(var.routeros_ca_certificate, "${path.module}/routeros-ca.pem"))
    error_message = "The router's CA certificate is missing: commit the public CA PEM as routeros-ca.pem in this stack (terraform/stacks/network/README.md, \"TLS to the routers\"), point routeros_ca_certificate at it, or set routeros_insecure."
  }
}

variable "routeros_insecure" {
  description = "Skip TLS verification of the router. Leave false once the CA PEM is committed."
  type        = bool
  default     = false
}

provider "routeros" {
  hosturl        = local.router_url
  username       = local.router_login.username
  password       = local.router_login.password
  ca_certificate = local.routeros_ca
  insecure       = var.routeros_insecure
}
