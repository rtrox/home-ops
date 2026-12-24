# The ping URLs are secrets (anyone with one can ping the check). They are in
# this stack's state too; CI plan jobs can decrypt state (accepted).

# k8s-at-home/min HEALTHCHECKS: one JSON secret, the field names are what the
# consumers read (don't rename). The first apply overwrites the hand-made value
# (doppler_secret create sets the value regardless), switching every job to the
# new checks at its next ExternalSecret refresh.
resource "doppler_secret" "healthchecks" {
  provider = doppler.k8s_at_home_min

  project = "k8s-at-home"
  config  = "min"
  name    = "HEALTHCHECKS"
  value = sensitive(jsonencode({
    watchdog_ping_url         = healthchecksio_check.check["watchdog"].ping_url
    cnpg_offsite_ping_url     = healthchecksio_check.check["cnpg-offsite"].ping_url
    doppler_export_ping_url   = healthchecksio_check.check["doppler-export"].ping_url
    kopia_offsite_ping_url    = healthchecksio_check.check["kopia-offsite"].ping_url
    tofu_state_copy_ping_url  = healthchecksio_check.check["tofu-state-copy"].ping_url
    netbox_export_ping_url    = healthchecksio_check.check["netbox-export"].ping_url
    netbox_discovery_ping_url = healthchecksio_check.check["netbox-discovery"].ping_url
  }))
}

# The terraform-drift workflow reads it through the min-ci token in tf-at-home/ci.
resource "doppler_secret" "tf_drift_ping_url" {
  provider = doppler.k8s_at_home_min_ci

  project = "k8s-at-home"
  config  = "min-ci"
  name    = "HEALTHCHECKS_TF_DRIFT_PING_URL"
  value   = sensitive(healthchecksio_check.check["tofu-drift"].ping_url)
}

# The terraform-apply workflow reads it the same way.
resource "doppler_secret" "tf_approval_ping_url" {
  provider = doppler.k8s_at_home_min_ci

  project = "k8s-at-home"
  config  = "min-ci"
  name    = "HEALTHCHECKS_TF_APPROVAL_PING_URL"
  value   = sensitive(healthchecksio_check.check["tofu-apply-approval"].ping_url)
}

# Read by the ZTNet backup role's job (Ansible).
resource "doppler_secret" "ztnet_backup_ping_url" {
  provider = doppler.ansible_prd

  project = "ansible"
  config  = "prd"
  name    = "ZTNET_BACKUP_PING_URL"
  value   = sensitive(healthchecksio_check.check["ztnet-backup"].ping_url)
}

# Read by the proxmox role (Ansible), which gives it to the host's webhooks.
resource "doppler_secret" "pve_backup_ping_url" {
  provider = doppler.ansible_prd

  project = "ansible"
  config  = "prd"
  name    = "PVE_BACKUP_PING_URL"
  value   = sensitive(healthchecksio_check.check["pve-backup"].ping_url)
}

# Read by the proxmox role (Ansible) for the host's configuration backup job.
resource "doppler_secret" "pve_host_backup_ping_url" {
  provider = doppler.ansible_prd

  project = "ansible"
  config  = "prd"
  name    = "PVE_HOST_BACKUP_PING_URL"
  value   = sensitive(healthchecksio_check.check["pve-host-backup"].ping_url)
}
