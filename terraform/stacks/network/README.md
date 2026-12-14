# network

The two Mikrotik routers (RouterOS 7, REST API) and the ZTNet droplet
(DigitalOcean), brought under OpenTofu in migration phase 6 (#2555). This is
the skeleton: providers and credentials only, **no resources, no imports**.

## Plan for the stack

Everything is imported first, without changing it, then managed. Import order
(#2555, step 3), each step its own PR with a clean plan (no diff) before the
next:

1. DHCP servers and DNS settings.
2. Static leases.
3. VLANs and addresses.
4. Firewall rules, last (a wrong rule can cut off the management path).

The ZTNet droplet's import comes with moving its public record out of the
`dns` stack; that PR touches `dns` too.

## The guard requirement

Router changes are the one place a bad apply locks the owner out. No write
credential exists yet. Before any apply to a router, the stack gets a guard
(an auto-revert such as RouterOS safe mode or a scheduled rollback, designed in
its own PR) and a separate write user. Until then the credentials below are
read-only, so a plan or apply can't change a router.

## Providers and credentials

- `terraform-routeros/routeros`: the apartment router at the management
  router address in `inventory/sites.yaml` (`routeros_apartment_host` in
  `terraform/terramate.tm.hcl`), user `tf-plan`. The house router (CCR2116,
  172.28.0.254, `routeros_house_host`; confirmed Dec 14, 2026) has its CA
  committed and `tf-plan` user ready; its provider comes as a `house` alias in
  the first import PR, with the apartment one becoming `apartment` (an unused
  alias fails tflint, so neither is added before a resource uses it).
- `digitalocean/digitalocean`: reads `DIGITALOCEAN_TOKEN` itself.

Doppler keys (`tf-at-home`, in `prd`, `ci` and `ci-apply`; notes in
`.taskfiles/doppler/notes.yaml`):

- `ROUTEROS_TF_PLAN`: JSON `{"apartment": "<password>", "house": "<password>"}`,
  the read-only `tf-plan` user (group policy `read,api,rest-api`) on each
  router. Exported as `TF_VAR_routeros_tf_plan`.
- `DIGITALOCEAN_TOKEN`: read scope.

The write users and tokens come later, with the guard.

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
approval in `tofu-apply-gated`), and for now also `ci-skip`: CI's provider
credential export stops on a key missing from `tf-at-home` `ci` or `ci-apply`,
so without the tag every PR plan and the post-merge apply of this stack would
fail until the owner has made the keys. Drop `ci-skip` in the PR that adds the
first import, once the keys and the CA file exist, and the runner's firewall
(`github_runner_allowed_lan` in `ansible/roles/github-runner/defaults/main.yaml`)
allows 443/tcp to each router it plans. Until then plan from the laptop only,
with approval (`task tf:plan STACK=network`), and only once
`ROUTEROS_TF_PLAN` and `DIGITALOCEAN_TOKEN` exist in `tf-at-home/prd`
(`task tf:*` exports every provider row and stops on a missing key).
