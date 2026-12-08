# network

The two MikroTik routers (apartment and house) through the
`terraform-routeros/routeros` provider, and the ZTNet controller's DigitalOcean
droplet through the `digitalocean` provider. Phase 6 of the migration plan
(issue #2555).

**Status: skeleton.** No resources and no `import` blocks yet: imports need the
routers' object IDs, which come from the REST API once the owner has prepared
it (checklist below). The stack is tagged `ci-skip`, so CI never plans it and
nothing can apply it from CI.

## What lives where

- `stack.tm.hcl`: tags and what Terramate generates (`_backend.tf`,
  `_providers.tf`, `_provider_env.json`).
- `providers.tf`: the `apartment` and `house` RouterOS provider aliases. The
  routers' URLs are the trusted VLAN gateways in `inventory/sites.yaml` (TODO
  confirm those are the addresses the REST API answers on).
- `versions.tf`: provider pins (Renovate bumps them and the lock file).
- ZTNet has no Terraform provider: its networks, routes and DNS settings stay
  hand-set and are recorded in the inventory. Terraform manages only the
  droplet, and its database is backed up.

## Credentials

| Doppler key (project `tf-at-home`) | Config | Holds |
| --- | --- | --- |
| `ROUTEROS_APARTMENT`, `ROUTEROS_HOUSE` | `prd`, `ci-apply` | JSON `{"username": "...", "password": "..."}` of the **write** user |
| same | `ci` | the same shape for the **read-only** user |
| `DIGITALOCEAN_TOKEN` | `prd`, `ci-apply` | write token |
| same | `ci` | read-only token |

- One JSON key per router, not a username/password pair: it is one secret
  to rotate, and `providers.tf` `jsondecode`s it. The provider's own `ROS_*`
  environment variables can't serve two routers, hence sensitive variables.
- The project is `tf-at-home` because nothing else writes them (the owner
  makes the users by hand). `hosts-at-home` holds host credentials an Ansible
  role writes (Proxmox's token) and is read by a different token. **Consequence:**
  `tf-ci.sh` gates a stack automatically only when it reads `hosts-at-home`, so
  this stack must carry `ci-apply-gated` explicitly when it becomes `ci-apply`
  (see `stack.tm.hcl`). Put both together: a firewall change can cut off the
  runner.
- `terramate.tm.hcl` has a `digitalocean` row in `provider_env` (the
  `DIGITALOCEAN_TOKEN` key, read by the provider directly).

### TLS to the routers

HTTPS is required. The `www-ssl` certificates are self-signed or from a
private CA, so there is a choice, both exposed as variables:

- `routeros_ca_certificate` (the default is `routeros-ca.pem` in this
  directory): the PEM that signed the routers' certificates. The CA is public,
  so the file is committed (CI can't be handed a file path any other way). No
  placeholder is committed, so until the owner adds it a `check` block
  (`routeros_ca_present`) warns and the provider fails with a missing-file
  error. Verification stays on, so a rogue device at the router's address can't
  harvest the admin login. The certificate needs an **IP SAN** for the
  `hosturl` address (the hosturl is an IP, which also rules out Let's
  Encrypt). Make one self-made CA and sign both routers' certificates with it,
  so one PEM serves both.
- `routeros_insecure = true`: no verification and nothing to distribute, but the
  login goes to whoever answers. Use it only as a temporary, reviewed step; the
  CA file is then ignored.

## Owner's prep checklist (before the first import)

1. For both routers: a text `/export` (`show-sensitive` kept out of Git) and a
   binary backup (`/system/backup/save`), copied off the router. They are the
   restore point and the reference for the import.
2. Enable the REST API: certificate on `www-ssl` (`/ip/service`, `disabled=no`),
   and `www` (plain HTTP) left disabled. Check the device mode (apartment is
   `home`, see below) and that the house router runs RouterOS 7.9 or later
   (apartment is 7.24).
3. API users, in separate groups:
   - **write** user (`prd`, `ci-apply`): policies `rest-api`, `read`, `write`
     (`rest-api` needs RouterOS 7.9+). Never `policy` on it: user management is
     done from the laptop only.
   - **read-only** user (`ci`): `rest-api`, `read`.
   - Avoid `sensitive` unless a later layer needs it. If it does, WireGuard,
     PPP and HE tunnel secrets end up in state, which CI's PR plan job can
     decrypt.
   - Confirm the minimum on a spare user first.
4. Restrict access to the runner (172.21.1.30) and the laptop: the user's
   `address` list and `/ip/service` `address=` for `www-ssl`, plus a firewall
   input rule. Keep the router's own admin login separate from these users.
5. Put the logins in Doppler: `ROUTEROS_APARTMENT` and `ROUTEROS_HOUSE` in
   `tf-at-home` `prd`, `ci` and `ci-apply` (write user in `prd`/`ci-apply`,
   read-only in `ci`).
6. DigitalOcean: a custom-scope personal access token. Custom scopes are
   account-wide, not per droplet. Write in `prd` and `ci-apply` (`droplet`
   create/read/update/delete, `tag`, `firewall`, `ssh_key:read`, `image:read`,
   `regions`/`sizes` read; `actions:read` and `vpc:read` may also be needed,
   unverified); read-only in `ci`. Give it an expiry (for example 1 year) and
   rotate it in all three configs before then.

## Import layers

Each layer is zero-diff before the next starts:

1. DHCP servers and DNS settings (including the DNS servers handed out).
2. Static leases, rewritten from the inventory.
3. VLANs and addresses.
4. Firewall rules, last.

(The apartment's DHCP now runs as Kea on ns3 and ns4, #2556, so for the
apartment the DHCP server and lease layers become the router's DHCP relay.)

## First import: laptop

The first import is applied from the laptop (`task tf:plan|apply STACK=network`,
run by the lead with the owner's approval of each command), never by CI. A bad
firewall change can cut off the runner, and CI would then be unable to repair
it.

## Auto-revert guard (a later PR)

Before a firewall or address change, the stack schedules a RouterOS script that
restores the backup in 10 minutes unless cancelled. Prerequisite found Dec 7:
the apartment router's device-mode is `home`, which disables `scheduler`,
`container` and `fetch`, so the guard cannot work there until someone changes
the device mode in person (`/system/device-mode/update`, then the reset button
or a power cycle within minutes). The house router's device mode is not yet
checked; if it is also `home`, its import moves to the move back.

## ZTNet droplet and the `ztnet` record

The A record `ztnet.rtrox.io` (146.190.167.99, the droplet's public address) is
still written by the `dns` stack (`host_records.tf`,
`cloudflare_dns_record.ztnet`), and mirrored into the internal zone from
`internal_zone.tf`. It will move here in a later state move: `removed {
from = cloudflare_dns_record.ztnet, lifecycle { destroy = false } }` in `dns`,
and in this stack a `cloudflare_dns_record` with an `import` block using
`<zone_id>/<record_id>`, its `content` then taken from the droplet's
`ipv4_address`. `dns/internal_zone.tf` mirrors `cloudflare_dns_record.ztnet.content` into the
internal zone, so the move must also rewrite that mirror. `network` then needs
the `cloudflare` provider and its own scoped key from foundation. Do not do
that before the droplet itself is imported.
