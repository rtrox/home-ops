stack {
  name        = "clusters/mini"
  description = "What the mini cluster needs from outside itself: its API record, its Cloudflare Tunnel, its volsync and CNPG off-site buckets on B2, its local buckets on Garage, and its nodes' NetBox entries"
  id          = "734e9e1e-effe-4582-9dd6-ed44ac0fb571"

  # Applied by CI on merge (terraform-apply.yaml). A plan with a destroy,
  # replace or forget, or a create of a TF_GATE_ON_CREATE type, waits for the
  # owner's approval in tofu-apply-gated; anything else applies straight away.
  tags = ["ci-apply"]

  # internal_records.tf and netbox.tf read these; a change must re-plan the
  # stack. topf.yaml is the node list netbox.tf checks the inventory against,
  # but the terraform workflows' `paths` don't include it, so a topf-only
  # change is planned only alongside an inventory or terraform change, or by
  # the nightly drift run.
  watch = [
    "/inventory/hosts.yaml",
    "/inventory/sites.yaml",
    "/clusters/mini/talos/topf.yaml",
  ]
}

# What this stack needs generated (see terraform/terramate.tm.hcl).
globals {
  providers      = ["backblaze", "cloudflare", "dns", "garage", "netbox"]
  doppler_writes = ["k8s-at-home/min"]

  # Its own Cloudflare token (foundation's mini_token.tf): Zone Read and DNS
  # Write on rtrox.io, Cloudflare Tunnel Write on the account.
  # NetBox (netbox.tf): the mini-stack token (write in prd and ci-apply, view
  # only in ci, the mini-stack-plan user), not the owner's admin token the
  # netbox stack uses.
  provider_keys = {
    cloudflare = "CLOUDFLARE_MINI_TOKEN"
    netbox     = "NETBOX_MINI_STACK_TOKEN"
  }
}
