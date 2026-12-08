stack {
  name        = "network-apartment"
  description = "The apartment MikroTik router"
  id          = "f0260977-0897-4ef9-a45b-55fa19ae486b"

  # Skipped by CI for now: no credentials exist yet (the RouterOS API users are
  # not made, and ROUTEROS_APARTMENT is not in tf-at-home/ci or ci-apply). It keeps
  # the shared state passphrase, so dropping the tag needs no re-encryption.
  #
  # Once the keys exist in tf-at-home/ci and ci-apply, swap the tag for
  # ["ci-apply", "ci-apply-gated"] (the assert below enforces the second). The
  # gated tag is REQUIRED: tf-ci.sh gates a stack on its own only when it reads
  # the hosts-at-home project, and these credentials live in tf-at-home, so
  # nothing else would gate a firewall change that can cut off the runner.
  tags = ["ci-skip"]

  # providers.tf reads the router's address from sites.yaml.
  watch = [
    "/inventory/sites.yaml",
  ]
}

assert {
  assertion = !tm_contains(terramate.stack.tags, "ci-apply") || tm_contains(terramate.stack.tags, "ci-apply-gated")
  message   = "network/apartment must be ci-apply-gated whenever it is ci-apply"
}

# What this stack needs generated (see terraform/terramate.tm.hcl).
globals {
  providers = []

  # The RouterOS provider's credentials can't come from its ROS_* environment
  # variables, so the login is one sensitive variable holding a JSON
  # {"username": ..., "password": ...}. The write user is in prd and ci-apply,
  # the read-only user in ci.
  secret_vars = {
    routeros_apartment = { project = "tf-at-home", key = "ROUTEROS_APARTMENT" }
  }
}
