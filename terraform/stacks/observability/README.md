# observability

The healthchecks.io checks (`kristofferahl/healthchecksio`) and the Doppler
secrets that hold their ping URLs. Twelve checks, in `checks.tf`: `watchdog`,
`cnpg-offsite`, `doppler-export`, `kopia-offsite`, `tofu-state-copy`,
`netbox-export`, `netbox-discovery`, `tofu-drift`, `tofu-apply-approval`,
`ztnet-backup`, `pve-backup` and `pve-host-backup`. Each
alerts to the existing Discord and email integrations (`channels.tf`, looked up
by kind, taking the first of each; the account has one discord and one email
integration today). An unmatched kind fails the plan (postcondition on the data
source), because the provider silently drops empty channel ids.

## Where the ping URLs go

| Doppler | Secret | Read by |
| --- | --- | --- |
| `k8s-at-home/min` | `HEALTHCHECKS` (JSON: `watchdog_ping_url`, `cnpg_offsite_ping_url`, `doppler_export_ping_url`, `kopia_offsite_ping_url`, `tofu_state_copy_ping_url`, `netbox_export_ping_url`, `netbox_discovery_ping_url`) | the jobs' ExternalSecrets |
| `k8s-at-home/min-ci` | `HEALTHCHECKS_TF_DRIFT_PING_URL` | the `terraform-drift` workflow (via the read-only min-ci token in `tf-at-home/ci`) |
| `k8s-at-home/min-ci` | `HEALTHCHECKS_TF_APPROVAL_PING_URL` | the `terraform-apply` workflow (the same way): `/start` when a stack waits for approval, success when its apply jobs are over; alerts after 24 hours |
| `ansible/prd` | `ZTNET_BACKUP_PING_URL` | the ZTNet backup Ansible role |
| `ansible/prd` | `PVE_BACKUP_PING_URL` | the `proxmox` Ansible role (the host's notification webhooks) |
| `ansible/prd` | `PVE_HOST_BACKUP_PING_URL` | the `proxmox` Ansible role (the host's configuration backup) |

Ping URLs are secrets (anyone with one can ping the check), so they are in
this stack's state; CI plan jobs can decrypt state (accepted). The provider
doesn't mark `ping_url` sensitive, so a laptop `tofu plan` that replaces or
deletes a check, or `tofu state show`, prints ping URLs: never run those where
output is captured, since leaked URLs are why this stack exists.

## Cutover (phase 7)

The three oldest hand-made checks' ping URLs leaked in Nov 2026 and
healthchecks.io can't regenerate a ping URL, so every check is created fresh
(no imports). The first apply overwrites the hand-made `HEALTHCHECKS` value
(`doppler_secret` create sets the value regardless), so each job switches to
its new check at its next ExternalSecret refresh. Then:

1. Right after the apply, PAUSE the 8 old checks in the UI: once pings move
   they would alert (the old watchdog within about 10 minutes).
2. Confirm each new check got its first ping, and that the second plan after
   the apply is empty.
3. After a quiet day, the owner deletes the 8 old hand-made checks.

Slugs are left unset: the provider generates them from the name, so they may
duplicate the old checks' slugs while both exist. That is harmless: consumers
use the ping URL (it carries the check's UUID), and healthchecks.io allows
duplicate slugs.

## The ci key

`HEALTHCHECKSIO_API_KEY` in `tf-at-home` is a read-write key in prd, ci and
ci-apply (the owner's decision): the read-only key can't see ping URLs or
channels. So a PR plan job holds a key that can write checks, unlike the other
`ci` credentials. Accepted gap; the key only reaches this one project.

## If `tofu-apply-approval` stays down

It goes up again when the waiting run ends. If it's down with nothing waiting,
the success ping failed: ping the check by hand in the UI. While it is down, a
new wait can't alert.

## Adding a check

1. Add an entry to `local.checks` in `checks.tf`: `timeout` for a simple
   period, or `schedule` for a cron check (UTC unless it
   sets `timezone`), and `grace`, all in seconds.
2. Add its ping URL to the Doppler secret that its consumer reads
   (`doppler.tf`; a field of `HEALTHCHECKS` for a cluster job, or a new
   `doppler_secret`). A new key needs a note in `.taskfiles/doppler/notes.yaml`
   and, if CI reads it, a read-only token for that config.
