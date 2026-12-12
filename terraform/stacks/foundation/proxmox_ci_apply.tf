# CI's credentials for the proxmox stack (terraform/stacks/proxmox), moving to
# ci-apply. Foundation mints them; the stack and CI only read them. (The stack
# has no Cloudflare provider any more; its ACME plugin's token is
# pve_acme_token.tf's.)
#
# - DOPPLER_HOSTS_TOKEN (tf-at-home/ci-apply): a read-only service token for
#   hosts-at-home/ci-apply, where Ansible writes the Proxmox API token CI's
#   applies use. Named as .github/workflows/terraform-apply.yaml's header and
#   tf_read_credentials expect.

# Read-only: the apply job only reads the Proxmox API token. A new token is
# created before the old one is revoked.
resource "doppler_service_token" "hosts_apply_read" {
  project = local.doppler_config_ref["hosts-at-home/ci-apply"].project
  config  = local.doppler_config_ref["hosts-at-home/ci-apply"].name
  name    = "ci-apply-read"
  access  = "read"

  lifecycle {
    create_before_destroy = true
  }
}

resource "doppler_secret" "ci_apply_hosts_ci_apply_token" {
  project = "tf-at-home"
  config  = doppler_config.this["tf-at-home/ci-apply"].name
  name    = "DOPPLER_HOSTS_TOKEN"
  value   = doppler_service_token.hosts_apply_read.key
}
