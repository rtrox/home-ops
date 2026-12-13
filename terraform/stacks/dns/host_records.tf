# Host records. The private-address hosts (ns1, ns2, avahi, unifi) live only in
# the internal zone now (internal_zone.tf); their public records are gone, so
# those names resolve only through the internal resolvers. The ZTNet droplet's
# public record stays here (it moves to the network stack in phase 6). Like
# records.tf: DNS-only, automatic TTL, fully qualified names.

# Every inventory host, from inventory/hosts.yaml, for the internal zone's host
# records (stack.tm.hcl watches the file).
locals {
  inventory_hosts = yamldecode(file("${path.module}/../../../inventory/hosts.yaml"))

  # Every host defined under any group, keyed by its inventory name. Parent
  # groups (pis, offline, vms) only list children, so each host is defined
  # once. (Filtered rather than coalesce(..., {}): the groups' hosts objects
  # have different attributes, so they don't share a type with {}.)
  inventory_all_hosts = merge([
    for group in values(local.inventory_hosts.all.children) :
    group.hosts if try(group.hosts, null) != null
  ]...)
}

# The DigitalOcean droplet running the ZTNet controller. Not in the inventory
# (it's on no site's network).
resource "cloudflare_dns_record" "ztnet" {
  zone_id = module.zone["rtrox.io"].zone_id
  name    = "ztnet.rtrox.io"
  type    = "A"
  content = "146.190.167.99"
  comment = "ZTNet Controller"
  proxied = false
  ttl     = 1
}
