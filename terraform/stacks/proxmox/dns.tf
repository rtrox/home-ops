# The VMs' records in the INTERNAL zone rtrox.io and the apartment's reverse
# zones (#2919): the stack that creates a machine also writes its names, as
# truenas and clusters/mini do (their internal_records.tf). Written into the
# hidden Knot primary over RFC 2136 with the tf-apply TSIG key (tf-plan in CI's
# read-only plans); the dns stack's README, "Internal zone", has the mechanism
# and the ACLs. The dns stack leaves these hosts out, so each name has one
# writer: hashicorp/dns's creates are additive, so two writers of one name
# would merge their addresses.
#
# Which VMs: every host of the inventory's vms group (inventory_vm_hosts in
# vms.tf) with an address, keyed by its rtrox.io dns_name, or by its inventory
# name when it has none (knot-primary), by the same rule as the dns stack used
# and the Knot role's filter still uses (knot_static_ptr_extra_hosts lists
# knot-primary), so the PTR names agree with the tf-apply-reverse ACL.
#
# PTRs: for a VM whose address lies in one of the apartment's reverse zones
# (one per VLAN /16 in sites.yaml, as the dns stack derives them). Knot lets
# tf-apply write a PTR only at the names the knot role lists (ACL
# tf-apply-reverse, from inventory/hosts.yaml by filter_plugins/knot.py), so
# apply the Knot role before a new VM's first apply here, or its PTR gets
# NOTAUTH. Unlike the dns stack, this doesn't skip the /24s Kea writes PTRs for:
# `task inventory:check` refuses a static address there, and the ACL lacks such
# a name, so a VM there would fail its apply loudly rather than collide with
# Kea.
#
# Knot answers only the runner, so every plan of this stack now reads Knot: an
# outage of knot-primary fails CI's plans of the stack that rebuilds it. From
# the laptop, exclude these records (README, "Laptop plans").
locals {
  dns_zone = "rtrox.io."
  dns_ttl  = 300 # the zone's default, as the dns stack's records

  vm_dns_records = {
    for name, h in local.inventory_vm_hosts : coalesce(try(h.dns_name, null), name) => h.address
    if endswith(coalesce(try(h.dns_name, null), name), ".rtrox.io") && try(h.address != null, false)
  }

  dns_reverse_zones = toset([
    for v in values(local.inventory_sites.sites.apartment.vlans) :
    format("%s.%s.in-addr.arpa.", split(".", v.cidr)[1], split(".", v.cidr)[0])
  ])

  # Keyed by address, as the dns stack's PTRs were. name: the owner relative to
  # the zone ("30.1" for 172.21.1.30).
  vm_ptr_records = {
    for fqdn, address in local.vm_dns_records : address => {
      zone = format("%s.%s.in-addr.arpa.", split(".", address)[1], split(".", address)[0])
      name = format("%s.%s", split(".", address)[3], split(".", address)[2])
      ptr  = "${fqdn}."
    }
    if contains(local.dns_reverse_zones, format("%s.%s.in-addr.arpa.", split(".", address)[1], split(".", address)[0]))
  }
}

resource "dns_a_record_set" "vm" {
  for_each = local.vm_dns_records

  zone      = local.dns_zone
  name      = trimsuffix(each.key, ".rtrox.io")
  addresses = [each.value]
  ttl       = local.dns_ttl
}

resource "dns_ptr_record" "vm" {
  for_each = local.vm_ptr_records

  zone = each.value.zone
  name = each.value.name
  ptr  = each.value.ptr
  ttl  = local.dns_ttl
}

# One-off: the records the dns stack wrote until #2919 (it forgets them in the
# same merge, dns/vm_records_handoff.tf). Import IDs are the records' fully
# qualified names. Listed by name, not for_each over the locals, so a new VM is
# created, never imported. Delete them together with dns/vm_records_handoff.tf,
# and only once both stacks plan "No changes" on main.
import {
  to = dns_a_record_set.vm["runner.rtrox.io"]
  id = "runner.rtrox.io."
}

import {
  to = dns_a_record_set.vm["knot-primary.rtrox.io"]
  id = "knot-primary.rtrox.io."
}

import {
  to = dns_a_record_set.vm["devvm.rtrox.io"]
  id = "devvm.rtrox.io."
}

import {
  to = dns_ptr_record.vm["172.21.1.30"]
  id = "30.1.21.172.in-addr.arpa."
}

import {
  to = dns_ptr_record.vm["172.21.1.31"]
  id = "31.1.21.172.in-addr.arpa."
}

import {
  to = dns_ptr_record.vm["172.21.99.5"]
  id = "5.99.21.172.in-addr.arpa."
}
