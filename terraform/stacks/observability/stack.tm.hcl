stack {
  name        = "observability"
  description = "healthchecks.io checks (dead-man's switches and job pings) and the Doppler secrets holding their ping URLs"
  id          = "f59c86a9-fb2b-4ea4-9dbe-0dd02e70e76a"

  # ci-apply: CI plans it on PRs and applies it on merge, ungated (a destroy or
  # replace of a check still waits for approval: the dynamic gate). The
  # healthchecks.io API key in tf-at-home/ci is read-write (see the README).
  # Ping URLs are written to Doppler, so they are in this stack's state.
  tags = ["ci-apply"]
}

# What this stack needs generated (see terraform/terramate.tm.hcl).
globals {
  providers = ["healthchecksio"]

  # HEALTHCHECKS (min), HEALTHCHECKS_TF_DRIFT_PING_URL and
  # HEALTHCHECKS_TF_APPROVAL_PING_URL (min-ci), ZTNET_BACKUP_PING_URL,
  # PVE_BACKUP_PING_URL and PVE_HOST_BACKUP_PING_URL (ansible/prd). ci holds
  # read-only tokens under the same key names.
  doppler_writes = ["k8s-at-home/min", "k8s-at-home/min-ci", "ansible/prd"]
}
