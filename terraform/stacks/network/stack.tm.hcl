stack {
  name        = "network"
  description = "The two Mikrotik routers (RouterOS REST API) and the ZTNet droplet (DigitalOcean): imported unchanged, then managed (migration phase 6, #2555)"
  id          = "6b0f6a3e-2f0c-4d5e-9a41-7c1d8e5b3f92"

  # Target tags: ci-apply (applied on merge) and ci-apply-gated (ANY change
  # waits for the owner's approval in tofu-apply-gated: a bad router apply
  # locks the owner out). ci-skip is TEMPORARY: CI would fail on the missing
  # ROUTEROS_TF_PLAN / DIGITALOCEAN_TOKEN keys in tf-at-home ci and ci-apply
  # (tf_export_provider_env stops on a missing key), so CI plans, applies and
  # drift-checks nothing here until the owner has made them. Drop ci-skip in
  # the PR that adds the first import (README.md).
  tags = ["ci-apply", "ci-apply-gated", "ci-skip"]

  # The routers' management addresses come from the inventory.
  watch = [
    "/inventory/sites.yaml",
  ]
}

# What this stack needs generated (see terraform/terramate.tm.hcl).
globals {
  providers = ["digitalocean", "routeros"]
}
