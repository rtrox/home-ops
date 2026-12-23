# The static records of the INTERNAL zone rtrox.io (split horizon, migration
# phase 5), written into the hidden Knot primary (knot-primary.rtrox.io) over
# RFC 2136, signed with a TSIG key (hashicorp/dns provider; see the README's
# "Internal zone"). The public zone in Cloudflare is untouched: these are the
# answers internal clients get. Knot's journal is the source of truth (the zone
# file only seeds SOA and NS), and these records survive a restart because their
# types are in the Ansible role's zonefile-skip.
#
# Who owns which names (the split matters: Knot's update-owner hardening is
# going to enforce it):
#   this stack      host names (the inventory's dns_name, except the Proxmox
#                   VMs, plus ztnet), the apex, and the names under records_rtrox_io
#                   (mail, verification, DKIM, DMARC, Bluesky). See the README
#                   for the list.
#   truenas         the NAS's service names (*.nas: kopia, s3, garage-admin,
#                   metrics), truenas/internal_records.tf.
#   clusters/mini   mini (the API name), clusters/mini/internal_records.tf.
#   proxmox         the VMs' names and PTRs (runner, knot-primary, devvm),
#                   proxmox/dns.tf.
#   external-dns    every Kubernetes route's hostname and its registry TXT
#                   records (a later PR), except the apex: the Bluesky route is
#                   rtrox.io, so the internal external-dns must skip it (the
#                   annotation `external-dns.alpha.kubernetes.io/controller:
#                   none`, or a filter). min-int/min-ext come from k8s too.
#
# Host records come from inventory/hosts.yaml (stack.tm.hcl watches it), as the
# public host records in host_records.tf, proxmox and truenas do; there the
# address is the same private one the public record holds, so internal and
# public answers for a host agree. (The public zone keeps holding private
# addresses for them until the later cutover.)
#
# Not mirrored here: other zones' records, and Kubernetes route hostnames. The
# names other stacks publish in Cloudflare are written to Knot by those stacks
# (truenas: metrics.nas, kopia.nas, s3.nas, garage-admin.nas; clusters/mini:
# mini.rtrox.io), each name by one writer. See the README.
locals {
  internal_zone = "rtrox.io."
  internal_ttl  = 300 # the zone's own default

  # The Proxmox VMs: the vms group's own hosts plus those of each group listed
  # under vms.children, by inventory name, as the proxmox stack derives them
  # (vms.tf). That stack writes their A and PTR records (proxmox/dns.tf,
  # #2919), so they're left out here: each name has one writer.
  inventory_vm_names = toset(concat(
    keys(coalesce(try(local.inventory_hosts.all.children.vms.hosts, null), {})),
    flatten([for child in keys(coalesce(try(local.inventory_hosts.all.children.vms.children, null), {})) :
    keys(coalesce(try(local.inventory_hosts.all.children[child].hosts, null), {}))]),
  ))

  # Every inventory host except the VMs with an rtrox.io dns_name and an IPv4
  # address, keyed by that name. (inventory_all_hosts is host_records.tf's.)
  internal_inventory_hosts = {
    for name, h in local.inventory_all_hosts : h.dns_name => h.address
    if !contains(local.inventory_vm_names, name) && try(endswith(h.dns_name, ".rtrox.io") && h.dns_name != "rtrox.io", false) && try(h.address != null, false)
  }

  # Added by hand: ztnet is not in the inventory (a DigitalOcean droplet), its
  # address matches its public record (a public address, so it stays in
  # Cloudflare). (knot-primary, which has no dns_name, was added here until it
  # moved to the proxmox stack with the other VMs.)
  internal_extra_hosts = merge({
    "ztnet.rtrox.io" = cloudflare_dns_record.ztnet.content
    # The droplet's address on its own ZeroTier network, pinned by the
    # Ansible ztnet role (ztnet_self_zt_address): Prometheus scrapes its
    # node-exporter there. Internal only, under `zt` for ZeroTier addresses.
    "ztnet.zt.rtrox.io" = local.ztnet_zerotier_address
  })

  # Keep in step with ztnet_self_zt_address in ansible/roles/ztnet/defaults.
  ztnet_zerotier_address = "10.121.15.2"

  # A host's BMC (IPMI): `bmc_address` in hosts.yaml, named `<first label of
  # dns_name>-bmc.rtrox.io` (nas -> nas-bmc.rtrox.io). Forward record only: it
  # is deliberately not in internal_inventory_hosts, so it gets no PTR (that
  # needs the Knot role's tf-apply-reverse ACL to list it first, see
  # ansible/roles/knot/filter_plugins/knot.py). inventory/check.py refuses a
  # clash with another dns_name.
  internal_bmc_hosts = {
    for _, h in local.inventory_all_hosts :
    "${split(".", h.dns_name)[0]}-bmc.rtrox.io" => h.bmc_address
    if try(endswith(h.dns_name, ".rtrox.io") && h.dns_name != "rtrox.io", false) && try(h.bmc_address != null, false)
  }

  internal_hosts = merge(local.internal_inventory_hosts, local.internal_extra_hosts, local.internal_bmc_hosts)

  # The apex can't be a CNAME in Knot, and Bluesky's PDS answers at rtrox.io
  # (cluster-apps/mini/default/bluesky-pds), so the apex is an A record at
  # envoy-external. (Bluesky's own handle check needs only the _atproto TXT
  # below and an HTTPS answer at the apex.) At the move to the house, change
  # the site key to house, as for loki_lan_address.
  inventory_sites       = yamldecode(file("${path.module}/../../../inventory/sites.yaml"))
  internal_apex_address = local.inventory_sites.sites.apartment.loadbalancer_pools.mini.reserved["envoy-external"].address

  # records_rtrox_io (records.tf), grouped by owner name, as record sets. Names
  # are fully qualified there; Knot's are relative to the zone. Every record in
  # that list is mirrored, as nothing in it is public-only for an internal
  # client (an internal MTA or checker may look up the MX, SPF and DMARC; the
  # PDS looks up its own handle's _atproto): one list, so they can't drift.
  internal_txt = { for r in values(local.records_rtrox_io) : r.name => r.content... if r.type == "TXT" }
  internal_mx = {
    for r in values(local.records_rtrox_io) : r.name => {
      preference = r.priority
      exchange   = "${r.content}." # a fully qualified target
    }... if r.type == "MX"
  }
  internal_cname = { for r in values(local.records_rtrox_io) : r.name => "${r.content}." if r.type == "CNAME" }

  # Names the NS records of the zone point at (ansible/roles/knot
  # knot_zone_ns): their A records are the glue Knot warns is missing.
  internal_ns_targets = ["ns1.rtrox.io", "ns2.rtrox.io", "ns3.rtrox.io", "ns4.rtrox.io"]
}

# A BMC name equal to another host's would silently re-point that host's record
# (the merge above lets the BMC win). inventory/check.py refuses it too.
check "internal_bmc_names_distinct" {
  assert {
    condition = length(setintersection(
      toset(keys(local.internal_bmc_hosts)),
      toset(keys(merge(local.internal_inventory_hosts, local.internal_extra_hosts))),
    )) == 0
    error_message = "A <label>-bmc name (from a bmc_address in inventory/hosts.yaml) is also another host's name."
  }
}

check "internal_ns_glue" {
  assert {
    condition     = alltrue([for n in local.internal_ns_targets : contains(keys(local.internal_hosts), n)])
    error_message = "A name server of the internal zone (ns1, ns2, ns3, ns4) has no A record here: it's missing from the inventory, or has no dns_name or address."
  }
}

resource "dns_a_record_set" "internal_host" {
  for_each = local.internal_hosts

  zone      = local.internal_zone
  name      = trimsuffix(each.key, ".rtrox.io")
  addresses = [each.value]
  ttl       = local.internal_ttl
}

# rtrox.io. itself: no `name`.
resource "dns_a_record_set" "internal_apex" {
  zone      = local.internal_zone
  addresses = [local.internal_apex_address]
  ttl       = local.internal_ttl
}

resource "dns_txt_record_set" "internal" {
  for_each = local.internal_txt

  zone = local.internal_zone
  name = each.key == "rtrox.io" ? null : trimsuffix(each.key, ".rtrox.io")
  txt  = each.value
  ttl  = local.internal_ttl
}

resource "dns_mx_record_set" "internal" {
  for_each = local.internal_mx

  zone = local.internal_zone
  name = each.key == "rtrox.io" ? null : trimsuffix(each.key, ".rtrox.io")
  ttl  = local.internal_ttl

  dynamic "mx" {
    for_each = each.value
    content {
      preference = mx.value.preference
      exchange   = mx.value.exchange
    }
  }
}

resource "dns_cname_record" "internal" {
  for_each = local.internal_cname

  zone  = local.internal_zone
  name  = trimsuffix(each.key, ".rtrox.io")
  cname = each.value
  ttl   = local.internal_ttl
}
