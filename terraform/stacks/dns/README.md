# dns

The public Cloudflare zones (zones, WAF rulesets, zone settings, mail and
verification records, five parked host records), the generated Ansible host
passwords (`passwords.tf`), and, since migration phase 5, the static records of
the internal `rtrox.io` zone in the hidden Knot primary.

Applied by CI on merge (`ci-apply`); a plan with a destroy, replace or forget
waits for the owner's approval in `tofu-apply-gated`.

## Internal zone (`internal_zone.tf`)

Split horizon: internal clients get `rtrox.io` from Knot (a hidden primary,
`knot-primary.rtrox.io`, 172.21.99.5, with secondaries in front of it), the
internet gets Cloudflare's. This stack writes the zone's static records into
Knot with the `hashicorp/dns` provider (RFC 2136 dynamic updates, TSIG-signed).
The primary itself is Ansible's (`ansible/roles/knot`); the keys are
foundation's (`tsig_keys.tf`).

### Provider and keys

- The provider block is generated (`terramate.tm.hcl`): `update { server = ... }`
  with the primary's address read from `inventory/hosts.yaml`. The provider
  falls back to its environment variables for every other field of that block
  (checked in its source, v3.6.2), so the key never enters the configuration.
- `provider_env` exports `DNS_UPDATE_KEYNAME`, `DNS_UPDATE_KEYALGORITHM` and
  `DNS_UPDATE_KEYSECRET` from Doppler `tf-at-home`: the `tf-apply.` key in
  `prd` and `ci-apply`, the `tf-plan.` key in `ci`. The key name is an FQDN, so
  it ends in a dot.
- Knot's ACLs (the Ansible role) decide what each key may do, and from where:

| Key | Knot ACL | From | Used by |
| --- | --- | --- | --- |
| `tf-apply` | query, update | the CI runner (172.21.1.30) | applies on merge |
| `tf-plan` | query | the CI runner | PR plans, drift checks |

  The provider signs every query it makes, reads included, and Knot answers
  NOTAUTH to a signed query unless an ACL entry matches both key and source
  address. So a plan that reads existing records needs `tf-plan`'s entry, even
  though it never writes.
- State holds each record set's name, TTL and values (public data); no secret.

### Records

All in zone `rtrox.io.`, TTL 300 (the zone's default), as record sets:

| What | Type | Value | Public equivalent |
| --- | --- | --- | --- |
| every inventory host with an `rtrox.io` `dns_name` and an `address` (today ns1, ns2, avahi, pve, runner, dns-a1, nas, node01-03.mini, unifi, backup) | A | the host's inventory address | the same private address, where a public record exists (host_records.tf, proxmox, truenas; node01-03.mini have none) |
| `knot-primary` | A | 172.21.99.5 (looked up by inventory name: it has no `dns_name`, so no public record) | none, on purpose |
| `ztnet` | A | the droplet's public address (the public record's) | same |
| `rtrox.io` (apex) | A | envoy-external, 172.19.32.2 (`sites.yaml`) | proxied through Cloudflare Tunnel by external-dns |
| `rtrox.io` | MX (2), TXT (SPF, Proton verification) | as `records_rtrox_io` in `records.tf` | same |
| `send.rtrox.io` | MX, TXT | same | same |
| `_dmarc`, `_atproto`, `resend._domainkey` | TXT | same | same |
| `protonmail{,2,3}._domainkey` | CNAME | same, made fully qualified | same |

25 record sets: 14 host A sets, the apex A, 5 TXT, 2 MX, 3 CNAME.

- `ns1`, `ns2` and `dns-a1` are the zone's NS targets (`knot_zone_ns` in the
  Ansible role); their A sets are the glue Knot warned was missing. A `check`
  warns in the plan if one disappears.
- The apex is an A record, not a CNAME: Knot can't hold a CNAME at the apex, and
  Bluesky's PDS serves `rtrox.io` (the route is on `envoy-external`). Bluesky
  needs nothing else there: the handle's `_atproto` TXT is mirrored, and
  `/.well-known/atproto-did` is answered over HTTPS by the PDS behind that
  address.
- Mirrored means everything in `records_rtrox_io`: the list is one local, so the
  two zones can't drift apart. Mail and verification records only matter to the
  internet, but an internal MTA or checker may look them up, and an internal
  split zone answers NXDOMAIN for anything it lacks. No SRV, CAA or other-type
  records exist in the public `rtrox.io` set.
- Not mirrored here: other zones' records (Knot serves `rtrox.io` only) and
  Kubernetes route hostnames (the internal external-dns's). The names other
  stacks publish in Cloudflare are written to Knot by those stacks, each name
  by one writer: the truenas stack's `metrics.nas`, `kopia.nas`, `s3.nas` and
  `garage-admin.nas` (`truenas/internal_records.tf`) and `mini.rtrox.io`
  (3 A records, `clusters/mini/internal_records.tf`). Proxmox's `pve` and VM
  names are inventory hosts, so this stack writes them. Curt's custom domains
  are other zones. These names must be in Knot before any resolver forwards
  `rtrox.io` to it.
- At the move to the house, the host A sets follow the inventory (its
  `address`); the apex's address reads `sites.yaml`'s `apartment` pool, so change
  that site key to `house` then.

### Who owns which names

Terraform writes only the names above; external-dns (the internal instance, a
later PR) writes only Kubernetes routes' hostnames and its own registry TXT
records. The two sets are disjoint, which a future Knot `update-owner`
restriction (per key, by name) depends on. The apex is the one overlap risk:
the Bluesky `HTTPRoute` is for `rtrox.io`, so the internal external-dns must
skip it (`external-dns.alpha.kubernetes.io/controller: none` on that route, or a
filter), and `min-int`/`min-ext` come from Kubernetes as well.

### Reachability

- CI plan and apply jobs run in containers on the runner, behind the job
  firewall (`DOCKER-USER`). It allows 172.21.99.5 on port 53 over **udp and tcp**
  (`github_runner_allowed_lan` in `ansible/roles/github-runner`): the provider
  queries over udp and retries over tcp when an answer is truncated. The job
  network masquerades, so Knot sees the runner's own address, 172.21.1.30,
  which is what the ACLs match.
- That rule is Ansible's. **Run the `github-runner` role (the `runners` play) on
  the runner before the first apply**: without it, an apply that writes the
  records, and any plan that reads them afterwards, can't reach Knot. (The very
  first plan has nothing to read, so it passes.)

### Dependency on Knot

The stack now depends on the primary: if it is down, CI plans, applies and drift
checks of `dns` fail, Cloudflare changes included, until it is back. Workaround:
the laptop exclude recipe below. Splitting the internal records into a separate
`dns-internal` stack is a possible later change.

### Laptop

The laptop is not in Knot's ACLs (only the runner is), so from the laptop every
signed query gets NOTAUTH. `task tf:plan STACK=dns` therefore fails on reading
the internal records. Applies happen in CI anyway (`ci-apply`). To plan the
Cloudflare half from the laptop, leave the internal records out:

```sh
task tf:plan STACK=dns -- \
  -exclude=dns_a_record_set.internal_host -exclude=dns_a_record_set.internal_apex \
  -exclude=dns_txt_record_set.internal -exclude=dns_mx_record_set.internal \
  -exclude=dns_cname_record.internal
```

Rotating a generated password (`passwords.tf`) from the laptop needs the same
five flags, plus `-replace=...` and `-out=<absolute scratchpad path>`; apply
that plan file and delete it.

Never apply from the laptop for the internal records. If that is wanted, the
laptop's address goes into `knot_tf_apply_addresses` (and the plan key's list,
`knot_tf_plan_addresses`) in the Knot role, then an Ansible run: an open
question for the owner.

### Runbook: the primary was rebuilt

The journal is the zone's only copy of these records. A rebuilt primary (a new
VM, the Knot role re-run) comes up with SOA and NS only. The next plan reads
Knot, finds the records gone and plans to create all 25; apply it by merging any
change to `terraform/stacks/dns`, `inventory/` and so on, or run
`gh workflow run terraform-apply.yaml` (a manual run is gated: the owner
approves it in `tofu-apply-gated`). External-dns's records come back by
themselves on its next sync; the nightly drift check shows the gap in the
meantime.

If a TSIG key is rotated (foundation, `MIGRATION.md`), nothing here changes: the
next run reads the new values from Doppler.

## Open questions

- Add the laptop to Knot's `knot_tf_apply_addresses` and `knot_tf_plan_addresses`
  (an Ansible change), so laptop plans of `dns` need no excludes?
- Decided: each stack writes its own names into Knot (truenas and
  `clusters/mini`, with the same TSIG keys); a Knot outage blocks those
  stacks' CI plans as it blocks this one's.
