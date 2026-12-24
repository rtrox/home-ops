stack {
  name        = "clusters/mini"
  description = "What the mini cluster needs from outside itself: its API record, its Cloudflare Tunnel, its volsync and CNPG off-site buckets on B2, its local buckets on Garage, and its nodes' NetBox entries"
  id          = "734e9e1e-effe-4582-9dd6-ed44ac0fb571"

  # Applied by CI on merge (terraform-apply.yaml). A plan with a destroy,
  # replace or forget, or a create of a TF_GATE_ON_CREATE type, waits for the
  # owner's approval in tofu-apply-gated; anything else applies straight away.
  tags = ["ci-apply"]

  # internal_records.tf and netbox.tf read the node list and addresses from
  # topf.yaml (and the site and prefix length from NetBox, #2920 phase C4;
  # not inventory/*.yaml any more), so a change must re-plan the stack. The
  # terraform workflows' `paths` don't include it, so a topf-only change is
  # planned only alongside a terraform or inventory change, or by the nightly
  # drift run. A NetBox edit of the mini-nodes prefix or its VLAN's prefix is
  # likewise planned by drift or the next plan of this stack.
  watch = [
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
