# mini.rtrox.io in the INTERNAL zone rtrox.io (split horizon, migration phase
# 5): one A record per control-plane node, the name kubectl and talosctl reach
# the cluster's API by. It is written into the hidden Knot primary over RFC 2136
# (the dns stack's internal_zone.tf has the mechanism; its README, "Internal
# zone"), and exists only there: the public zone has no mini.rtrox.io. The
# nodes' own names (node01-03.mini) are the dns stack's. The addresses come from
# inventory/hosts.yaml, so renumbering a node is an inventory edit
# (stack.tm.hcl watches the file). A Knot outage fails this stack's plans
# (README, "Internal zone").
#
# Single writer: a name in the internal zone belongs to exactly one stack.
# hashicorp/dns 3.6.2's creates are additive (an update inserts and never
# replaces the RRset), so two stacks writing one name would silently merge their
# addresses and then flap.

locals {
  internal_zone = "rtrox.io."
  internal_ttl  = 300 # as the dns stack's internal records

  inventory_hosts = yamldecode(file("${path.module}/../../../../inventory/hosts.yaml"))

  # Every host defined under any group, keyed by its inventory name (as in the
  # dns stack's host_records.tf).
  inventory_all_hosts = merge([
    for group in values(local.inventory_hosts.all.children) :
    group.hosts if try(group.hosts, null) != null
  ]...)

  # Every mini node runs the control plane.
  api_record_name = "mini.rtrox.io"
  api_nodes       = ["node01.mini.rtrox.io", "node02.mini.rtrox.io", "node03.mini.rtrox.io"]
}

resource "dns_a_record_set" "internal_api" {
  zone      = local.internal_zone
  name      = trimsuffix(local.api_record_name, ".rtrox.io")
  addresses = sort([for n in local.api_nodes : local.inventory_all_hosts[n].address])
  ttl       = local.internal_ttl

  lifecycle {
    precondition {
      # A valid IPv4 address for every node: cidrhost parses it, and IPv6
      # (which it also parses) is excluded. A missing host doesn't evaluate.
      condition = alltrue([
        for n in local.api_nodes :
        can(cidrhost("${local.inventory_all_hosts[n].address}/32", 0)) &&
        !strcontains(try(local.inventory_all_hosts[n].address, ":"), ":")
      ])
      error_message = "A node in local.api_nodes is missing from inventory/hosts.yaml, or has no valid IPv4 address there. Fix the inventory, or remove the node from local.api_nodes."
    }
  }
}
