stack {
  name        = "ztnet"
  description = "The ZTNet controller's DigitalOcean droplet"
  id          = "872a367a-747b-489e-96ab-87fb4923f4fa"

  # Skipped by CI for now: the DigitalOcean token does not exist yet and
  # DIGITALOCEAN_TOKEN is not in tf-at-home/ci or ci-apply. It keeps the shared
  # state passphrase, so dropping the tag needs no re-encryption.
  #
  # Once the keys exist, move to ["ci-apply"]. No ci-apply-gated tag (and no
  # assert requiring it): a destroy or replace of the droplet gates dynamically
  # in tf-ci.sh, and so does a create of a type in TF_GATE_ON_CREATE; unlike a
  # router firewall change, nothing here can cut off the runner.
  tags = ["ci-skip"]
}

# What this stack needs generated (see terraform/terramate.tm.hcl).
globals {
  providers = ["digitalocean"]
}
