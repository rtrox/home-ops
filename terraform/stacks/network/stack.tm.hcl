stack {
  name        = "network"
  description = "The MikroTik routers (apartment and house) and the ZTNet DigitalOcean droplet"
  id          = "4cef4547-6eb4-4ea4-a052-7a78cdc73648"

  # Skipped by CI for now: no credentials exist yet (the RouterOS API users and
  # the DigitalOcean token are not made, and their Doppler keys are not in
  # tf-at-home/ci or ci-apply). It keeps the shared state passphrase, so
  # dropping the tag needs no re-encryption.
  #
  # Once the keys exist in tf-at-home/ci and ci-apply, swap the tag for
  # ["ci-apply", "ci-apply-gated"]. The gated tag is REQUIRED, not optional:
  # tf-ci.sh gates a stack on its own only when it reads the hosts-at-home
  # project, and these credentials live in tf-at-home, so nothing else would
  # gate a firewall change that can cut off the runner.
  tags = ["ci-skip"]

  # providers.tf reads the routers' addresses from sites.yaml.
  watch = [
    "/inventory/sites.yaml",
  ]
}

assert {
  assertion = !tm_contains(terramate.stack.tags, "ci-apply") || tm_contains(terramate.stack.tags, "ci-apply-gated")
  message   = "network must be ci-apply-gated whenever it is ci-apply"
}

# What this stack needs generated (see terraform/terramate.tm.hcl).
globals {
  providers = ["digitalocean"]

  # The RouterOS provider's credentials can't come from its ROS_* environment
  # variables (one set, two routers), so each router's login is one sensitive
  # variable holding a JSON {"username": ..., "password": ...}. The write user
  # is in prd and ci-apply, the read-only user in ci.
  secret_vars = {
    routeros_apartment = { project = "tf-at-home", key = "ROUTEROS_APARTMENT" }
    routeros_house     = { project = "tf-at-home", key = "ROUTEROS_HOUSE" }
  }
}
