# network

The two MikroTik routers, one stack each: `apartment/` and `house/`, so no site
depends on the other. Both use the `terraform-routeros/routeros` provider. The
ZTNet droplet is not a router and has its own stack, `../ztnet`. Phase 6 of the
migration plan (issue #2555).

**Status: skeleton.** No resources and no `import` blocks yet: imports need the
routers' object IDs, which come from the REST API once the owner has prepared
it (checklist below). Every stack is tagged `ci-skip`, so CI never plans it.

Per-router notes (import layers, laptop-first, auto-revert guard) are in
[apartment/README.md](apartment/README.md) and [house/README.md](house/README.md).

## Credentials

| Doppler key (project `tf-at-home`) | Config | Holds |
| --- | --- | --- |
| `ROUTEROS_APARTMENT`, `ROUTEROS_HOUSE` | `prd`, `ci-apply` | JSON `{"username": "...", "password": "..."}` of the **write** user |
| same | `ci` | the same shape for the **read-only** user |

- One JSON key per router, not a username/password pair: it is one secret to
  rotate, and each stack's `providers.tf` `jsondecode`s it. The provider's own
  `ROS_*` environment variables can't serve two routers, hence sensitive
  variables.
- The project is `tf-at-home` because nothing else writes them (the owner makes
  the users by hand). `hosts-at-home` holds host credentials an Ansible role
  writes (Proxmox's token). **Consequence:** `tf-ci.sh` gates a stack
  automatically only when it reads `hosts-at-home`, so each router stack must
  carry `ci-apply-gated` explicitly when it becomes `ci-apply`; an assert in
  its `stack.tm.hcl` enforces that. A firewall change can cut off the runner.

## TLS to the routers

HTTPS is required. The `www-ssl` certificates are self-signed or from a private
CA, so there is a choice, exposed as variables in each router stack:

- `routeros_ca_certificate` (the default is `routeros-ca.pem` in the stack's
  directory): the PEM that signed the router's certificate. The CA is public, so
  the file is committed (CI can't be handed a file path any other way). No
  placeholder is committed: until the owner adds it, a plan fails at the
  variable's validation with a message saying so (`tofu validate` still passes).
  Verification stays on, so a rogue device at the router's address can't harvest
  the admin login. The certificate needs an **IP SAN** for the `hosturl` address
  (the hosturl is an IP, which also rules out Let's Encrypt). Make one
  self-made CA and sign both routers' certificates with it, then commit the same
  PEM as `routeros-ca.pem` in both stacks.
- `routeros_insecure = true`: no verification and nothing to distribute, but the
  login goes to whoever answers. Only a temporary, reviewed step; the CA file is
  then ignored.

## Owner's prep checklist (before the first import)

1. For each router: a text `/export` (`show-sensitive` kept out of Git) and a
   binary backup (`/system/backup/save`), copied off the router. They are the
   restore point and the reference for the import.
2. Enable the REST API: certificate on `www-ssl` (`/ip/service`, `disabled=no`),
   and `www` (plain HTTP) left disabled. Check the device mode (apartment is
   `home`, see its README) and that the house router runs RouterOS 7.9 or later
   (apartment is 7.24).
3. API users, in separate groups:
   - **write** user (`prd`, `ci-apply`): policies `rest-api`, `read`, `write`
     (`rest-api` needs RouterOS 7.9+). Never `policy` on it: user management is
     done from the laptop only.
   - **read-only** user (`ci`): `rest-api`, `read`.
   - Avoid `sensitive` unless a later layer needs it. If it does, WireGuard, PPP
     and HE tunnel secrets end up in state, which CI's PR plan job can decrypt.
   - Confirm the minimum on a spare user first.
4. Restrict access to the runner (172.21.1.30) and the laptop: the user's
   `address` list and `/ip/service` `address=` for `www-ssl`, plus a firewall
   input rule. Keep the router's own admin login separate from these users.
5. Put the logins in Doppler: `ROUTEROS_APARTMENT` and `ROUTEROS_HOUSE` in
   `tf-at-home` `prd`, `ci` and `ci-apply` (write user in `prd`/`ci-apply`,
   read-only in `ci`).
