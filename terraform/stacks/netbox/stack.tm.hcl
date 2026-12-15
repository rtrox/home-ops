stack {
  name        = "netbox"
  description = "NetBox's own configuration: the tags and custom fields the tooling relies on, and one least-privilege user, group, permission and API token per writer (netbox-export, ansible-facts, netbox-discovery, netbox-discovery-cluster, netbox-network, ci-read, kea, ansible-inventory, network-stack, network-stack-plan), plus the cloud scaffolding (site, cluster, VM role) the network stack writes the ZTNet droplet into, with each token written to Doppler"
  id          = "bbecac0f-c3c1-440e-bfad-a7472c29b832"

  # Applied from the owner's laptop only: it needs the owner's NetBox admin
  # token, and its state holds the API tokens it mints. CI skips this stack
  # with `--no-tags laptop-only`. It has its own state passphrase
  # (TOFU_STATE_PASSPHRASE_LAPTOP), so CI can download the state but never
  # decrypt it.
  tags = ["laptop-only"]
}

# What this stack needs generated (see terraform/terramate.tm.hcl).
globals {
  # netbox: the admin token NETBOX_WRITE_TOKEN (tf-at-home/prd, made by hand in
  # the NetBox UI), against netbox_url.
  providers = ["netbox"]

  # The tokens' Doppler homes. The write tokens come from foundation. The
  # `ci-read` token goes to tf-at-home/ci and the `ansible-facts` token to
  # tf-at-home/prd (laptop only), both with the default Doppler provider (the
  # owner's token, as in foundation): tf-at-home has no write token.
  doppler_writes = ["ansible/prd", "k8s-at-home/min"]
}
