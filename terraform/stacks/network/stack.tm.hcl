stack {
  name        = "network"
  description = "The two Mikrotik routers (RouterOS REST API) and the ZTNet droplet (DigitalOcean): imported unchanged, then managed (migration phase 6, #2555)"
  id          = "6b0f6a3e-2f0c-4d5e-9a41-7c1d8e5b3f92"

  # Tags: ci-apply (applied on merge) and ci-apply-gated (ANY change waits for
  # the owner's approval in tofu-apply-gated: a bad router apply locks the
  # owner out). ROUTEROS_TF_PLAN and DIGITALOCEAN_TOKEN exist in tf-at-home ci
  # and ci-apply, so CI plans and drift-checks the stack.
  tags = ["ci-apply", "ci-apply-gated"]

  # The routers' management addresses come from the inventory.
  watch = [
    "/inventory/sites.yaml",
  ]
}

# What this stack needs generated (see terraform/terramate.tm.hcl).
globals {
  providers = ["digitalocean", "netbox", "routeros"]

  # NetBox: the network-stack token (write in prd and ci-apply, view only in ci),
  # not the owner's admin token the netbox stack uses.
  provider_keys = { netbox = "NETBOX_NETWORK_STACK_TOKEN" }
}
