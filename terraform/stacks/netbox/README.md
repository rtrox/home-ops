# netbox

NetBox's own configuration, as code (#2573): what the tooling around NetBox
relies on, and who may write to it. Not the inventory itself (devices, addresses
and so on belong to the owner in the UI, to `task netbox:sync`, or to the
`proxmox` stack, see [docs/NETBOX.md](../../../docs/NETBOX.md)).

**Laptop-only** (`laptop-only` tag): CI never plans or applies it, its state has
its own passphrase (`TOFU_STATE_PASSPHRASE_LAPTOP`), and that state holds the API
tokens it mints.

```sh
task tf:plan STACK=netbox -- -out=<absolute scratchpad path>
task tf:apply STACK=netbox -- <same path>
```

## What it manages

| File | Resources |
| --- | --- |
| `tags.tf`, `imports.tf` | the tags `managed-by-terraform`, `ansible-managed`, `inventory-sync`, `mac-import`, `gateway`, `dhcp`; names and slugs match the ones the sync and the MAC importer already created |
| `custom_fields.tf` | `os_version`, `kernel` (text; devices and VMs), `cpu_model` (text), `memory_mb` (integer), `facts_updated` (datetime); devices only |
| `users.tf` | a user, a group, object permissions and a v2 API token for each writer below, and the token's Doppler secret |

| User | Permissions | Token written to |
| --- | --- | --- |
| `netbox-export` | view on the 15 object types the nightly export reads | `k8s-at-home/min` `NETBOX_EXPORT_TOKEN` |
| `ansible-facts` | view on dcim, ipam and virtualization models and tags; change on devices, VMs and interfaces; add on MAC addresses; nothing on ipam | `ansible/prd` `NETBOX_FACTS_TOKEN` |
| `ci-read` | view on dcim, ipam and virtualization models and tags | `tf-at-home/ci` `NETBOX_READ_TOKEN` (nothing reads it yet) |

Each token is a plain string (`nbt_<key>.<secret>`), written once at creation. The
users' passwords are random, kept only in the encrypted state, and never used:
the accounts exist for their tokens. The first two tokens go through the write
tokens foundation makes (`doppler_writes`); `ci-read` goes through the default
Doppler provider, the owner's token, because `tf-at-home` has no write token.

## Provider

`e-breuninger/netbox` 6.0.1 (a complete rewrite from 5.x). Its documented NetBox
support is 4.6.8 to 4.6.10; 4.7 is untested upstream, so the provider logs a
non-blocking warning at startup against NetBox 4.7.x. `netbox_token` supports v2
tokens (the default, `version = 2`; the secret is returned on creation only).
Credentials: the admin token `NETBOX_WRITE_TOKEN` (`tf-at-home/prd`) as
`NETBOX_API_TOKEN`; the server URL is the `netbox_url` global in
`terraform/terramate.tm.hcl`. When NetBox moves to a Pi, only that URL changes.

## Before the first plan

1. **The owner's admin token must exist:** `NETBOX_WRITE_TOKEN` in
   `tf-at-home/prd`, a token of a superuser with write access (it creates
   users, permissions and tokens). `TOFU_STATE_PASSPHRASE_LAPTOP` must exist too.
2. **Look up the ids of the tags that already exist** and fill them in
   `imports.tf` (`existing_tag_ids`, tag name -> id), or the plan fails on
   duplicate slugs. In the UI the id is in each tag's URL (Customization > Tags),
   or:

   ```sh
   doppler run -p tf-at-home -c prd --only-secrets NETBOX_WRITE_TOKEN -- sh -c 'curl -s -H "Authorization: Bearer $NETBOX_WRITE_TOKEN" https://netbox.rtrox.io/api/extras/tags/ | jq -r ".results[] | \"\(.slug) \(.id)\""'
   ```

   (Use `Token` instead of `Bearer` if the token is a v1 token.) A tag that
   isn't listed is simply created. The first plan then shows the tags as imports
   with in-place updates where the colour or description differs.
3. **`NETBOX_EXPORT_TOKEN` already exists** in `k8s-at-home/min` (made by hand
   in the UI). The first apply overwrites it with the new token; the export
   keeps working once its ExternalSecret refreshes. Delete the hand-made token
   in NetBox afterwards.

## Rotating a token

```sh
task tf:plan STACK=netbox -- -replace='netbox_token.writer["ansible-facts"]' -out=<absolute scratchpad path>
task tf:apply STACK=netbox -- <same path>
```

The plan shows the token and its Doppler secret changing; the old token is
revoked at once, so run the consumer after the apply (the export's ExternalSecret
refreshes itself; for `ansible-facts`, the next `task ansible:*` reads Doppler).
Use `ci-read` or `netbox-export` the same way.

## Notes

- `inventory_read_types` in `users.tf` lists the dcim, ipam and virtualization
  models by hand. A future reader of another model (config contexts, platforms
  beyond view) needs it added there.
- Doppler writes go to configs other stacks and the cluster read; a plan shows
  the secret as changed without its value.
