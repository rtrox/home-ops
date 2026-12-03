# CI's credentials for the clusters/mini stack (terraform/stacks/clusters/mini,
# README.md "Before tagging this stack ci-apply"). The real Cloudflare token
# goes to ci-apply (the read-only one is in ci, ci_readonly.tf); Doppler gets a
# token each for plans and applies, under the key the stack's
# _provider_env.json reads (local.doppler_write_tokens["k8s-at-home/min"]).
#
# A known gap, accepted (owner's call, Dec 2026): the stack writes its secrets
# to k8s-at-home/min, which holds every mini app's secrets, so every PR plan
# job can read them (the plan token is read-only). Not split into a config of
# its own.
locals {
  mini_doppler_token_key = local.doppler_write_tokens["k8s-at-home/min"]
}

resource "doppler_secret" "mini_token_ci_apply" {
  project = "tf-at-home"
  config  = doppler_config.this["tf-at-home/ci-apply"].name
  name    = "CLOUDFLARE_MINI_TOKEN"
  value   = cloudflare_api_token.mini.value
}

resource "doppler_service_token" "min_plan" {
  project = local.doppler_config_ref["k8s-at-home/min"].project
  config  = local.doppler_config_ref["k8s-at-home/min"].name
  name    = "ci-plan-read"
  access  = "read"

  lifecycle {
    create_before_destroy = true
  }
}

resource "doppler_secret" "ci_min_token" {
  project = "tf-at-home"
  config  = "ci"
  name    = local.mini_doppler_token_key
  value   = doppler_service_token.min_plan.key
}

resource "doppler_service_token" "min_apply" {
  project = local.doppler_config_ref["k8s-at-home/min"].project
  config  = local.doppler_config_ref["k8s-at-home/min"].name
  name    = "ci-apply-write"
  access  = "read/write"

  lifecycle {
    create_before_destroy = true
  }
}

resource "doppler_secret" "ci_apply_min_token" {
  project = "tf-at-home"
  config  = doppler_config.this["tf-at-home/ci-apply"].name
  name    = local.mini_doppler_token_key
  value   = doppler_service_token.min_apply.key
}
