stack {
  name        = "dns"
  description = "Cloudflare zones, their WAF rulesets, zone-level records (mail, verification) and parked host records"
  id          = "b7d34ba7-742f-4a0a-89e1-84f3eb05385b"

  # Applied by CI on merge (terraform-apply.yaml). A plan with a destroy,
  # replace or forget waits for the owner's approval in tofu-apply-gated;
  # anything else applies straight away.
  tags = ["ci-apply"]

  # host_records.tf and internal_zone.tf read them; an inventory change must
  # re-plan the stack. (sites.yaml: the apex's address, envoy-external's.)
  # Changing the address or dns_name of ns1, ns2, avahi or unifi in
  # inventory/hosts.yaml updates their public A record on merge, ungated. A
  # removed or renamed host fails a precondition instead. Any inventory host's
  # change also updates its record in the internal zone (internal_zone.tf).
  watch = [
    "/inventory/hosts.yaml",
    "/inventory/sites.yaml",
  ]
}

# What this stack needs generated (see terraform/terramate.tm.hcl).
globals {
  # dns: the internal zone's records (internal_zone.tf), over RFC 2136.
  providers = ["cloudflare", "dns"]

  # Its own Cloudflare token (foundation's dns_token.tf): Zone Read/Write,
  # DNS Write, Zone WAF Write and Zone Settings Write on the account's zones, nothing else. In
  # tf-at-home/ci the same key holds the read-only CI token.
  provider_keys = { cloudflare = "CLOUDFLARE_DNS_TOKEN" }

  # The generated passwords (passwords.tf): the Ansible plays' in ansible/prd,
  # and the apartment Valkey password again for Blocky in mini. The read-only
  # tokens in tf-at-home/ci plan; ci-apply and prd hold the read/write ones.
  doppler_writes = ["ansible/prd", "k8s-at-home/min-ci"]
}
