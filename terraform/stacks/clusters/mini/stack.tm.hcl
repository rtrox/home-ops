stack {
  name        = "clusters/mini"
  description = "What the mini cluster needs from outside itself: its API record, its Cloudflare Tunnel, its volsync and CNPG off-site buckets on B2, and its local buckets on Garage"
  id          = "734e9e1e-effe-4582-9dd6-ed44ac0fb571"

  # Applied by CI on merge (terraform-apply.yaml). A plan with a destroy,
  # replace or forget, or a create of a TF_GATE_ON_CREATE type, waits for the
  # owner's approval in tofu-apply-gated; anything else applies straight away.
  tags = ["ci-apply"]

  # api_records.tf reads it; an inventory change must re-plan the stack.
  watch = [
    "/inventory/hosts.yaml",
  ]
}

# What this stack needs generated (see terraform/terramate.tm.hcl).
globals {
  providers      = ["backblaze", "cloudflare", "dns", "garage"]
  doppler_writes = ["k8s-at-home/min"]

  # Its own Cloudflare token (foundation's mini_token.tf): Zone Read and DNS
  # Write on rtrox.io, Cloudflare Tunnel Write on the account.
  provider_keys = { cloudflare = "CLOUDFLARE_MINI_TOKEN" }
}
