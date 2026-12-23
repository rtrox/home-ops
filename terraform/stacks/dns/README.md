# dns

The public Cloudflare zones (zones, WAF rulesets, zone settings, mail and
verification records, the ZTNet droplet's record), the generated Ansible host
passwords (`passwords.tf`), and, since migration phase 5, the static records of
the internal `rtrox.io` zone in the hidden Knot primary.

Applied by CI on merge (`ci-apply`); a plan with a destroy, replace or forget
waits for the owner's approval in `tofu-apply-gated`.

## Internal zone (`internal_zone.tf`)

Split horizon: internal clients get `rtrox.io` from Knot (a hidden primary,
`knot-primary.rtrox.io`, 172.21.99.5, with secondaries in front of it), the
internet gets Cloudflare's, which holds no private-address names. This stack
writes the zone's static records into Knot with the `hashicorp/dns` provider
(RFC 2136 dynamic updates, TSIG-signed).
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
| `tf-apply` | query, update (`rtrox.io`); PTR updates at exactly the static PTR names (reverse zones, ACL `tf-apply-reverse`) | the CI runner (172.21.1.30) | applies on merge |
| `tf-plan` | query (`rtrox.io` and the reverse zones) | the CI runner | PR plans, drift checks |

  The provider signs every query it makes, reads included, and Knot answers
  NOTAUTH to a signed query unless an ACL entry matches both key and source
  address. So a plan that reads existing records needs `tf-plan`'s entry, even
  though it never writes.
- State holds each record set's name, TTL and values (public data); no secret.

### Records

All in zone `rtrox.io.`, TTL 300 (the zone's default), as record sets:

| What | Type | Value | Public record |
| --- | --- | --- | --- |
| every inventory host with an `rtrox.io` `dns_name` and an `address` (today ns1, ns2, avahi, pve, runner, nas, node01-03.mini, unifi, backup) | A | the host's inventory address | none: private names are not in Cloudflare (removed in the phase 5 public cleanup, #2531) |
| `<label>-bmc` for each inventory host with a `bmc_address` (today `nas-bmc`, 172.20.1.12) | A | the host's `bmc_address` (hosts.yaml; the NetBox OOB IP is the Ansible role's copy, keep them in step). Forward record only: no PTR (a PTR needs the Knot role's `tf-apply-reverse` ACL to list the name first) | none |
| `knot-primary` | A | 172.21.99.5 (looked up by inventory name: it has no `dns_name`) | none |
| `ztnet` | A | the droplet's public address (`host_records.tf`) | same |
| `ztnet.zt` | A | 10.121.15.2, the droplet's address on its own ZeroTier network (pinned by the Ansible `ztnet` role; Prometheus scrapes it there) | none |
| `rtrox.io` (apex) | A | envoy-external, 172.19.32.2 (`sites.yaml`) | proxied through Cloudflare Tunnel by external-dns |
| `rtrox.io` | MX (2), TXT (SPF, Proton verification) | as `records_rtrox_io` in `records.tf` | same |
| `send.rtrox.io` | MX, TXT | same | same |
| `_dmarc`, `_atproto`, `resend._domainkey` | TXT | same | same |
| `protonmail{,2,3}._domainkey` | CNAME | same, made fully qualified | same |

28 record sets: 17 host A sets (including `nas-bmc`), the apex A, 5 TXT, 2 MX, 3 CNAME. Plus the
static hosts' PTRs below (9 today).

### Reverse zones (`internal_reverse.tf`, issue #2615)

The apartment's reverse zones `20-23.172.in-addr.arpa` (one per VLAN /16 in
`sites.yaml`, as `dns_apartment_reverse_zones` derives them) are on the same
primary. This stack writes one `dns_ptr_record` per address (resource key: the
address), TTL 300, pointing at the host's name, for the inventory hosts with an
`rtrox.io` `dns_name` and an address, plus knot-primary, whose address:

- lies in one of those zones (house hosts, `172.28-30.*`, get none until the
  house has reverse zones, and ztnet's public address none at all); and
- is not in a /24 a DHCP pool touches (`250-252` today) or that a subnet
  flagged `kea_reservations` covers (`172.22.10-15`, the iot device-class
  subnets): Kea DHCP-DDNS owns those names (`task inventory:check` refuses a static address there anyway).

Today that is pve, runner, nas, node01-03.mini, ns3, ns4 and
knot-primary, all in `21.172.in-addr.arpa`. Not covered: addresses without an
`rtrox.io` `dns_name` (the NAS's apps address, the keepalived VIPs, the
LoadBalancer IPs).

Knot lets `tf-apply` update only PTR records at exactly these names (ACL
`tf-apply-reverse`, `update-owner-match: equal`). The Knot role builds that
list from `inventory/hosts.yaml` by the same rule (`ansible/roles/knot/
filter_plugins/knot.py`), so a new static host needs **the Knot role applied
first** (`task ansible:knot-apply`), then this stack: otherwise its PTR create
gets NOTAUTH and the apply fails (nothing is written; the next apply after the
Knot run creates it). The provider's create only adds a record, so it never
replaces a PTR someone else wrote, but a name holding one already would end up
with two and the read after the create fails; no other writer may write
these names.

When a host moves (its address changes) or is removed, its PTR is destroyed
(and a new one created for a move): a gated apply. **Order for a move or a
removal: this stack first (approve the gated PTR destroy), then
`task ansible:knot-apply`, then this stack again for the new PTR.** The ACL
allowlist is rebuilt from `inventory/hosts.yaml` at every `knot-apply`, so a
`knot-apply` run between the inventory change and the destroy drops the old name
and the destroy gets NOTAUTH (every later apply retries and fails; the stale PTR
stays in Knot until the allowlist holds the name again). A new host is the other
way round: `knot-apply` first. At the move to the house, these PTRs go (their zones
retire) unless house reverse zones are added first.

- `ns1`, `ns2`, `ns3` and `ns4` are the zone's NS targets (`knot_zone_ns` in the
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
  stacks own (they have no public record any more) are written to Knot by
  those stacks, each name by one writer: the truenas stack's `metrics.nas`,
  `kopia.nas`, `s3.nas` and `garage-admin.nas` (`truenas/internal_records.tf`)
  and `mini.rtrox.io`
  (3 A records, `clusters/mini/internal_records.tf`), and the proxmox stack's
  VM names and their PTRs (runner, knot-primary, devvm: every host of the
  inventory's `vms` groups, `proxmox/dns.tf`, #2919; this stack skips them).
  Proxmox's own `pve` is an inventory host, so this stack writes it. Curt's custom domains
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
  -exclude=dns_cname_record.internal -exclude=dns_ptr_record.internal
```

Rotating a generated password (`passwords.tf`) from the laptop needs the same
six flags, plus `-replace=...` and `-out=<absolute scratchpad path>`; apply
that plan file and delete it.

Never apply from the laptop for the internal records. If that is wanted, the
laptop's address goes into `knot_tf_apply_addresses` (and the plan key's list,
`knot_tf_plan_addresses`) in the Knot role, then an Ansible run: an open
question for the owner.

### Runbook: the primary was rebuilt

The journal is the zone's only copy of these records. A rebuilt primary (a new
VM, the Knot role re-run) comes up with SOA and NS only. The next plan reads
Knot, finds the records gone and plans to create all 27 and the PTRs; apply it by merging any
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
