# The TSIG keys of the internal DNS zone (rtrox.io), migration phase 5. The
# zone's primary is a hidden Knot on a Proxmox VM (knot-primary.rtrox.io,
# configured by an Ansible role); this stack makes the keys and writes
# each one to the Doppler config its consumer reads (only foundation mints
# credentials). A key is HMAC-SHA256 over 32 random bytes, base64.
#
# Key (Knot name)  Rights on the zone                          Consumers
# external-dns     update + transfer (AXFR, to list the zone)  external-dns in mini
# transfer         transfer only                               Knot secondaries (Ansible: ns1,
#                                                              ns2, ns3, ns4; in mini: from min-ci)
# tf-apply         update                                      the dns stack's applies
# tf-plan          query only (signed reads, no AXFR)          the dns stack's CI plans
# kea-ddns         update: only A/AAAA/DHCID/TXT under         Kea DHCP-DDNS on ns3/ns4 (Ansible,
#                  apt.rtrox.io, and PTR/DHCID/TXT under the   a later role, issue #2556)
#                  DHCP pools' reverse /24s (172.20-23)
#
# The rights are Knot's ACLs (the Ansible Knot role); a key grants nothing by
# itself. A signed query is allowed by ANY ACL entry whose key and address
# match, and gets NOTAUTH when none does; the hashicorp/dns provider signs its
# reads, so `tf-plan` needs its own entry, `key: tf-plan, action: query` (from
# the runner). `tf-apply`'s entry (update, from the runner) already covers its
# own reads. The primary needs all five keys to verify them.
#
# Destinations (Doppler project/config: key):
#   ansible/prd:        KNOT_TSIG, a JSON object keyed by Knot name, each
#                       {name, algorithm, secret} (all five, read by the Knot
#                       role on the primary VM);
#                       KNOT_TRANSFER_TSIG, {name, algorithm, secret} (the transfer
#                       key only, for the Ansible secondaries);
#                       KEA_DDNS_TSIG, {name, algorithm, secret} (the kea-ddns key
#                       only, for the future Kea role on ns3/ns4)
#   k8s-at-home/min-ci: EXTERNAL_DNS_TSIG, {name, algorithm, secret} (external-dns);
#                       KNOT_TRANSFER_TSIG, the same transfer key (the in-cluster
#                       Knot secondary)
#   tf-at-home/prd and tf-at-home/ci-apply: DNS_UPDATE_KEYNAME, _KEYALGORITHM,
#                       _KEYSECRET for tf-apply
#   tf-at-home/ci:      the same three names for tf-plan
# min-ci and ansible/prd are readable by CI plan jobs: an accepted gap.
#
# The DNS_UPDATE_* names are the environment variables the hashicorp/dns
# provider reads, so a later `provider_env` row per name exports them from each
# config (plans read ci, applies ci-apply, the laptop prd). The provider wants
# the key name as an FQDN, so these end in a dot; Knot's names do not.
#
# Rotating a key: see MIGRATION.md ("Rotating a TSIG key").
locals {
  tsig_algorithm = "hmac-sha256"

  tsig_keys = toset(["external-dns", "transfer", "tf-apply", "tf-plan", "kea-ddns"])

  # Knot's key name -> {name, algorithm, secret}.
  tsig = {
    for k in local.tsig_keys : k => {
      name      = k
      algorithm = local.tsig_algorithm
      secret    = random_bytes.tsig[k].base64
    }
  }

  # tf-at-home config -> the key its stack reads: tf-apply for the laptop and
  # applies, tf-plan for CI plans.
  tsig_dns_provider_key = {
    "prd"      = "tf-apply"
    "ci-apply" = "tf-apply"
    "ci"       = "tf-plan"
  }

  # "config/VARIABLE" -> config and variable. Only these are for_each keys: the
  # values are sensitive, so they are looked up in the resource.
  tsig_dns_provider_vars = merge([
    for config, key in local.tsig_dns_provider_key : {
      for v in ["KEYNAME", "KEYALGORITHM", "KEYSECRET"] : "${config}/${v}" => {
        config   = config
        key      = key
        variable = v
      }
    }
  ]...)
}

resource "random_bytes" "tsig" {
  for_each = local.tsig_keys

  length = 32
}

resource "doppler_secret" "tsig_knot" {
  project = local.doppler_config_ref["ansible/prd"].project
  config  = local.doppler_config_ref["ansible/prd"].name
  name    = "KNOT_TSIG"
  value   = jsonencode(local.tsig)
}

resource "doppler_secret" "tsig_external_dns" {
  project = local.doppler_config_ref["k8s-at-home/min-ci"].project
  config  = local.doppler_config_ref["k8s-at-home/min-ci"].name
  name    = "EXTERNAL_DNS_TSIG"
  value   = jsonencode(local.tsig["external-dns"])
}

resource "doppler_secret" "tsig_transfer_ansible" {
  project = local.doppler_config_ref["ansible/prd"].project
  config  = local.doppler_config_ref["ansible/prd"].name
  name    = "KNOT_TRANSFER_TSIG"
  value   = jsonencode(local.tsig["transfer"])
}

resource "doppler_secret" "tsig_kea_ddns_ansible" {
  project = local.doppler_config_ref["ansible/prd"].project
  config  = local.doppler_config_ref["ansible/prd"].name
  name    = "KEA_DDNS_TSIG"
  value   = jsonencode(local.tsig["kea-ddns"])
}

resource "doppler_secret" "tsig_transfer_min_ci" {
  project = local.doppler_config_ref["k8s-at-home/min-ci"].project
  config  = local.doppler_config_ref["k8s-at-home/min-ci"].name
  name    = "KNOT_TRANSFER_TSIG"
  value   = jsonencode(local.tsig["transfer"])
}

# 3 configs x 3 variables.
resource "doppler_secret" "tsig_dns_provider" {
  for_each = local.tsig_dns_provider_vars

  project = local.doppler_config_ref["tf-at-home/${each.value.config}"].project
  config  = local.doppler_config_ref["tf-at-home/${each.value.config}"].name
  name    = "DNS_UPDATE_${each.value.variable}"
  value = {
    KEYNAME      = "${each.value.key}."
    KEYALGORITHM = local.tsig_algorithm
    KEYSECRET    = local.tsig[each.value.key].secret
  }[each.value.variable]
}
