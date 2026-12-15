# observability

The healthchecks.io checks (`kristofferahl/healthchecksio`) and the Doppler
secrets that hold their ping URLs. Nine checks, in `checks.tf`: `watchdog`,
`cnpg-offsite`, `doppler-export`, `kopia-offsite`, `tofu-state-copy`,
`netbox-export`, `netbox-discovery`, `tofu-drift` and `ztnet-backup`. Each
alerts to the existing Discord and email integrations (`channels.tf`, looked up
by kind: a missing kind fails the plan, since an empty id isn't a UUID).

## Where the ping URLs go

| Doppler | Secret | Read by |
| --- | --- | --- |
| `k8s-at-home/min` | `HEALTHCHECKS` (JSON: `watchdog_ping_url`, `cnpg_offsite_ping_url`, `doppler_export_ping_url`, `kopia_offsite_ping_url`, `tofu_state_copy_ping_url`, `netbox_export_ping_url`, `netbox_discovery_ping_url`) | the jobs' ExternalSecrets |
| `k8s-at-home/min-ci` | `HEALTHCHECKS_TF_DRIFT_PING_URL` | the `terraform-drift` workflow (via the read-only min-ci token in `tf-at-home/ci`) |
| `ansible/prd` | `ZTNET_BACKUP_PING_URL` | the ZTNet backup Ansible role |

Ping URLs are secrets (anyone with one can ping the check), so they are in
this stack's state; CI plan jobs can decrypt state (accepted).

## Cutover (phase 7)

The three oldest hand-made checks' ping URLs leaked in Nov 2026 and
healthchecks.io can't regenerate a ping URL, so every check is created fresh
(no imports). The first apply overwrites the hand-made `HEALTHCHECKS` value
(`doppler_secret` create sets the value regardless), so each job switches to
its new check at its next ExternalSecret refresh. Then:

1. Confirm the new checks are receiving pings (a quiet day, including the
   nightly drift run).
2. The owner deletes the 8 old hand-made checks in the healthchecks.io UI.
3. Delete the superseded `HEALTHCHECKS_TF_DRIFT_PING_URL` in `tf-at-home`.

Slugs are left unset (healthchecks.io derives them from the name), so the new
checks never collide with the old ones' while both exist.

## The ci key

`HEALTHCHECKSIO_API_KEY` in `tf-at-home` is a read-write key in prd, ci and
ci-apply (the owner's decision): the read-only key can't see ping URLs or
channels. So a PR plan job holds a key that can write checks, unlike the other
`ci` credentials. Accepted gap; the key only reaches this one project.

## Adding a check

1. Add an entry to `local.checks` in `checks.tf`: `timeout` for a simple
   period, or `schedule` (UTC) for a cron check, and `grace`, all in seconds.
2. Add its ping URL to the Doppler secret that its consumer reads
   (`doppler.tf`; a field of `HEALTHCHECKS` for a cluster job, or a new
   `doppler_secret`). A new key needs a note in `.taskfiles/doppler/notes.yaml`
   and, if CI reads it, a read-only token for that config.
