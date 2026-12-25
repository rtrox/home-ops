# mini.rtrox.io in the INTERNAL zone rtrox.io (split horizon, migration phase
# 5): one A record per control-plane node, the name kubectl and talosctl reach
# the cluster's API by. It is written into the hidden Knot primary over RFC 2136
# (the dns stack's internal_zone.tf has the mechanism; its README, "Internal
# zone"), and exists only there: the public zone has no mini.rtrox.io. The
# nodes' own names (node01-03.mini) are the dns stack's. The addresses are the
# control-plane nodes' ips in clusters/mini/talos/topf.yaml (local.topf_nodes,
# netbox.tf; #2920 phase C4, from the frozen inventory/hosts.yaml before), so
# renumbering a node is a topf edit. The terraform workflows' `paths` leave
# that file out, so a topf-only merge applies nothing: the next terraform
# merge plans the change and waits for approval (README). This record reads
# nothing from NetBox. A Knot outage fails this stack's plans
# (README, "Internal zone").
#
# Single writer: a name in the internal zone belongs to exactly one stack.
# hashicorp/dns 3.6.2's creates are additive (an update inserts and never
# replaces the RRset), so two stacks writing one name would silently merge their
# addresses and then flap.

locals {
  internal_zone = "rtrox.io."
  internal_ttl  = 300 # as the dns stack's internal records

  # topf's control-plane nodes (every mini node runs the control plane).
  api_record_name = "mini.rtrox.io"
  api_nodes       = sort([for h, n in local.topf_nodes : h if try(n.role, null) == "control-plane"])
}

resource "dns_a_record_set" "internal_api" {
  zone      = local.internal_zone
  name      = trimsuffix(local.api_record_name, ".rtrox.io")
  addresses = sort([for n in local.api_nodes : try(local.topf_nodes[n].ip, "no ip")])
  ttl       = local.internal_ttl

  lifecycle {
    precondition {
      # Every node is a control-plane node (so a role edit can't silently drop
      # one from the record), with a valid IPv4 address:
      # cidrhost parses it, and IPv6 (which it also parses) is excluded.
      condition = length(local.api_nodes) == local.mini_node_count && alltrue([
        for n in local.api_nodes :
        can(cidrhost("${local.topf_nodes[n].ip}/32", 0)) &&
        !strcontains(local.topf_nodes[n].ip, ":")
      ])
      error_message = "clusters/mini/talos/topf.yaml must list exactly ${local.mini_node_count} control-plane nodes, each with a valid IPv4 ip."
    }
  }
}
