# network

The two Mikrotik routers (RouterOS 7, REST API) and the ZTNet droplet
(DigitalOcean), brought under OpenTofu in migration phase 6 (#2555). This is
the skeleton plus the first import: the ZTNet droplet (`ztnet.tf`, imported
with no change, `prevent_destroy`, and `image`, `ssh_keys` and `user_data`
ignored since the API doesn't return them reliably and a change replaces the
droplet), and its DigitalOcean firewall (`ztnet_firewall.tf`, owner decisions
Dec 14, 2026: SSH (keys only), HTTP/HTTPS and ZeroTier's UDP 9993 open to
anywhere, ICMP in, everything out). Router resources so far: the apartment
router's DHCP and IPv6 ND settings (layer 1 of step 3, below) and its VLANs,
bridge, interface lists, addresses, static routes and WAN DHCP clients
(layer 2), and its firewall, MAC server and neighbor discovery settings
(layer 3).

Firewall rollback: revert and apply (a destroy, so it goes through the gated
approval and needs the token's firewall delete), or in an emergency detach it
in the DigitalOcean console (drift: the next apply re-attaches it). The
Recovery Console reaches the droplet whatever the firewall says; the
agent-based Droplet Console uses SSH, so it needs 22/tcp open.

## Plan for the stack

Everything is imported first, without changing it, then managed. Import order
(#2555, step 3), each step its own PR with a clean plan (no diff) before the
next:

1. DHCP servers and DNS settings. **Layer 1 is imported** (#2854: 18 imports, no
   add, change or destroy), apartment router only:
   `apartment_dhcp.tf` (5 pools, 5 DHCP servers, 4 networks, 3 relays to Kea on
   ns3/ns4) and `apartment_dns.tf` (the default IPv6 ND entry, with
   `advertise-dns=no`). Left out: leases (they carry MACs; the leftover static
   ones are deleted later), `/ip/dns/static` (empty) and `/ip/dns` itself,
   since the provider's `routeros_ip_dns` has no importer (its first apply
   overwrites the router's settings); batch 1 (below) creates it. The house
   router comes in a later layer. All resources carry `prevent_destroy`.
2. Static leases.
3. VLANs and addresses. **Layer 2 is imported** (#2859: 46 imports, no add,
   change or destroy), apartment router only:
   `apartment_network.tf` (the 4 VLAN interfaces, `bridge-lan`, its 4 bridge
   VLAN entries and 7 ports, the 4 static IPv4 addresses, trusted's two IPv6
   addresses and the 3 static routes to mini's LoadBalancer pool),
   `apartment_interface_lists.tf` (6 lists, 13 members) and `apartment_wan.tf`
   (the WAN's DHCP client and the DHCPv6 prefix delegation). Trusted's global
   IPv6 address is cut from the delegated prefix (`from-pool=wan-pd`):
   it is written as `::/64` plus the pool name, and the provider treats the
   read-back expanded prefix as equal, so the ISP prefix is never in code. The
   ULA address and ND's `dns` come from NetBox (`apartment_ula.tf`). Members of
   interface lists are imported by RouterOS `.id` (no single unique field); the
   rest by name or one `field=value`. Left out: `/interface/ethernet` (MACs;
   bridge ports name interfaces as plain strings), `/interface/bridge/settings`
   and `/ipv6/settings` (singletons; the provider can import them by
   passthrough, so they could join a later layer), the ZeroTier interface (step
   6), mangle (not managed), and every dynamic
   entry (WAN and ZeroTier addresses, link-local IPv6 addresses, connected and
   DHCP routes, the bridge VLAN entry "added by pvid").
4. Firewall rules, last (a wrong rule can cut off the management path).
   **Layer 3 is imported** (#2555), apartment router only:
   `apartment_firewall.tf` (30 IPv4 filter rules, the source NAT rule, the 2
   raw rules (both disabled on the router) and 4 address list entries),
   `apartment_firewall6.tf` (20 IPv6 filter rules) and `apartment_services.tf`
   (the MAC server and its WinBox and ping sub-services, and neighbor
   discovery settings). Rules are imported by
   RouterOS `.id` and keyed in code by readable names. Rule order is enforced
   since batch 1 (below). Left out: dynamic entries, the mangle tables,
   connection tracking and `/ip/service` (the provider's importer can't import
   a service; they come in with the write credential, see
   `apartment_services.tf`). Every resource carries `prevent_destroy`.

**Apartment follow-ups, batch 1 (#2555; the first router writes, applied
under the auto-revert guard (#2890), whose fire drill (#2902) passed):**

- `/ip/dns` is managed (`apartment_dns.tf`). The provider has no importer for
  it, so this is a create: a `set` of the values the router has now
  (forwarders 1.1.1.1 and 1.0.0.1, remote requests allowed, no DoH). Stop
  managing it only with `removed { lifecycle { destroy = false } }`: its
  Delete turns remote requests off.
- The fallback DHCP networks are unchanged: they hand out the router as DNS
  (owner decision, 2026-12-17).
- `dhcp-local` and its pool `pool-root` are gone from the router (destroyed by
  #2918's apply; neither a network entry nor a 192.168.88.x address was ever in
  the stack). To destroy one instance of a `prevent_destroy` resource again,
  send only it to an undeclared address with a `moved` block, as #2918 did.
- MAC Telnet and MAC WinBox are limited to the `mgmt` interface list
  (`ether8-mgmt` and `vlan-10-mgmt`). Neighbor discovery is deferred: the
  NetBox network collector builds the router's cables from LLDP.
- Filter rule order is enforced with `routeros_move_items` (IPv4 and IPv6,
  input and forward). A refresh reads the live order of the listed rules, so a
  reorder made by hand on the router shows in a plan and the nightly drift
  check as a change to `sequence`, and an apply restores the order. A rule the
  list doesn't name is ignored: one added by hand on the router doesn't show at
  all. A precondition fails the plan if a rule is in the map but not the
  `_order` list or the reverse. To add a rule, add its entry (no `id`) to the
  chain's map and its key to the chain's `_order` list at the position it must
  have; one apply creates it (at the end of the table) and moves it. NAT and
  raw have no order lists (one rule, and two disabled rules).
- Still by hand under the guard: turning off plain `www` (80) in
  `/ip/service`, which the provider can't import.

The ZTNet droplet is imported. Its public record stays in the `dns` stack,
and the Ansible `ztnet` role runs its nightly backup.

## The guard

A bad router apply can lock the owner out (the house router has nobody on site
to recover it), so every apply that changes a router is guarded by an
auto-revert, `.github/scripts/routeros-guard.py` (#2555, phase 6 step 4):

1. **Decide.** Before applying, the apply path reads the saved plan
   (`tofu show -json`, never printed) and arms the guard when any
   `routeros_*` resource changes (anything but no-op or read: a create,
   update, replace, destroy or forget, or an import with a change). Imports
   with no change and NetBox or DigitalOcean changes alone don't arm it. A
   plan it can't read arms it (fail closed).
2. **Arm** (`routeros-guard.py arm`, as `tf-apply`, on every site in the
   generated `_routeros_guard.json`; today the apartment router):
   refuse if a scheduler entry `tf-guard-revert` already exists; check the
   two helper scripts (below) and refuse unless both are as expected; refuse
   if any other `.backup` file is on the router (keep other backups off it;
   the error gives the count, not the names); run
   `tf-guard-backup`, which saves an unencrypted binary backup
   `tf-guard.backup` (overwritten each run; see "The backup file" below);
   add the one-shot (`interval=0s`) entry `tf-guard-revert`, 10 minutes after
   the router's own clock (the backup is saved first, so the save script's own
   "armed" refusal never applies), with policy
   `read,write,reboot,sensitive`, whose on-event runs
   `/system/script/run tf-guard-restore`. That script loads the backup, which
   restores the configuration and **reboots the router**. The entry's comment
   ends in `(run <id>)`, the id the apply path made with `new-run` and exports
   as `ROUTEROS_GUARD_RUN`. Arm and disarm remove only an entry with that id,
   because when two applies overlap, the other entry is the other apply's way
   back (#2951). If arming fails, nothing is applied.
3. **Apply** the saved plan, as `tf-apply`.
4. **Disarm** (`routeros-guard.py disarm`), only if the apply exited 0: remove
   the entry and check it is gone, and that the router's uptime did not drop
   while doing so (if it did, the revert already fired: `THE REVERT FIRED`, a
   failure). If it can't (the apply cut the management path, the router is
   down), the revert fires: that is the safe default.

A failed apply, a failed disarm or a job that dies (cancelled, runner lost)
leaves the guard armed: within 10 minutes the router restores the pre-apply
backup and reboots. CI marks the run red with a CAUTION note; the laptop task
prints `THE ROUTER AUTO-REVERT IS STILL ARMED`. Neither prints a password or
a script's source.

**The helper scripts (by hand, once per router).** Saving and loading a backup
need the `policy` policy, which `tf-apply` must not have (it would let it edit
users and groups). So an admin makes two scripts that carry the policies
themselves (`dont-require-permissions=yes`, policy
`ftp,reboot,read,write,policy,test,sensitive`). `tf-apply` can run them and
edit their comment, but can't change their source (except through the
accepted backup-forge path, see "What `tf-apply` can do"). Run as an admin user. For a
new router:

```
/system/script/add name=tf-guard-backup dont-require-permissions=yes policy=ftp,reboot,read,write,policy,test,sensitive source=":if ([:len [/system/scheduler/find where name=\"tf-guard-revert\"]] > 0) do={:error \"tf-guard-backup: refused, the guard is armed\"}; /system/backup/save name=tf-guard dont-encrypt=yes"
/system/script/add name=tf-guard-restore dont-require-permissions=yes policy=ftp,reboot,read,write,policy,test,sensitive source=":if ([:len [/system/scheduler/find where name=\"tf-guard-revert\" disabled=no]] = 0) do={:error \"tf-guard-restore: refused, the guard is not armed\"}; :log warning \"tf-guard-revert: restoring the backup taken before the last apply\"; /system/backup/load name=tf-guard password=\"\""
```

To fix scripts that already exist:

```
/system/script/set tf-guard-backup dont-require-permissions=yes policy=ftp,reboot,read,write,policy,test,sensitive source=":if ([:len [/system/scheduler/find where name=\"tf-guard-revert\"]] > 0) do={:error \"tf-guard-backup: refused, the guard is armed\"}; /system/backup/save name=tf-guard dont-encrypt=yes"
/system/script/set tf-guard-restore dont-require-permissions=yes policy=ftp,reboot,read,write,policy,test,sensitive source=":if ([:len [/system/scheduler/find where name=\"tf-guard-revert\" disabled=no]] = 0) do={:error \"tf-guard-restore: refused, the guard is not armed\"}; :log warning \"tf-guard-revert: restoring the backup taken before the last apply\"; /system/backup/load name=tf-guard password=\"\""
```

The scripts must be owned by an admin (never `tf-apply`: a script `tf-apply`
creates loses the flag and gets its policy cut). Before every arm the guard
checks that each exists exactly once, is valid (the `invalid` field must be
present and false), has the flag, an owner other than `tf-apply`, a policy set
equal to the one above (order ignored, nothing extra), and exactly the source
above. If anyone changes a script, the guard refuses to arm (and names the
wrong field, never the source) until it matches again.

**Why the scripts check the guard's state.** Any API user, even the read-only
`tf-plan`, can run a `dont-require-permissions` script. So `tf-guard-backup`
refuses (`:error`) while any `tf-guard-revert` entry exists, which stops a
read-only credential from re-saving the backup during an armed window, and
`tf-guard-restore` refuses unless an enabled one exists, which stops one from
triggering a restore and reboot at will. The restore needs its own entry to
still exist: a fired one-shot entry stays, with run-count 1, until it is
removed.

**What `tf-apply` can do (accepted risk, owner, 2026-12-19).** It can rename
or delete files, so it could make the restore load an older backup, or delete
the backup so the restore fails. It can also write raw bytes through
`/rest/execute` (`/file/add` with hex escapes makes a binary file), so whoever
holds its credential can forge a backup, create its own `tf-guard-revert`
entry, run the restore and so become an admin. The owner accepts this: `tf-apply` already has `write`
and `sensitive`, so its credential already controls the router's network
configuration, and an admin adds only user and password management and
persistence. Container device-mode is off. Mitigations: no other `.backup`
files on the router (arm checks), rotating `ROUTEROS_TF_APPLY` if it leaks,
and the read-only split still holds for `tf-plan`. The restore's armed check
protects only against `tf-plan`: `tf-apply` can create the armed state itself.

**Accepted `tf-plan` risks.** The CI plan config's credential lives on the
self-hosted runner. With it, someone can: trigger the restore early during an
armed window (the apply is undone); trigger restore-and-reboot after a failed
load leaves an enabled entry, until someone removes it by hand; run the
backup script over and over when not armed (flash wear).

**The backup file.** `tf-guard.backup` stays on the router between applies,
unencrypted. Measured on 2026-12-19 for both `tf-plan` and `tf-apply`:
`GET /rest/file?name=tf-guard.backup&.proplist=contents` returns 200 with no
contents value, and `POST /rest/file/read` is refused ("not enough
permissions"). Downloading it needs `ftp`, winbox or web access, which only
admins have: `tf-apply` has `sensitive` but no `ftp`, and `tf-plan` has
neither. The guard doesn't need `ftp`. Because of the accepted forge path
(see "What `tf-apply` can do"), whoever holds `tf-apply` can become admin and
so read it too.

Where it runs: the `terraform-apply` apply job, for any stack with a
`_routeros_guard.json` (this one), and `task tf:apply STACK=network`, which
for this stack accepts only a saved plan
(`task tf:apply STACK=network -- <plan file>`). An apply that takes longer
than 10 minutes would be reverted mid-way; keep router changes small. Arm
records the deadline (local clock) and both apply paths refuse to start
`tofu apply` with fewer than 7 minutes left (they disarm it then; if that
fails, it stays armed: see "Cancel by hand").

Fail-closed rules: `needs-guard` exits 10 only for "no router change"; any
other code, a crash included, arms. A router change whose provider alias isn't
a site in `_routeros_guard.json` (a `house` resource before its site is added)
is refused (exit 2), and so is an apply of a stack that has `_apply_env.json`
but no `_routeros_guard.json`. If arming fails after the backup was saved, the
script removes its own `tf-guard-revert` and checks it is gone; if it can't, it
prints `THE REVERT WILL FIRE at <time>` for that site (and exits non-zero).
Without a valid `ROUTEROS_GUARD_RUN`, arm and disarm refuse.

The scheduler entry's start date and time are the router's local clock plus
10 minutes. A daylight-saving change inside the window would shift the revert
by an hour (the script does not compute that); don't apply router changes
within 10 minutes of a time change.

**Fire drill (mandatory before the first real apply).** Prove the revert works
once, on purpose. First, run `tf-guard-backup` as either user, then, with no
entry, run `POST /rest/system/script/run` on `tf-guard-restore` as `tf-plan`:
it must return HTTP 400 and the router must not reboot. Next, the
disabled-entry refusal: as an admin add a disabled `tf-guard-revert` with an
empty on-event, run `tf-guard-restore` as `tf-plan` (expect HTTP 400 and no
reboot), then remove the entry. Then, from the laptop with the
`tf-apply` credentials, run `arm`
(`ROUTEROS_TF_APPLY` exported as `TF_VAR_routeros_tf_apply`, and
`ROUTEROS_GUARD_RUN` as the output of
`python3 -I .github/scripts/routeros-guard.py new-run`, the same for `disarm`;
`python3 -I .github/scripts/routeros-guard.py arm terraform/stacks/network`),
do not disarm, and about 10 minutes later confirm the router restored the
backup, rebooted (uptime reset) and `tf-guard-revert` is gone.
Check the log has the `restoring the backup` warning and not `refused, the
guard is not armed`. Then arm and
disarm once and confirm the entry is gone. **Passed on 2026-12-19** (#2902), with the helper scripts: both refusals
returned HTTP 400 with no reboot; the fired entry ran `tf-guard-restore`, which
restored the backup and rebooted about 11 s after the fire time, and the entry
was gone afterwards; arm then disarm left the uptime running. The first fire
that day failed on `/system/backup/load` without `password=""` (needed even
for an unencrypted backup), now in the restore source. The router keeps its log
in memory, so the `restoring the backup` line is lost in the reboot; the
uptime and the missing entry are the evidence. Re-run the drill after any
change to the scripts or the guard. If the entry's run of `tf-guard-restore` fails on
permissions, granting `tf-apply` more weakens the
split between the read-only and write users: that is the owner's decision, not
the script's, so stop and ask.

**Cancel by hand** (the apply was right and the router is reachable, but the
disarm failed): check that the entry's comment ends in the `(run <id>)` the
apply printed when it armed (another id is another apply's guard: leave it).
Then, as a user with write rights,
`/system/scheduler/remove tf-guard-revert`, then check
`/system/scheduler/print where name=tf-guard-revert` shows nothing. Do it
within the 10 minutes; the next apply refuses to arm while the entry exists.

**Recover:**

- *The revert fired* (the router rebooted about 10 minutes after the apply):
  the router is back on its pre-apply configuration, but the state recorded
  the apply. Plan again (`task tf:plan STACK=network` or the next CI plan):
  the diff is the change that was undone. Fix the cause before applying it
  again. The fired entry is gone (the backup predates it).
- *A failed apply for a reason unrelated to the router* still leaves the
  guard armed: the router restores the backup and reboots anyway. If the router
  is fine and the apply only failed elsewhere (a NetBox or DigitalOcean error),
  remove the entry within the 10 minutes as in "Cancel by hand", checking its
  run id first.
- *After a revert, the next push to main* re-plans `network`, which queues the
  same change again in `tofu-apply-gated`. The owner rejects that approval until
  the cause is fixed (or approves it deliberately).
- *Arming refuses: `tf-guard-revert` already exists*: another apply is running,
  a previous guard is still armed, or its load failed (missing file, script
  error: the router's log, topic `script`, says which). First make sure no
  other apply is running, in CI or on another machine: the entry is its only
  way back. Then check the router's log, uptime and configuration; if it is as
  it should be, remove the entry and apply again.
- *The router is unreachable after the revert*: the backup was taken right
  before the apply, so it holds the last working configuration; if even that
  doesn't come back, recover on site (Netinstall or the reset button), the
  same as without the guard.

Restoring a backup needs the RouterOS version the backup was made on, so
never upgrade RouterOS between arming and the revert (an apply never does).

## Providers and credentials

- `terraform-routeros/routeros`: the apartment router at the management
  router address in `inventory/sites.yaml` (`routeros_apartment_host` in
  `terraform/terramate.tm.hcl`), as the `apartment` alias
  (`provider = routeros.apartment` on every router resource). Plans log in as
  `tf-plan`, applies as `tf-apply` (below). The house router
  (CCR2116, 172.28.0.254, `routeros_house_host`; confirmed Dec 14, 2026) has its
  CA committed and `tf-plan` user ready; its `house` alias comes with its first
  import (an unused alias fails tflint).
- `digitalocean/digitalocean`: reads `DIGITALOCEAN_TOKEN` itself.
- `e-breuninger/netbox` 6.0.1: reads `NETBOX_API_TOKEN` itself; the stack's
  `provider_keys` points it at `NETBOX_NETWORK_STACK_TOKEN` (below).

Doppler keys (`tf-at-home`, in `prd`, `ci` and `ci-apply` unless noted; notes
in `.taskfiles/doppler/notes.yaml`):

- `ROUTEROS_TF_PLAN`: JSON `{"apartment": "<password>", "house": "<password>"}`,
  the read-only `tf-plan` user (group policy `read,api,rest-api`) on each
  router. Exported as `TF_VAR_routeros_tf_plan` for every plan and apply.
- `ROUTEROS_TF_APPLY` (`prd` and `ci-apply` only, never `ci`): JSON
  `{"apartment": "<password>"}`, the write user `tf-apply` (group `tf-apply`:
  policies `read,write,reboot,sensitive,api,rest-api`, address
  172.21.0.0/16), made by hand. Generated into `_apply_env.json`
  (`provider_apply_env` in `terraform/terramate.tm.hcl`), which only the apply
  paths read: CI's apply job (`tf_export_apply_env`, right before
  `tofu apply`) and `task tf:apply`. Exported as `TF_VAR_routeros_tf_apply`.
  The provider uses `tf-apply` when that variable is set and `tf-plan`
  otherwise. Both variables are ephemeral, so a saved plan doesn't store them
  and `tofu apply <plan>` reads them again: a plan made as `tf-plan` (the CI
  apply job's re-plan, or the laptop's `task tf:plan -- -out=...`) is applied
  as `tf-apply`. The guard uses the same user and password. The device-mode
  `scheduler` feature must be on for the guard, and the two helper scripts
  must exist ("The guard").
- `DIGITALOCEAN_TOKEN`: in `ci` a read-scope token (PR plans, drift). In
  `ci-apply` and `prd` a custom-scoped write token (created Dec 14, 2026, no
  expiry). It needs at least `firewall` create/read/update/delete and `droplet`
  read and update (backups); the owner gave it broader write scopes for
  DigitalOcean resources this stack will manage later. Check its scopes
  whenever a new resource type is added here.

- `NETBOX_NETWORK_STACK_TOKEN`: written by the `netbox` stack (laptop-only; not
  the network collector's `NETBOX_NETWORK_TOKEN`). In `prd` and `ci-apply` the
  `network-stack` user's token: view on the inventory models, and add, change and
  delete only on VMs, VM interfaces and IP addresses of the `digitalocean-sfo3`
  cluster. In `ci` the `network-stack-plan` user's view-only token.

The house router's write user comes with its first import.

### TLS

The provider can verify against a CA file (`ca_certificate`) or skip
verification (`insecure`); it has no fingerprint pinning, so the Doppler
`ROUTEROS_TLS_FINGERPRINTS` pins (used by the NetBox tasks) can't be used.
The stack keeps `insecure = false` and sets `ca_certificate` to
`routeros-ca/<site>.pem` in the stack directory: each router's own small CA
(public data; `local-ca` on the apartment RB5009, `house-rest-api-ca` on the
house CCR2116), so that CA is the only trusted root. The `rest-api`
certificate each router serves is signed by it and carries the router's
management IP in its subject alternative names (172.20.254.1, 172.28.0.254),
which Go's TLS check needs; checked on Dec 14, 2026. Reissuing the server
certificate from the same CA needs no change here; replacing a CA means
exporting it again (`/certificate export-certificate <ca> file-name=...`, no
passphrase, so no key) and committing it. Never `insecure = true`.

## CI

Tagged `ci-apply` and `ci-apply-gated` (every change waits for the owner's
approval in `tofu-apply-gated`). `ci-skip` is dropped: `ROUTEROS_TF_PLAN` and
`DIGITALOCEAN_TOKEN` exist in `tf-at-home` `ci` and `ci-apply`, so CI plans the
stack on PRs and drift-checks it nightly. The apartment router's
resources make every plan contact it, so the runner's firewall
(`github_runner_allowed_lan` in
`ansible/roles/github-runner/defaults/main.yaml`) must allow 443/tcp to each
router it plans (172.20.254.1 since #2853). From the laptop: `task tf:plan STACK=network` (with approval); it needs a direct path to
172.20.254.1:443 from the apartment's trusted VLAN, since the router's REST API
accepts only 172.21.0.0/16 (a ZeroTier route to 172.20.0.0/14 sends the
laptop's ZeroTier address instead, and the router drops the TLS handshake).

## The ZTNet droplet in NetBox

`ztnet_netbox.tf` writes the droplet into NetBox from
`digitalocean_droplet.ztnet`: the VM `ztnet.rtrox.io` (cluster, site, role,
status, vCPUs, memory, disk), its `eth0`, the IP `<ipv4>/32` (DNS name
`ztnet.rtrox.io`) and the VM's primary IP, all tagged `managed-by-terraform`.
The site `digitalocean`, cluster `digitalocean-sfo3` and role `ztnet` are looked
up by name; the `netbox` stack (`cloud.tf`) owns them, so apply it first. Data
flows one way: the `netbox` stack never reads this one, and this one creates no
scaffolding.

- **Tags and the Ansible inventory:** the stack does not set `ansible-managed`,
  and ignores tag changes. That tag is the owner's step: `inventory/netbox.yaml`
  puts an untagged host in `unmanaged` and only a tagged, active host in its
  role group (`ztnet`), and the plays and `facts.yaml` (`all:!offline:!unmanaged`)
  skip `unmanaged`. Add the tag in NetBox when the host is ready (before its
  bootstrap).
- **Fact play:** it owns the platform and the custom fields (`os_version`,
  `kernel`, `facts_updated`), so they are in `ignore_changes`. `facts.yaml`
  treats any NetBox VM (`is_virtual`) as a VM, not only cluster `pve`, so it
  can record this host once it is tagged.
- **Disk:** the droplet's GB times 1000, because the repo's NetBox sets no
  `DISK_BASE_UNIT` (default 1000).
- **inventory-diff:** `task netbox:inventory-diff` lists `ztnet.rtrox.io` as a
  NetBox-only host until #2771's exclusion merges.
- **NetBox sits behind this stack's own routes:** `netbox.rtrox.io` is on
  mini's envoy-internal (172.19.32.1), which the runner reaches through the
  router's static routes to 172.19.32.0/24 (`routeros_ip_route.apartment`). If
  those routes or mini break, NetBox is unreachable, so every CI plan of this
  stack fails, including the one that would fix the routes. Use the laptop
  recipe below. Before a write user exists, consider moving the ULA prefix to a
  Doppler `secret_vars` key so router plans don't need NetBox.
- **If NetBox is down** (CI plans of this stack fail too), a laptop plan of
  everything else needs:
  `task tf:plan STACK=network -- -exclude=data.netbox_site.digitalocean -exclude=data.netbox_cluster.digitalocean_sfo3 -exclude=data.netbox_device_role.ztnet -exclude=netbox_virtual_machine.ztnet -exclude=netbox_virtual_machine_interface.ztnet_eth0 -exclude=netbox_ip_address.ztnet -exclude=netbox_primary_ip.ztnet -exclude=data.netbox_prefix.apartment_ula -exclude=routeros_ipv6_neighbor_discovery.apartment_default -exclude=routeros_ipv6_address.apartment_trusted_ula` (the last three leave out the ULA lookup and what reads it: the apartment IPv6 ND entry and trusted's ULA address)
- **Token:** `network-stack` can write only this VM name, in this cluster and
  role, and its interfaces and IPs (netbox stack README). It can set `dns_name`
  on its own IP, so DNS and Kea tooling that reads NetBox must filter that
  cluster.

CI reaches NetBox with no firewall change: `netbox.rtrox.io` is on mini's
envoy-internal, and `github_runner_allowed_lan` already allows 443/tcp to that
address (the pocket-id rule). The runner resolves the name through the internal
Knot zone like any other host.
