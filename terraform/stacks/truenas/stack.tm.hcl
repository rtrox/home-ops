stack {
  name        = "truenas"
  description = "The two TrueNAS hosts' A records, the main TrueNAS's cloud-sync B2 bucket and Cloud Sync task (the key is foundation's), Garage (S3), the Kopia repository server and its nightly B2 off-site copy (bucket and the job secret; the B2 keys are foundation's), the NAS ingress (Traefik, TLS for Kopia and Garage's S3 and admin APIs) and the NAS exporters (smartctl and node) on the main TrueNAS"
  id          = "b971bcc6-8fdc-431f-9266-ca7eb58d9ffb"

  # Applied by CI on merge (terraform-apply.yaml), like dns. A plan with a
  # destroy, replace or forget, or a create of truenas_cloud_sync
  # (TF_GATE_ON_CREATE), waits for the owner's approval in tofu-apply-gated.
  # Laptop-only until Nov 2026 (README.md, "In CI").
  tags = ["ci-apply"]

  # The NAS's address comes from it (the internal `*.nas` names in
  # internal_records.tf). An address edit, such as the NAS's renumber at its
  # move (`moves_to`), changes those records at the next apply.
  watch = [
    "/inventory/hosts.yaml",
  ]
}

# What this stack needs generated (see terraform/terramate.tm.hcl).
globals {
  # TODO: drop "cloudflare" and provider_keys once the destroys are applied
  # (#2531 follow-up), with foundation's CLOUDFLARE_TRUENAS_TOKEN. Until then
  # state still holds the cloudflare_dns_record resources, so the provider
  # must stay configured.
  providers      = ["backblaze", "cloudflare", "dns", "garage", "truenas"]
  provider_keys  = { cloudflare = "CLOUDFLARE_TRUENAS_TOKEN" }
  doppler_writes = ["hosts-at-home/prd", "k8s-at-home/min-ci"]

  # The NAS ingress Traefik's DNS-01 token (nas_ingress.tf; Kopia's name is
  # historical), made by foundation (kopia_acme_token.tf) and written to
  # tf-at-home prd, ci and ci-apply, the real token in all three: it's part of
  # the app's compose, so plans must see the applied value.
  #
  # The two B2 keys this stack hands on, made by foundation (b2_keys.tf; no
  # stack CI applies creates B2 keys), as JSON {application_key_id,
  # application_key} in tf-at-home prd, ci and ci-apply: the kopia-offsite
  # job's (written into KOPIA_OFFSITE; real in all three) and the Cloud Sync
  # key (written to TrueNAS; ci holds the real key ID and a placeholder key).
  secret_vars = {
    kopia_acme_cloudflare_token = { project = "tf-at-home", key = "CLOUDFLARE_KOPIA_ACME_TOKEN" }
    kopia_offsite_b2_key        = { project = "tf-at-home", key = "KOPIA_OFFSITE_B2_KEY" }
    truenas_backup_b2_key       = { project = "tf-at-home", key = "TRUENAS_BACKUP_B2_KEY" }
  }
}
