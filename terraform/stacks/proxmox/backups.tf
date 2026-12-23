# The nightly vzdump job: every VM on the host, to the NAS over NFS.
#
# Made by hand in the UI before this stack, so it is imported (delete the
# import block after the first apply).
#
# Applied from the laptop, never by CI: Proxmox wants Datastore.Allocate on the
# backup storage to edit a job, and the ci-apply token leaves that out on
# purpose (ansible/roles/proxmox), because it can also delete backups. CI still
# plans it; a change here waits in tofu-apply-gated, and the job finds nothing
# left to do once the laptop apply is in.
import {
  to = proxmox_backup_job.nightly
  id = "backup-b5a48ad7-c4cd"
}

resource "proxmox_backup_job" "nightly" {
  id       = "backup-b5a48ad7-c4cd"
  comment  = "Nightly VM backups to the NAS, managed by OpenTofu (terraform/stacks/proxmox)."
  enabled  = true
  schedule = "21:00"
  storage  = "truenas-nfs"

  # Every guest, so a new VM is backed up without an edit here. The templates
  # are left out: this stack rebuilds them from pinned images.
  all = true
  exclude = [
    tostring(proxmox_virtual_environment_vm.debian13_template.vm_id),
    tostring(proxmox_virtual_environment_vm.devvm_template.vm_id),
  ]

  mode           = "snapshot"
  compress       = "zstd"
  notes_template = "{{guestname}}"

  # Per VM. Only guests the job still backs up are pruned: a removed VM's
  # backups stay on the NAS until someone deletes them.
  prune_backups = {
    keep-daily   = "7"
    keep-weekly  = "4"
    keep-monthly = "3"
  }

  # Run a backup missed while the host was off, once it is back up.
  repeat_missed = true

  fleecing = {
    enabled = false
  }
  notification_mode = "notification-system"

  lifecycle {
    prevent_destroy = true
  }
}
