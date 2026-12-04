# mini.rtrox.io in the INTERNAL zone rtrox.io (split horizon, migration phase
# 5): the same three control-plane addresses as the public records
# (api_records.tf), as one record set, written into the hidden Knot primary over
# RFC 2136 (the dns stack's internal_zone.tf has the mechanism; its README,
# "Internal zone"). The nodes' own names (node01-03.mini) are the dns stack's.
# The addresses are api_records.tf's, so the two zones can't drift. A Knot
# outage fails this stack's plans (README, "Internal zone").
#
# Single writer: a name in the internal zone belongs to exactly one stack.
# hashicorp/dns 3.6.2's creates are additive (an update inserts and never
# replaces the RRset), so two stacks writing one name would silently merge their
# addresses and then flap.

locals {
  internal_zone = "rtrox.io."
  internal_ttl  = 300 # as the dns stack's internal records
}

resource "dns_a_record_set" "internal_api" {
  zone      = local.internal_zone
  name      = trimsuffix(local.api_record_name, ".rtrox.io")
  addresses = sort([for r in cloudflare_dns_record.api : r.content])
  ttl       = local.internal_ttl
}
