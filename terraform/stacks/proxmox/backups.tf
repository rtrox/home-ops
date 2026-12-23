# The nightly vzdump job: every VM on the host, to the NAS over NFS.
#
# Its result goes to healthchecks.io (check pve-backup) through Proxmox's
# notification webhooks, which Ansible sets up and which match this job's id
# (ansible/roles/proxmox, tasks/notifications.yaml).
#
# Made by hand in the UI and imported in Dec 2026, hence the id.
#
# Applied from the laptop, never by CI: Proxmox wants Datastore.Allocate on the
# backup storage to edit a job, and the ci-apply token leaves that out on
# purpose (ansible/roles/proxmox), because it can also delete backups. CI still
# plans it; a change here waits in tofu-apply-gated, and the job finds nothing
# left to do once the laptop apply is in.
resource "proxmox_backup_job" "nightly" {
  id       = "backup-b5a48ad7-c4cd"
  comment  = "Nightly VM backups to the NAS, managed by OpenTofu (terraform/stacks/proxmox)."
  enabled  = true
  schedule = "21:00"
  storage  = "truenas-nfs"

  # Every guest, so a new VM is backed up without an edit here. The templates
  # (under 1 GB a night) stay in on purpose: Proxmox drops a deleted guest's id
  # from the job's exclude list, so replacing a template would change the job
  # behind Terraform's back.
  all = true

  mode           = "snapshot"
  compress       = "zstd"
  notes_template = "{{guestname}}"

  # Per VM. Only guests the job still backs up are pruned: a removed VM's
  # backups stay on the NAS until someone deletes them (and join the new VM's
  # if its id is reused).
  prune_backups = {
    keep-daily   = "7"
    keep-weekly  = "4"
    keep-monthly = "3"
  }

  # A backup missed while the host was off is tried once, soon after it boots.
  # If the NAS isn't back by then, that try fails and the next is at 21:00.
  repeat_missed = true

  fleecing = {
    enabled = false
  }
  notification_mode = "notification-system"

  lifecycle {
    prevent_destroy = true
  }
}
