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

**Apartment follow-ups, batch 1 (#2555; the first router writes, so it must
not merge before the auto-revert guard (#2890) is live and its fire drill
(#2902) has passed):**

- `/ip/dns` is managed (`apartment_dns.tf`). The provider has no importer for
  it, so this is a create: a `set` of the values the router has now
  (forwarders 1.1.1.1 and 1.0.0.1, remote requests allowed, no DoH). Stop
  managing it only with `removed { lifecycle { destroy = false } }`: its
  Delete turns remote requests off.
- The fallback DHCP networks are unchanged: they hand out the router as DNS
  (owner decision, 2026-12-17).
- `dhcp-local` and its pool `pool-root` are removed (a destroy on the router;
  neither a network entry nor a 192.168.88.x address was ever in the stack).
  `moved` blocks send only those two to undeclared addresses, so
  `prevent_destroy` stays on everything else; delete the `moved` blocks after
  the apply.
- MAC Telnet and MAC WinBox are limited to the `mgmt` interface list
  (`ether8-mgmt` and `vlan-10-mgmt`). Neighbor discovery is deferred: the
  NetBox network collector builds the router's cables from LLDP.
- Filter rule order is enforced with `routeros_move_items` (IPv4 and IPv6,
  input and forward). `routeros_move_items` has no read, so for the first
  apply a precondition compares the live rules of each chain (a
  `routeros_ip_firewall` / `routeros_ipv6_firewall` data source) with the
  recorded order and fails the plan on a difference; delete that precondition
  and the data sources right after the first apply, and before the next rule
  add or reorder (a new rule's id is unknown at plan, so the apply would fail
  after creating the rule; #2555). Another precondition fails the
  plan if a rule is in the map but not the `_order` list or the reverse. To
  add a rule, add its entry to the chain's map and its key to the chain's
  `_order` list at the position it must have; one apply creates it (at the end
  of the table) and moves it. NAT and raw have no order lists (one rule, and
  two disabled rules).
- Still by hand under the guard: turning off plain `www` (80) in
  `/ip/service`, which the provider can't import.

The ZTNet droplet is imported. Its public record stays in the `dns` stack,
and the Ansible `ztnet` role runs its nightly backup.

## The guard requirement

Router changes are the one place a bad apply locks the owner out. No write
credential exists yet. Before any apply to a router, the stack gets a guard
(an auto-revert such as RouterOS safe mode or a scheduled rollback, designed in
its own PR) and a separate write user. Until then the credentials below are
read-only, so a plan or apply can't change a router.

## Providers and credentials

- `terraform-routeros/routeros`: the apartment router at the management
  router address in `inventory/sites.yaml` (`routeros_apartment_host` in
  `terraform/terramate.tm.hcl`), user `tf-plan`, as the `apartment` alias
  (`provider = routeros.apartment` on every router resource). The house router
  (CCR2116, 172.28.0.254, `routeros_house_host`; confirmed Dec 14, 2026) has its
  CA committed and `tf-plan` user ready; its `house` alias comes with its first
  import (an unused alias fails tflint).
- `digitalocean/digitalocean`: reads `DIGITALOCEAN_TOKEN` itself.
- `e-breuninger/netbox` 6.0.1: reads `NETBOX_API_TOKEN` itself; the stack's
  `provider_keys` points it at `NETBOX_NETWORK_STACK_TOKEN` (below).

Doppler keys (`tf-at-home`, in `prd`, `ci` and `ci-apply`; notes in
`.taskfiles/doppler/notes.yaml`):

- `ROUTEROS_TF_PLAN`: JSON `{"apartment": "<password>", "house": "<password>"}`,
  the read-only `tf-plan` user (group policy `read,api,rest-api`) on each
  router. Exported as `TF_VAR_routeros_tf_plan`.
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

The RouterOS write users come later, with the guard.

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
