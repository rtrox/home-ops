# The NAS's service names in the INTERNAL zone rtrox.io (split horizon,
# migration phase 5): the same four names and the same address as the public
# records (kopia.tf, garage.tf, nas_ingress.tf, nas_exporters.tf), written into
# the hidden Knot primary over RFC 2136 (the dns stack's internal_zone.tf has
# the mechanism; its README, "Internal zone", the reachability and ACLs).
# nas.rtrox.io and backup.rtrox.io themselves are the dns stack's (inventory
# hosts); this stack owns only the names below, so each name has one writer.
#
# The names and the address are the public records' own locals, so the two
# zones can't drift. A Knot outage fails this stack's plans (README, "Internal
# zone").
#
# Single writer: a name in the internal zone belongs to exactly one stack.
# hashicorp/dns 3.6.2's creates are additive (an update inserts and never
# replaces the RRset), so two stacks writing one name would silently merge their
# addresses and then flap.

locals {
  internal_zone = "rtrox.io."
  internal_ttl  = 300 # as the dns stack's internal records

  # Every record of the stack that points at the NAS's apps address.
  internal_nas_names = toset([
    local.kopia_hostname,
    local.nas_ingress_garage_s3_hostname,
    local.nas_ingress_garage_admin_hostname,
    local.nas_metrics_hostname,
  ])
}

resource "dns_a_record_set" "internal_nas" {
  for_each = local.internal_nas_names

  zone      = local.internal_zone
  name      = trimsuffix(each.key, ".rtrox.io")
  addresses = [local.nas_app_address]
  ttl       = local.internal_ttl

  lifecycle {
    precondition {
      condition = (
        can(cidrhost("${local.nas_app_address}/32", 0)) &&
        !strcontains(coalesce(local.nas_app_address, ":"), ":")
      )
      error_message = "nas.rtrox.io has no valid IPv4 app_address in inventory/hosts.yaml."
    }
  }
}
