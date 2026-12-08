# ztnet

The ZTNet controller's DigitalOcean droplet, through the `digitalocean`
provider. ZTNet has no Terraform provider, so its networks, routes and DNS
settings stay hand-set and are recorded in the inventory; Terraform manages only
the droplet, and its database is backed up. The routers are in `../network`.

**Status: skeleton.** No resources and no `import` yet. Tagged `ci-skip`.

## DigitalOcean token (`DIGITALOCEAN_TOKEN`, `tf-at-home`)

A custom-scope personal access token. Custom scopes are account-wide, not per
droplet. Write in `prd` and `ci-apply` (`droplet` create/read/update/delete,
`tag`, `firewall`, `ssh_key:read`, `image:read`, `regions`/`sizes` read;
`actions:read` and `vpc:read` may also be needed, unverified); read-only in
`ci`. Give it an expiry (for example 1 year) and rotate it in all three configs
before then.

## Gating

No `ci-apply-gated` tag: a destroy, replace or forget of the droplet waits for
owner approval anyway, since `tf-ci.sh` gates those dynamically. Nothing here
can cut off the runner.

## The `ztnet` record

The A record `ztnet.rtrox.io` (146.190.167.99, the droplet's public address) is
still written by the `dns` stack (`host_records.tf`,
`cloudflare_dns_record.ztnet`), and mirrored into the internal zone from
`internal_zone.tf`. It will move here in a later state move: `removed { from =
cloudflare_dns_record.ztnet, lifecycle { destroy = false } }` in `dns`, and in
this stack a `cloudflare_dns_record` with an `import` block using
`<zone_id>/<record_id>`, its `content` then taken from the droplet's
`ipv4_address`. `dns/internal_zone.tf` mirrors
`cloudflare_dns_record.ztnet.content`, so the move must also rewrite that
mirror. This stack then needs the `cloudflare` provider and its own scoped key
from foundation. Do not do that before the droplet itself is imported.
