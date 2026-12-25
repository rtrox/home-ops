# Home-Ops Repository Context

> **Important**: This document should be kept up-to-date with each significant architectural change to ensure AI agents and contributors have accurate context.

## Overview

This repository implements a GitOps-managed Kubernetes infrastructure using FluxCD, running one cluster: Mini (primary, modern pattern). The infrastructure is built on Talos Linux with a focus on automation, high availability, and disaster recovery.

> Chongus (the original primary cluster) was decommissioned and its config removed from this repo. Its `actions-runner-system` namespace was deliberately not migrated to Mini -- not currently needed, can be re-added later if that changes. Full history is in git. Its `database` namespace (CloudNativePG, redis) *has* been re-added to Mini, rebuilt from that same git history -- see [CloudNativePG & Valkey (`database` namespace)](#cloudnativepg--valkey-database-namespace) below.

> Bitty (the secondary cluster) was decommissioned and its config archived, not deleted, at `.archive/bitty/` (2026-11-04). A new Bitty is planned; the archive is kept as reference for that rebuild, since it holds hardware details like the Talos install-disk selectors. Nothing in `.archive/` is deployed, and Renovate doesn't track it.

## Key Principles

1. **Always follow Mini's patterns** for new work
2. **Use ExternalSecrets + Doppler** for all secrets
3. **Pin images to SHA256** for reproducibility
4. **One OCIRepository per app** for isolation
5. **Components over copy-paste** for reusability
6. **Gateway API over Ingress** for HTTP routing (prefer envoy-internal)
7. **Flux Kustomization dependencies** for ordering
8. **Volsync for stateful apps** with dual-backend
9. **Resource limits** on all containers
10. **Test with flate** before committing
11. **Prefer Helm charts** over raw manifests for easier management
12. **Keep CLAUDE.md updated** with each significant change to patterns or architecture
13. **No device fingerprints in git**: no MAC addresses, Wi-Fi SSIDs, AP BSSIDs, or the sites' own WAN and tunnel endpoint addresses (public service IPs such as the ZTNet droplet's are fine) anywhere in the repo (code, docs, comments, commit messages). MAC addresses live in NetBox (#2573).
14. **Core infrastructure never depends on DHCP**: ns3/ns4, mini's nodes, pve, the NAS and the VMs must have static addresses. ns3/ns4 get theirs from the Ansible `static-network` role (from the inventory) and become static at their next reboot after the apply; mini's nodes have static-address patches merged (#2591; rollout in `clusters/mini/talos/STATIC-ADDRESSES.md`).

## Infrastructure Migration (in progress)

Terraform has moved from the private `terraform-record` repo (now archived) into this repo, reorganized by consumer; the migration goes on with internal DNS, the network and the move back to the house. Garage storage and the Proxmox-hosted CI runner are in place. The design lives in two docs the repo owner keeps outside the repo: **Home infrastructure: target architecture** and **Home infrastructure: migration plan** (nine phases, 0 to 8, each with tasks and exit checks).

**Current phase:** 5 (internal DNS: a hidden Knot primary on a Proxmox VM, then secondaries and Blocky forwarding). Phases 0, 1, 2 and 4 are done (phase 0's last item, the Alertmanager scale-to-zero check, passed on 2026-12-09; phase 2's moves of `clusters/mini`, `curt` and `proxmox` to `ci-apply` are done, so the laptop-only stacks are `foundation` and `netbox`). Phase 1 built the R2 backend, the Terramate skeleton, the inventory, the `proxmox` stack, the CI runner with read-only PR plans, and apartment DNS (dns-a1 on Proxmox, dns-a2 in mini; dns-a2 retired 2026-12-16 and dns-a1 2026-12-17, #2847: the apartment's DNS is ns3/ns4 now); its Knot spike passed, so the internal zone's primary is Knot, not BIND. Phase 2 moved every stack out of terraform-record, now archived. `ci-apply` stacks: `dns`, `clusters/mini-services`, `truenas`, `clusters/mini`, `curt`, `network` (gated), `observability` (healthchecks.io checks), `proxmox` (always gated). Phase 4 replaced MinIO with Garage on the NAS. Phase 3 (Doppler renames) runs separately.

**`terraform/`** holds the new stacks (`terraform/stacks/<name>/`, each with a `stack.tm.hcl`), orchestrated by the open-source Terramate CLI.
- **Generated files:** `terraform/terramate.tm.hcl` generates each stack's `_backend.tf`: the S3 backend on the R2 bucket `tofu-state`, keyed by stack path, with `use_lockfile` and enforced state encryption. Never edit a generated file (they start with `// TERRAMATE: GENERATED`); change `terramate.tm.hcl` and run `task tf:generate`. A pre-commit hook and the `terraform-check` CI job fail on stale generated files.
- **Credentials:** `task tf:init|plan|apply STACK=<name>` reads the R2 credentials and `TOFU_STATE_PASSPHRASE` from Doppler `tf-at-home/prd` into the environment. Those tasks use the read-write R2 token: the lead runs `task tf:plan|apply` only with the owner's per-command approval (see Rules); subagents only run `tofu validate` with `init -backend=false`.
- **Provider credentials come from the environment, never a `doppler_secrets` data source** (a data source is stored in state, so it would put a whole Doppler config in every stack's state, and CI's plan job can decrypt state). Terramate generates, per stack, `_provider_env.json` (`[{env, project, key}]`) from the stack's `providers`, `doppler_writes` and `secret_vars` globals plus the `provider_env` table in `terramate.tm.hcl`. `task tf:*` exports those variables from `tf-at-home/prd` and `hosts-at-home/prd`, and CI's `tf_export_provider_env` (`tf-ci.sh`) does the same from the `ci` configs (plans, drift) or `ci-apply` (applies), per stack, masked. Providers read their standard variables (`CLOUDFLARE_API_TOKEN`, `PROXMOX_VE_API_TOKEN`); a provider with no environment variable for its credential (garage) gets it as a generated sensitive variable, exported as `TF_VAR_<name>` by its `provider_env` row. A stack can set the `provider_keys` global (`{ cloudflare = "CLOUDFLARE_DNS_TOKEN" }`) to read its own scoped key instead of the provider's default, so each stack gets only its own permissions (foundation creates the tokens). Any other secret a stack needs is a sensitive variable: add it to the stack's `secret_vars` (`{ name = { project, key } }`), which generates `variable "<name>"` and exports `TF_VAR_<name>`; unless the stack is `laptop-only`, the key must exist in `tf-at-home/ci` (and `ci-apply`) too; laptop-only stacks never run in CI, so keep their keys out of it. A new provider adds its entry to `provider_env`. To destroy the last `doppler_secret` of a config, move that config from `doppler_writes` to `doppler_writes_retiring` for one apply: it keeps the provider alias (generated `_providers_retiring.tf`) so the destroy can run, then drop it and `task tf:generate`. The runner's CI tokens only read the `ci` configs; those hold read-only tokens for `k8s-at-home/min-ci` and `ansible/prd`.
- **Laptop-only stacks have their own state passphrase:** for a stack tagged `laptop-only` (e.g. `foundation`), `task tf:*` sets `TF_VAR_state_passphrase` from `TOFU_STATE_PASSPHRASE_LAPTOP` instead, and stops if it's missing, never falling back. CI holds the shared passphrase and a read-only R2 token that reads every key, so it can download those states but never decrypt them. The owner keeps a Bitwarden copy, since losing it makes the state unreadable. To rotate either passphrase, use [docs/STATE_PASSPHRASE.md](docs/STATE_PASSPHRASE.md) (a read-only `_PREVIOUS` fallback, then re-encrypt every stack).
- **CI plans:** `.github/workflows/terraform-plan.yaml` plans changed stacks on the self-hosted runner with the Doppler `ci` configs (read-only; the pocket-id API keys are scoped (v3, set in pocket-id's account settings, Dec 2026; these are all "Administration" scopes in pocket-id's terms): `ci` has read scopes only (users, groups, clients, claim mappings, APIs, configuration, audit log), so it can read users' names and emails but can't write or mint keys; `ci-apply` has read and write on users, groups, clients, claim mappings, APIs (since Dec 2026, for proton-mcp's API) and configuration; neither has `admin-access:write` or `account:*`; `-lock=false`) and posts only resource headers and counts. A stack lists addresses CI can't read in `ci-plan-exclude.txt` (proxmox: the ACME plugin, which needs `Sys.Modify`); plan those from the laptop; the post-merge `plan-full` job and the apply job (ci-apply token) plan the full stack (see the `terraform-apply.yaml` header).
- **`infra.yaml`:** an app declares stateless infra needs next to its HelmRelease, in `cluster-apps/mini/<ns>/<app>/infra.yaml`. Today that is `oidc: {callback, groups, name?, public?}`: the `clusters/mini-services` stack creates the pocket-id client and writes `<APP>_POCKETID_CLIENT` to Doppler `k8s-at-home/min-ci`, which the app's ExternalSecret reads via the `doppler-ci` store (see that stack's README). Terramate's `watch` takes no globs, so `tf_infra_changed` in `tf-ci.sh` adds the stack to PR plans.
- **CI and stack tags:** `terraform-plan` (PRs), `terraform-apply` (merge to main) and `terraform-drift` (nightly, 03:30 Pacific) share `.github/scripts/tf-ci.sh`. Stack tags in `stack.tm.hcl`: `laptop-only` (CI never plans, applies or drift-checks it; its own state passphrase), `ci-skip` (CI skips it the same way but it keeps the shared passphrase: for a stack CI cannot plan yet), `ci-apply` (opt-in to apply-on-merge), `ci-apply-gated` (with `ci-apply`: ANY change waits for owner approval in `tofu-apply-gated`, e.g. `proxmox`; checked at the pushed commit and the previous one, so removing the tag can't skip the approval; a stack that reads the `hosts-at-home` (Proxmox) credential is gated the same way, tag or not; the apply job refuses to run such a stack ungated, and gated stacks are applied after ungated ones). Otherwise gating is dynamic, not a tag: a `ci-apply` stack applies straight after merge in the `tofu-apply` Environment (no reviewers), unless its post-merge plan has any destroy, replace or forget, or a create of a type in `TF_GATE_ON_CREATE` (`tf-ci.sh`; read from `tofu show -json` of the saved plan, failing closed), in which case that stack's apply job waits for owner approval in `tofu-apply-gated`; the apply job re-checks its own re-plan. A plan with changes (outputs-only included) in a stack the pushed range (`github.event.before`..HEAD) didn't change also waits (`tf_changed_stacks`/`tf_stack_changed`: Terramate's changed list, so its `watch` files and local modules, plus `tf_infra_changed`; `*.md` files don't count, so a README or MIGRATION edit can't un-gate drift), with the reason "changes not from this merge (NetBox, drift, or an earlier merge that wasn't applied)": a NetBox edit no longer rides along ungated on an unrelated merge. Any other file in a stack, its modules or its `watch` list still counts, so the approver of such a merge should know it can apply drift: an `inventory/hosts.yaml` edit un-gates dns (and proxmox, gated anyway), and a `terramate.tm.hcl` change that regenerates every stack's files un-gates them all. That covers a replaced run's changes (GitHub keeps only the newest pending run), the next push after a failed plan or apply (a rerun keeps its range), and a rejected approval too. An unknown range gates every stack with changes: `workflow_dispatch` (no `before`), a force-push (`before` missing or not an ancestor of HEAD), or a terramate or git failure. A stack that reads a file outside its directory must list it in `watch`, or legitimate changes to that file need an approval. Changes riding along in the plan of a stack the PR does change still apply ungated (the hash covers headers and counts only), so NetBox-reading stacks keep value postconditions. Apply jobs read Doppler `tf-at-home/ci-apply` with the Environment secret `CI_DOPPLER_TF_APPLY`; the key names are in the `terraform-apply.yaml` header. A stack with `ci-plan-exclude.txt` (proxmox) is planned in full post-merge by a separate plan job bound to the `tofu-apply` Environment (ci-apply credentials, plan only); the read-only plan job and nightly drift keep the excludes. The apply job refuses any plan that changes the runner's own VM (`proxmox_virtual_environment_vm.vm["runner"]`): apply that from the laptop. Nothing uploads or prints a plan. An approval that waits over 24 hours trips the healthchecks.io check `tofu-apply-approval` (`/start` and success pings from `terraform-apply`). Drift ignores a stack whose apply is waiting (for up to 48 hours), queued or running (`tf_pending_applies` in `tf-ci.sh`); a rejected or failed apply counts as drift.
- **Router apply guard** (#2555): the `network` stack plans as the read-only `tf-plan` RouterOS user; applies run as `tf-apply`, whose password only the apply paths export (an ephemeral variable fed from `provider_apply_env`, generated into `_apply_env.json`). `_routeros_guard.json` lists the sites. Before applying a plan that changes a `routeros_*` resource, `.github/scripts/routeros-guard.py` (run with `python3 -I`) arms a backup restore 10 minutes out (it runs the admin-owned helper script `tf-guard-backup`, checked exactly first, to save an unencrypted backup, then adds a one-shot scheduler entry that runs `tf-guard-restore`, which restores it and reboots the router; `tf-apply` can run those scripts but not change them, except through the accepted backup-forge path in the README); it is disarmed after a successful apply, so a failed apply or dead job reverts the router. A crash in the decision means guard, never skip. See `terraform/stacks/network/README.md`, "The guard".
- **Only `foundation` creates B2 keys** (owner's rule, Dec 2026: CI apply credentials never create credentials). A B2 key with `writeKeys` can mint keys with any capability it lacks (`deleteFiles`, `bypassGovernance`), so it's master-equivalent. `foundation/b2_keys.tf` makes every consumer key (bucket-limited, no `deleteFiles`) and writes its Doppler secret; the buckets stay in their stacks and the keys look them up by name. A ci-apply stack that hands a key on (truenas: Cloud Sync, the Kopia off-site job) reads it through `secret_vars`. CI's B2 apply key (`ci-apply`) manages bucket settings only; it's account-wide, so it could still add lifecycle rules to unlocked buckets (truenas README, "In CI").
- **TSIG keys of the internal zone** (phase 5): `foundation/tsig_keys.tf` mints five HMAC-SHA256 keys (`external-dns`, `transfer`, `tf-apply`, `tf-plan`, `kea-ddns`) and writes each to the Doppler config its consumer reads: `KNOT_TSIG` (all five, for the Knot primary VM's Ansible role), `KNOT_TRANSFER_TSIG` and `KEA_DDNS_TSIG` (for the `kea` role on ns3/ns4) in `ansible/prd`, `EXTERNAL_DNS_TSIG` and `KNOT_TRANSFER_TSIG` in `k8s-at-home/min-ci`, `DNS_UPDATE_KEY{NAME,ALGORITHM,SECRET}` in `tf-at-home` prd and ci-apply (tf-apply) and ci (tf-plan), the names the hashicorp/dns provider reads. Rotation is a `-replace` from the laptop (foundation `MIGRATION.md`).
- **Internal zone writers:** besides `dns` (hosts, apex, mail), `truenas` (the `*.nas` service names, at the NAS's apps address from NetBox), `clusters/mini` (`mini.rtrox.io`) and `proxmox` (its VMs' A records and PTRs, every host of the inventory's `vms` groups, `proxmox/dns.tf`, #2919; the `dns` stack skips them) write their own names into Knot with the `dns` provider (`internal_records.tf`, `dns.tf`). A Knot outage blocks CI plans of all four (proxmox included, the stack that rebuilds knot-primary: plan it from the laptop with its excludes), and untargeted laptop commands need their `-exclude=` flags (stack READMEs). Kea DHCP-DDNS on ns3/ns4 (key `kea-ddns`, issue #2556) may write only names strictly below `apt.rtrox.io` and, in the apartment's reverse zones, only PTRs in the DHCP pools' /24s (Knot ACL `update-owner`/`update-type`: Knot confines Kea); static hosts' PTRs are the `dns` stack's (`internal_reverse.tf`), the VMs' the `proxmox` stack's, and its `tf-apply` key may update only PTRs at exactly those names (ACL `tf-apply-reverse`, list derived by the knot role's filter, #2615, from the NetBox inventory since #2920 C3; the `dns` stack reads the frozen `inventory/hosts.yaml`, kept equal by parity, until C4). The knot role reads the DHCP pools and the `kea_reservations` subnets from NetBox too (the `netbox_ipam` lookup's `site_vlans`). The other writers are kept out of `apt.rtrox.io` by a deny ACL (`apt-not-static`, keys `external-dns` and `tf-apply`, first on `rtrox.io`) plus external-dns's `--exclude-domains=apt.rtrox.io`; the deny only matches an update whose records are all under `apt.rtrox.io`, so a mixed update would pass Knot. `task inventory:check` fails on any static or reserved address in a /24 a DHCP pool touches (Kea would own its PTR). Who writes what: [docs/INTERNAL_DNS.md](docs/INTERNAL_DNS.md#who-writes-what).
- **Generated host passwords:** the `dns` stack generates the Valkey and keepalived passwords (`random_password`) and writes them to Doppler `ansible/prd` (`VALKEY_HOUSE_PASSWORD`, `KEEPALIVED_HOUSE_PASSWORD`, and for ns3/ns4 `VALKEY_APARTMENT_PIS_PASSWORD`, `KEEPALIVED_APARTMENT_PASSWORD`; foundation makes the project and tokens), read by `task ansible:*` (nested `doppler run` of `ansible/prd` and `hosts-at-home/prd`, distinct key names). The old apartment Valkey password (`VALKEY_APARTMENT_PASSWORD`, `BLOCKY_APARTMENT`) was removed by #2887's apply. Rotate from the laptop: `task tf:plan STACK=dns` with the six `-exclude=` flags of the stack README's laptop recipe (Knot refuses the laptop's signed reads), plus `-replace=random_password.<name>` and `-out=<absolute scratchpad path>`, then `task tf:apply STACK=dns -- <that path>` and delete the file; then re-run Ansible. The `truenas` stack likewise generates the NAS BMC password (`TRUENAS_BMC_PASSWORD` in `hosts-at-home/prd`), set by the `truenas` role.
- **ZTNet droplet (Ansible `ztnet` role, #2555):** `ansible/ztnet.yaml` (its own playbook like the NAS's; `task ansible:ztnet-check|ztnet-apply`, first run `-- -e ansible_user=root`) rebuilds the DigitalOcean droplet's compose stack (images by digest; the live volume names are `external`) and runs a nightly age-encrypted (post-quantum recipients) backup to `ztnet/<date>/` in the secrets-backup bucket (`ztnet-backup.timer`, 10:00 UTC, healthchecks). Secrets: Doppler `ansible/prd` `ZTNET` (by hand), `ZTNET_BACKUP_BACKBLAZE_BUCKET` (foundation), `ZTNET_BACKUP_PING_URL` (observability). Not in `inventory/hosts.yaml` (public address, no site or VLAN): a NetBox VM `ztnet.rtrox.io` (cluster `digitalocean-sfo3`, role `ztnet`) written by the `network` stack (the owner adds `ansible-managed`); `inventory_diff.py` ignores that cluster. Runbook and restore: `ansible/roles/ztnet/README.md`.
- **Internal DNS zone records:** the `dns` stack also writes the static records of the internal `rtrox.io` zone (inventory hosts except the Proxmox VMs, which the `proxmox` stack writes, the apex A at envoy-external, a mirror of the public mail/verification records) into the hidden Knot primary with the hashicorp/dns provider (RFC 2136, TSIG). Its key comes from `DNS_UPDATE_KEY*` (`provider_env`: `tf-apply` in prd/ci-apply, `tf-plan` in ci), the server from the inventory. Knot's ACLs allow only the runner, so a laptop plan of `dns` fails on those records (exclude them, see the stack README); the job firewall allows 53/udp+tcp to the primary (Ansible `github-runner` role). Terraform's names and external-dns's stay disjoint (README); the private host records (hosts, `*.nas`, `mini`) have no Cloudflare record.
- **`netbox` (laptop-only):** NetBox's own configuration (`terraform/stacks/netbox`, e-breuninger/netbox provider): the tags (including `discovered` and `discovery-ignore`), the fact play's custom fields, the `discovered_last_seen` field and the `discovered` device role, the Kea reservation sync's trigger (`kea_webhooks.tf`: a webhook and event rule per Kea peer, signed with `KEA_SYNC_WEBHOOK_SECRET`, a `random_password` written to `ansible/prd`, #2886), and one least-privilege user, group, permissions and token per writer. Each token goes to Doppler: `netbox-export` (`NETBOX_EXPORT_TOKEN` in `k8s-at-home/min`), `ansible-facts` (`NETBOX_FACTS_TOKEN` in `tf-at-home/prd`, laptop only: it can steer the NetBox inventory), `kea` (`NETBOX_KEA_TOKEN` in `ansible/prd`), `kea-sync` (`NETBOX_KEA_SYNC_TOKEN` in `ansible/prd`: view on IPs, interfaces, MACs, devices and VMs only; the copy on ns3/ns4 for the reservation sync), `ansible-inventory` (`NETBOX_INVENTORY_TOKEN` in `ansible/prd`), `netbox-discovery` (`NETBOX_DISCOVERY_TOKEN` in `tf-at-home/prd`, laptop only), `netbox-discovery-cluster` (`NETBOX_DISCOVERY_TOKEN` in `k8s-at-home/min`, drafts only), `network-stack` (`NETBOX_NETWORK_STACK_TOKEN` in `tf-at-home/prd` and `ci-apply`: writes only the ZTNet VM, its interface and IP, for the `network` stack), `network-stack-plan` (the same key in `tf-at-home/ci`, view only), `proxmox-stack` (`NETBOX_PROXMOX_STACK_TOKEN` in `tf-at-home/prd` and `ci-apply`: VMs in cluster `pve` with a role from the inventory's `vms` groups, their interfaces, IPs and MACs, for the `proxmox` stack), `proxmox-stack-plan` (the same key in `tf-at-home/ci`, view only), `mini-stack` (`NETBOX_MINI_STACK_TOKEN` in `tf-at-home/prd` and `ci-apply`: devices named like mini's nodes, their interfaces and IPs, for the `clusters/mini` stack), `mini-stack-plan` (the same key in `tf-at-home/ci`, view only), `truenas-stack` (`NETBOX_TRUENAS_STACK_TOKEN` in `tf-at-home/prd`, `ci-apply` and `ci`, the same view-only token: the device `nas.rtrox.io` and its IPs, for the `truenas` stack), and `netbox-reserve` (`NETBOX_RESERVE_TOKEN` in `tf-at-home/prd`, laptop only: `task netbox:reserve`; IPs in the Kea reservation subnets, and changes to active `unmanaged` devices whose primary IP is empty, `dhcp` or in those subnets). It also owns the cloud scaffolding (site `digitalocean`, cluster `digitalocean-sfo3`, role `ztnet`). It runs as the owner's admin token (`NETBOX_WRITE_TOKEN`, made by hand); see its README. The #2920 inventory fields are filled once by `task netbox:seed-inventory` (the one path that edits existing objects; the sync stays create-only), and the read-only `task inventory:parity` is the gate for each phase C reader switch (docs/NETBOX.md). **`inventory/hosts.yaml` and `sites.yaml` are frozen** (`inventory/.frozen`, phase C0): edit NetBox, and `task inventory:parity` shows any drift; a pre-commit hook and the "Validate Inventory" CI job fail edits to them unless the same PR deletes `.frozen` and both files (phase E; frozen is read from the base tree, so deleting the marker alone fails), and `group_vars/` is not covered. The laptop tools (`task dns:check-internal-zone`/`check-internal-names`, `task netbox:reserve`) already read NetBox, and so do the Ansible values that came from `sites.yaml` outside the kea and knot roles (phase C2: `loki_lan_address`, `dns_apartment_reverse_zones`, the envoy-internal and router addresses of `stork-agent` and `github-runner`, the `truenas` BMC VLAN, `static-network`), through the fail-closed `netbox_ipam` lookup (`ansible/lookup_plugins/`; offline it reads `inventory/.netbox-snapshot-ipam.json`, written with the inventory snapshot). The `truenas` stack reads the NAS's apps address from NetBox (phase C4, `truenas/netbox.tf`: the one IP described `nas.rtrox.io app address`, fail closed; README "When NetBox is down"), and `clusters/mini` its nodes from `clusters/mini/talos/topf.yaml` (not NetBox, which it writes them to) and their site and prefix length from NetBox (phase C4, `clusters/mini/netbox.tf`: the `mini-nodes` prefix and its VLAN's, matched exactly, fail closed with sanity bounds; the mini-stack tokens view `ipam.prefix`); the other stacks still read the frozen YAML. **Whatever creates or manages a machine registers it in NetBox** (owner, 2026-12-17, #2917): the `network` stack the ZTNet droplet, the `clusters/mini` stack mini's three nodes (`netbox.tf`: device, interface, IP, primary IP; role, type, status, serial, platform, custom fields, local context and the MACs stay the owner's or other writers', in `ignore_changes`; a new node needs the netbox stack applied first), the `proxmox` stack every Proxmox VM (`netbox.tf`: VM, interface, MAC and primary MAC, IP, primary IP, tag `managed-by-terraform`; a destroy removes them), so `task netbox:sync` creates no VMs and no mini nodes, only their roles, the `pve` cluster and the `generic` device type; a VM in a new `vms` group needs `task netbox:sync` (for its role) and the netbox stack applied (for the token's role list) before the proxmox apply. Ansible stays facts-only.
- **NetBox discovery (draft devices):** `task netbox:discover-check` plans and `task netbox:discover` writes, both from the laptop, reading the routers' leases and ARP table. Unknown devices become drafts: role `discovered`, status `planned`, tag `discovered`. To promote one, edit it in place (name, role, type, status `active`, remove the tag, set the primary IP). Add `discovery-ignore` to junk; discovery never deletes it. The inventory excludes role `discovered`, and the preflight fails on a draft or a duplicate host. See [docs/NETBOX.md](docs/NETBOX.md#discovery-draft-devices).
- **Versions:** provider versions live in each stack's own `versions.tf`, so Renovate's terraform manager can bump them and their committed lock files. Terramate generates the repeated provider *configuration*, not the version pins.

**Lead sessions start with the migration plan doc's Handoff tab**: current state, decisions made, facts already gathered. Read and update it with the Claude Docs tools, from any machine. It replaces the local `.claude/migration/HANDOFF.md` earlier sessions used.

### Agents

Agent definitions live in `.claude/agents/`. The lead (the main session) breaks a phase into PR-sized tasks and delegates:

| Agent | Model | Effort | Use for |
| --- | --- | --- | --- |
| Lead (main session) | Opus 5.5 | high | Planning a phase, delegating, checking exit criteria, keeping the docs current |
| `recon` | Haiku 5.5 | low | Read-only extraction and comparison |
| `iac-implementer` | Sonnet 5.5 | medium | One well-specified task per worktree, validated, ready for a PR |
| `state-mover` | Opus 5.5 | high | Phase 2 stack moves and the phase 0 pocket-id reconcile |
| `plan-reviewer` | Opus 5.5 | high | Independent review of every high-risk PR: Terraform plans, state or imports, credentials and keys, Doppler writes, anything that can destroy |
| `plan-reviewer`, low-risk tier | Sonnet 5.5 | medium | Independent review of changes a revert fully undoes: Flux/Kubernetes config, CronJobs, docs |
| `docs-keeper` | Haiku 5.5 | low | Documentation after a change lands |

These model and effort levels are deliberate; the lead may set them explicitly when delegating. `plan-reviewer`'s file defaults to Opus, so the lead passes Sonnet explicitly for the low-risk tier; when in doubt, use Opus. Escalation: an implementer task that fails validation twice moves to Opus 5.5; an uncertain review on a high-risk change gets a second, independent Opus 5.5 review.

### Rules

- **Applies are gated on the owner's approval, per command.** The lead (the main session, which the owner can drive through Remote Control) may run cluster and infrastructure changes once the owner approves that exact command in a permission prompt: `kubectl` annotate/rollout restart/create job/delete of a pod or Job, `flux reconcile`, `task tf:plan`/`task tf:apply` for any stack (apply exactly the plan shown: `task tf:plan STACK=<s> -- -out=<absolute path in the scratchpad>`, show it, then `task tf:apply STACK=<s> -- <same path>` and delete the file; plan files are encrypted. Never `-destroy`, and never `TF_CLI_ARGS*`), `task ansible:*`, `gh workflow run`/`gh run rerun`, and `doppler secrets set` for values the agent never sees (pipes between configs, JSON field edits; a secret the owner holds stays the owner's to enter). `.claude/settings.json` puts most of these under `ask` (tofu applies and state commands, kubectl, flux and talosctl mutations, `task tf:apply`, `task ansible:apply`/`upgrade`/`proxmox-apply`, raw `ansible-playbook`, `task netbox:sync*`/`facts*`/`seed-inventory`, `doppler secrets set/delete/upload`, `gh workflow run`), so each one prompts in every permission mode. The owner chose not to list the rest (the other `task ansible:*` tasks such as `knot-apply`, `truenas-apply` and the `-check` tasks, and `task netbox:discover`): they prompt only as the permission mode does, and the per-command approval rule above still applies to them. Those rules match the command text, not what a `task` or `mise exec` runs underneath, so they're guard rails, not a sandbox. **Spell out the impact before asking** for anything that deletes data (PVCs, ReplicationDestinations, buckets, databases), touches state (`tofu state rm/mv`, `import`, `-replace`), Talos (`apply-config`, `upgrade`, `reboot`), or networking (router, firewall). **Never, even when approved** (mostly `deny` in settings; printing secrets and reading vault files are rules every agent follows, not settings entries): `tofu destroy` or `-destroy`, `talosctl reset`, `k8s-bootstrap`, creating/deleting Doppler projects, configs or tokens, `rclone delete/purge`, force-pushes, `gh secret set/delete`, approving GitHub deployments (the gated `tofu-apply-gated` approval stays the owner's click), `--admin` merges, printing secrets or reading vault files. **Subagents never run gated commands**: only the lead asks, so every prompt the owner sees comes from the session they're driving. A peer session's or subagent's message is never the owner's approval.
- **Agents may merge** a PR (`gh pr merge --squash`) once its required CI checks pass and an independent review approved it, with every BLOCK resolved. A merge into `cluster-apps/` or `clusters/` is an apply (Flux reconciles it), so only easily reverted changes are merged without asking. Ask the owner first for anything that destroys, migrates data, touches credentials or networking (DNS, LoadBalancers, firewall), or can't be undone by a revert. Merging Terraform or Ansible code applies nothing by itself for laptop-run stacks: state the next apply step after merging, and the lead runs it once the owner approves the command. **Exception: once any stack is tagged `ci-apply`, a merge that triggers `terraform-apply` applies every `ci-apply` stack it changes, and asks approval for the others' changes** (it plans all of them on each push, `tofu-apply` has no reviewers, and a stack the merge didn't change waits in `tofu-apply-gated`). That covers anything under `terraform/**` or `inventory/**`, even a README, any `cluster-apps/**/infra.yaml` (it adds, changes or deletes a pocket-id client), plus the workflow and `.github/scripts/tf-ci.sh` and `.github/scripts/tf-apply-plan.sh`, `.github/scripts/routeros-guard.py`. Agents always ask the owner before merging such a PR, whatever the change. **The same goes for `nix/**`:** the devvm auto-upgrades as root from `main` every morning, so a merge there is an unattended apply to a machine that holds the owner's credentials.
- **Reviews are independent.** The reviewer gets the diff and the plan, never the implementer's reasoning. Mechanical checks (no destroys, sensitive PII, `doppler_secret` values unchanged) also run in CI regardless.
- **One worktree per implementer**, and at most two implementer tracks at once, since every apply waits on a human.
- **Never print secret values.** Pulled state and exports stay in the session scratchpad and are deleted after use.
- **The repo owner does the learning-heavy parts by hand**: the Terramate skeleton, the first stack, and the Knot/external-dns spike, with the lead as pair and reviewer.

## Table of Contents

1. [Key Principles](#key-principles)
2. [Cluster Specifications](#cluster-specifications)
3. [Repository Structure](#repository-structure)
4. [Application Structure](#application-structure)
5. [Technology Stack](#technology-stack)
6. [Common Patterns](#common-patterns)
7. [Anti-Patterns](#anti-patterns)
8. [Network Architecture](#network-architecture)
9. [Naming Conventions](#naming-conventions)
10. [Common Operations](#common-operations)

**Additional Documentation:**

- [Hardware Specifications](docs/HARDWARE.md)
- [NetBox and the inventory: runbook](docs/NETBOX.md) (adding hosts, VMs, reservations; MACs)
- [Working with Reference Implementations](docs/REFERENCE_IMPLEMENTATIONS.md) *(Phase 2)*
- [Troubleshooting Guide](docs/TROUBLESHOOTING.md) *(Phase 2)*
- [Bootstrap & Recovery](docs/BOOTSTRAP.md) *(Phase 2)*

## Cluster Specifications

### Mini Cluster (Primary - Follow This Pattern)

**Summary:** 3x Minisforum MS-A2 nodes (AMD Ryzen, dual NVMe: 2TB boot + 4TB storage), primary production cluster. [Full hardware details](docs/HARDWARE.md)

**Critical Configuration:**

- **Kubernetes**: v1.36.4 on Talos v1.14.5 (source of truth: `kubernetesVersion`/`talosVersion` in `clusters/mini/talos/topf.yaml`; tuppr performs the upgrades)
- **Pod CIDR**: 10.244.0.0/16
- **Service CIDR**: 10.96.0.0/12
- **IP Range**: 172.21.31.1-3
- **Load Balancer Pool**: 172.19.32.0/24 (Cilium LBIPAM, must stay distinct from any other cluster's pool since these networks are routable to each other)
  - 172.19.32.1: envoy-internal (default, local network)
  - 172.19.32.2: envoy-external (internet via a dedicated `cloudflared` Cloudflare Tunnel, external hostname `min-ext.rtrox.io`). Its tunnel ingress covers `rtrox.io`/`*.rtrox.io` -- this won't collide with another cluster's tunnel, since each hostname's DNS record (managed per-HTTPRoute by external-dns) only points at whichever cluster's tunnel is actually serving it.
  - 172.19.32.3-.6: assigned automatically (lowest free address) to LoadBalancer Services that don't request one: scrypted-nvr, owncast-rtmp, minecraft-vanilla (qbittorrent-gluetun's SOCKS proxy became ClusterIP-only, freeing its address). Not pinned, so they can change if a Service is recreated
  - 172.19.32.53: free since dns-a2 (Blocky, the apartment's second resolver) was retired 2026-12-16 (#2847)
  - 172.19.32.200: loki-lan, Loki's push endpoint for Alloy on the Ansible DNS hosts (source-restricted to ns1, ns2, ns3 and ns4)
  - 172.19.32.201: graphite-exporter, Graphite (2003) from the NAS's reporting exporter
  - 172.19.32.203: knot-secondary, the in-cluster Knot secondary of the internal `rtrox.io` zone (UDP+TCP 53; `loadBalancerSourceRanges` limit it to the primary 172.21.99.5 and mini's nodes and pods; CoreDNS forwards `rtrox.io` here)
  - **Picking a fixed address:** `kubectl get svc -A | grep LoadBalancer` shows what's actually taken; grepping the repo for `lbipam.cilium.io/ips` misses the automatic ones. Pin new addresses high in the pool (e.g. .200+) so they can't collide with automatic ones

**Storage Classes:**

- `ceph-block` - Default for persistent data (Rook-Ceph, 3x replication, all 3 nodes' 4TB storage NVMes via `useAllDevices: true`)
- `openebs-hostpath` - Local cache/temp storage (Volsync operations, SABnzbd's unfinished downloads). Doesn't enforce PVC sizes, and shares the node's `/var` with etcd and the Ceph mons
- NFS mounts: `nas.rtrox.io:/mnt/rusty/{media,documents}/*`
- `cephClusterSpec.security.cephx` is pinned to the `aes` key type (not the v1.20 default `aes256k`), since Talos v1.14.5 still ships kernel 6.18, below the 7.0+ aes256k requires
- Rook-Ceph chart/image versions are never auto-merged by Renovate (see `.github/renovate/autoMerge.json5`) -- check the Rook/Ceph support matrix before merging one, same rule for every cluster

**Key Capabilities:**

- GPU support: every node has the AMD `amdgpu` iGPU (`siderolabs/amdgpu` + `siderolabs/amd-ucode`, applied in the cluster-wide `schematic.yaml`, referenced by `schematicId` in `clusters/mini/talos/topf.yaml`). **node03 additionally has an NVIDIA RTX 3050** (`siderolabs/nonfree-kmod-nvidia-production` + `siderolabs/nvidia-container-toolkit-production` + `nvidia`/`nvidia_uvm`/`nvidia_drm`/`nvidia_modeset` kernel modules), applied as a **node-level override** on node03 only: `schematicId: "@schematic-node03.yaml"` on its entry in `clusters/mini/talos/topf.yaml`, plus the kernel modules in `node/node03.mini.rtrox.io/`. A node-level schematic *replaces* (does not merge with) the cluster one, so `schematic-node03.yaml` repeats the full cluster extension list (amd-ucode, amdgpu, iscsi-tools) alongside the NVIDIA additions. **If more GPUs are added to other mini nodes, give that node its own `schematicId` and `node/<host>/` patch** — it won't inherit from node03 or from the cluster schematic automatically. `nvidia-device-plugin` (`cluster-apps/mini/system/nvidia-device-plugin`) self-targets node03 via the NFD label `feature.node.kubernetes.io/pci-0300_10de.present: "true"`, so no manual node pinning is needed there.
- Talos machine config is managed with [topf](https://github.com/postfinance/topf) (talhelper was archived upstream on 2026-08-26, so it can't support Talos 1.14): `clusters/mini/talos/topf.yaml` (nodes, versions, schematics, secureboot) plus strategic-merge patches in `all/`, `control-plane/`, `node/<host>/` and secrets in `secrets.sops.yaml`. `task talos:generate-clusterconfig` renders, `task talos:apply-clusterconfig DRY_RUN=true` previews (must say "no changes to apply" on every node). tuppr stays the only thing that upgrades Talos. No JSON patches (topf rejects them); use `$patch: delete`. Talos 1.14 config uses the new documents (`KubeNodeConfig`, `ResolverConfig`, `KubeletConfig`, `KubeAPIServerConfig`, ...), not the legacy `.machine.kubelet`/`.cluster.apiServer` fields; Talos rejects a config that sets both, so run `task talos:validate-clusterconfig` after any change. The network is in the documents too (#2593): `control-plane/08-network.yaml` aliases eth2 as `lan0` by bus path (`LinkAliasConfig`) and gives it the default route (`LinkConfig`), each `node/<host>/NN-static-address.yaml` adds that node's address to the same `LinkConfig`, and no `machine.network.interfaces` remain. Changing an address, its `routePriority` or the alias flaps the node's IPv4 routes, Cilium's included: follow `clusters/mini/talos/STATIC-ADDRESSES.md`. `topf.yaml`'s `talosVersion` must match what the nodes run when you `apply`: bump it with the tuppr upgrade, and apply only once the nodes have finished upgrading. **etcd encryption is owned by two permanent control-plane patches** (rotation, #2461): `13-etcd-encryption-delete.yaml` deletes the `KubeEtcdEncryptionConfig` Talos generates from the bundle (always one key named `key2`), and `14-etcd-encryption.sops.yaml` supplies the real one (key `key3`). The bundle's `secrets.secretboxencryptionsecret` no longer reaches the rendered config, so rotating that key means editing 14 (add, reorder, re-encrypt Secrets, remove), not the bundle. Never delete 13 or 14: without both, the generated `key2` config decrypts no Secret. **etcd's advertised and listen subnets and the kubelet's node IP are pinned to `172.21.31.0/24`** (`control-plane/17-etcd-subnets.yaml`, `01-node.yaml`; `clusters/mini/talos/ETCD-SUBNETS.md`): Talos 1.14.5 has only the legacy `cluster.etcd` field for etcd, and without the pin a network change could make etcd advertise an IPv6 router-advertisement address.
- Install disk: boot disk selected via the `UnattendedInstallConfig` CEL selector `disk.size < 3u * TB` (`clusters/mini/talos/all/02-install.yaml`) (picks the 2TB NVMe over the 4TB storage NVMe, which is reserved for Rook-Ceph)
- NetBox: the nodes' devices, interfaces, IPs and primary IPs are written by the `clusters/mini` stack (`netbox.tf`), from `topf.yaml`'s nodes, with their site and prefix length from NetBox's `mini-nodes` prefix and its VLAN's; adding or removing a node is a `topf.yaml`, `local.mini_node_count` and netbox-stack change (README)
- Cilium CNI with Gateway API
- External-DNS (Cloudflare)
- CloudNativePG and Valkey are live (`database` namespace). Observability (kube-prometheus-stack/Grafana/Loki/Alloy) is live.

### Bitty Cluster (Decommissioned - Archived)

**Summary:** The previous Bitty was 3x Intel NUC nodes with QuickSync iGPU. It no longer exists; a new Bitty is planned.

- Config archived at `.archive/bitty/` (`clusters/` and `cluster-apps/`, see its [README](.archive/bitty/README.md)). Reference only: nothing there is deployed, and Renovate doesn't track it, so its versions go stale
- Hardware facts: [docs/HARDWARE.md](docs/HARDWARE.md) and `.archive/bitty/clusters/talos/talconfig.yaml` (old talhelper format)
- **Do not deploy applications to Bitty** - deploy to Mini
- `flux`/`talos`/`k8s-bootstrap` tasks stay generic on `CLUSTER_NAME`, so a new Bitty built under `clusters/bitty/` works without rewriting them
- **Before a new Bitty's first volsync backup**, remove the `bitty/` lifecycle rule from the shared B2 volsync bucket in `terraform/stacks/clusters/mini/volsync.tf` (`chongus/` likewise, if that name is ever reused). Those rules hide every object a day after upload and delete it a day later, so they would silently expire the new cluster's backups within two days (32 with the bucket's 30-day compliance Object Lock). The change is an apply of `clusters/mini`, which is tagged `ci-apply`, so merging it applies it (a rule removal is not a destroy, so it should not wait for gated approval). Merge it (with the owner's approval, as for any `terraform/**` PR) and confirm the apply before the first backup runs

## Repository Structure

### Understanding Namespace Directories

Directories immediately under `cluster-apps/mini/` are **Kubernetes namespace directories**, NOT application directories. Each namespace directory:

- Represents a single Kubernetes namespace
- Contains a `kustomization.yaml` that includes namespace components and lists all apps
- Contains subdirectories for applications deployed to that namespace

### Directory Hierarchy

```text
cluster-apps/mini/
├── [namespace-name]/              # ← NAMESPACE DIRECTORY (e.g., "default", "system", "observability")
│   ├── kustomization.yaml         # Namespace config + app list
│   ├── [app-1]/                   # Application directory
│   │   ├── app/                   # HelmRelease + configs
│   │   └── ks.yaml                # Flux Kustomization
│   └── [app-2]/                   # Another app in same namespace
│       └── ...
```

### Full Repository Structure

```text
/home/rtrox/home-ops/
├── .archive/                   # Archived config, not deployed, ignored by Renovate
│   └── bitty/                 # Decommissioned Bitty cluster (clusters/ + cluster-apps/)
├── ansible/                    # Non-k8s machines (Raspberry Pis, Proxmox and its VMs, the NAS), see ansible/README.md
│   └── roles/
├── cluster-apps/               # Main FluxCD source (ACTIVE)
│   ├── base/                   # Shared across clusters
│   │   └── [app]/app/         # Cross-cluster applications
│   ├── mini/                  # Mini-specific apps (NEW PATTERN)
│   │   ├── [namespace]/       # ← NAMESPACE DIRECTORY (K8s namespace)
│   │   │   ├── kustomization.yaml  # Namespace config
│   │   │   └── [app]/              # App in this namespace
│   │   │       ├── app/            # HelmRelease + configs
│   │   │       └── ks.yaml         # Flux Kustomization
│   │   ├── default/           # "default" namespace
│   │   ├── system/            # "system" namespace (privileged)
│   │   └── observability/     # "observability" namespace
│   └── components/            # Reusable Kustomize components
│       ├── blocky/            # Shared Blocky config (network/blocky)
│       ├── flux/alerts/       # Flux error notifications
│       ├── namespace/         # Basic namespace template
│       ├── privileged-namespace/  # Privileged workload namespace
│       └── volsync/           # PVC + backup templates
├── clusters/                   # Cluster definitions & bootstrap
│   └── mini/
│       ├── bootstrap/         # Helmfile-based bootstrap
│       │   ├── helmfile.d/    # 00-crds.yaml, 01-apps.yaml
│       │   ├── resources/
│       │   └── templates/
│       ├── flux/              # Flux Kustomizations
│       │   └── cluster/
│       └── talos/             # Talos configuration
│           └── clusterconfig/
├── terraform/                  # OpenTofu stacks (Terramate), see Infrastructure Migration
├── inventory/                  # Host and site inventory
├── nix/                        # NixOS flake: the devvm on pve (#2801), see nix/README.md
├── docs/                       # Runbooks
└── .taskfiles/                # Operational automation
    ├── ansible/, dns/, doppler/, flux/, inventory/, k8s-bootstrap/
    └── netbox/, sops/, talos/, terraform/, volsync/
```

## Application Structure

### Namespace Directory Structure

Every namespace directory under `cluster-apps/mini/[namespace]/` contains:

1. **`kustomization.yaml`** - Namespace configuration listing all apps
2. **`[app-name]/`** - One directory per application

### Application Directory Structure

Every application follows this standard structure within its namespace directory:

```text
cluster-apps/mini/[namespace]/              ← Namespace directory (e.g., "default", "observability")
├── kustomization.yaml                      ← Namespace config + app list
└── [appname]/                              ← Application directory
    ├── app/                                ← Application manifests
    │   ├── helmrelease.yaml                # Helm chart deployment
    │   ├── ocirepository.yaml              # Per-app chart source
    │   ├── externalsecret.yaml             # Doppler secret integration (optional)
    │   ├── kustomization.yaml              # Kustomize resources list
    │   └── config/                         # ConfigMap sources (optional)
    │       └── [config-files]
    └── ks.yaml                             ← Flux Kustomization (orchestrator)
```

**Key Files:**

- **Namespace `kustomization.yaml`**: Lists all apps, includes namespace components
- **App `ks.yaml`**: `kustomize.toolkit.fluxcd.io/v1` Kustomization (Flux resource)
- **App `app/kustomization.yaml`**: `kustomize.config.k8s.io/v1beta1` Kustomization (Kustomize resource list)
- Components included at namespace level or via `components:` field in `ks.yaml`

## Technology Stack

### New Pattern (Mini - FOLLOW THIS)

**HTTP Routing:**

- Gateway API with Envoy Gateway
- HTTPRoute resources for ingress
- Two gateways:
  - **`envoy-external` (172.19.32.2)**: Connected to Cloudflare Tunnel, internet-accessible
  - **`envoy-internal` (172.19.32.1)**: Local network only (accessible via Tailscale)
- **Default Preference**: Use `envoy-internal` unless internet access is explicitly needed by the user
- TLS certificates via cert-manager with Let's Encrypt

**Helm Charts:**

- OCIRepository per application (even if multiple apps use the same chart)
- Chart references: `chartRef.kind: OCIRepository`
- No centralized HelmRepository objects

**Secrets Management:**

- Doppler as primary secret store
- ExternalSecrets operator with ClusterSecretStores: `doppler` (`k8s-at-home/min`, the default) and `doppler-ci` (`k8s-at-home/min-ci`, secrets written by Terraform stacks CI plans, e.g. `infra.yaml` clients). `doppler-export` is only for the Doppler export job
- **Preferred Pattern**: Single Doppler secret key per app with JSON structure
  - Extract entire JSON object using `dataFrom.extract`
  - Use `target.template` to expand individual values
  - Example: `GRIMMORY` key in Doppler contains `{"mariadb_password": "...", "mariadb_root_password": "..."}`
- Every Doppler key has a note (purpose, writer, reader) from `.taskfiles/doppler/notes.yaml`, except `*_POCKETID_CLIENT`: add or remove its entry with the key; after the merge the lead pushes them with `task doppler:notes` from an up-to-date `main` (`DRY_RUN=true` first to preview; the owner's standing approval, 2026-12-23, covers this task only)
- SOPS only for bootstrap secrets (considered tech debt)
- NO postBuild substitution from SOPS secrets

**Configuration:**

- Components for reusable patterns (namespace, volsync, alerts)
- Flux Kustomization for orchestration
- postBuild substitution from ExternalSecrets when needed (minimal)

**Task Automation:**

- Taskfiles in `.taskfiles/` directory
- No scattered shell scripts

**Storage Classes:**

- `ceph-block`: Persistent application data (default)
- `openebs-hostpath`: Local cache/temp storage
- NFS mounts: Direct to NAS (nas.rtrox.io)

### HelmRelease Pattern

```yaml
apiVersion: helm.toolkit.fluxcd.io/v2
kind: HelmRelease
metadata:
  name: app-name
spec:
  interval: 1h
  chartRef:
    kind: OCIRepository
    name: chart-name
  values:
    controllers:
      main:
        annotations:
          reloader.stakater.com/auto: "true"  # Auto-reload on ConfigMap/Secret change
        containers:
          main:
            image:
              repository: ghcr.io/org/image
              tag: v1.2.3@sha256:abc123...  # ALWAYS pin to SHA256
            resources:
              requests:
                cpu: 100m
                memory: 128Mi
              limits:
                memory: 512Mi  # Memory limit is REQUIRED
```

### OCIRepository Pattern

```yaml
apiVersion: source.toolkit.fluxcd.io/v1
kind: OCIRepository
metadata:
  name: chart-name
spec:
  interval: 1h
  layerSelector:
    mediaType: application/vnd.cncf.helm.chart.content.v1.tar+gzip
    operation: copy
  ref:
    tag: 1.2.3  # Chart version
  url: oci://registry.example.com/charts/chart-name
```

**Common Charts:**

- **bjw-s app-template**: `oci://ghcr.io/bjw-s-labs/helm/app-template` - Modern, flexible chart for common app patterns (supports init containers, sidecars, persistence, etc.)

### ExternalSecret Pattern

```yaml
apiVersion: external-secrets.io/v1
kind: ExternalSecret
metadata:
  name: app-secret
spec:
  secretStoreRef:
    kind: ClusterSecretStore
    name: doppler
  target:
    name: app-secret
    creationPolicy: Owner
    template:
      engineVersion: v2
      data:
        KEY_NAME: "{{ .doppler_key_name }}"
  dataFrom:
    - extract:
        key: DOPPLER_SECRET_NAME  # Extract all keys from Doppler secret
  data:
    - secretKey: local_key
      remoteRef:
        key: DOPPLER_KEY  # Extract specific key from Doppler
```

### Flux Kustomization Pattern (ks.yaml)

```yaml
# In ks.yaml - Flux Kustomization (NOT Kustomize kustomization.yaml)
apiVersion: kustomize.toolkit.fluxcd.io/v1
kind: Kustomization
metadata:
  name: &app app-name
  namespace: &namespace default
spec:
  commonMetadata:
    labels:
      app.kubernetes.io/name: *app
  components:
    - ../../../../components/volsync  # Relative to path field, not ks.yaml location
  dependsOn:
    - name: rook-ceph-cluster
      namespace: rook-ceph
    - name: external-secrets-store-doppler
      namespace: external-secrets
  interval: 1h
  retryInterval: 2m
  timeout: 5m
  path: ./cluster-apps/mini/namespace/app-name/app
  prune: true
  sourceRef:
    kind: GitRepository
    name: flux-system        # ALWAYS use flux-system
    namespace: flux-system   # ALWAYS include namespace
  targetNamespace: *namespace
  wait: false
  postBuild:
    substitute:
      APP: *app
      VOLSYNC_CAPACITY: 10Gi
      VOLSYNC_CLAIM: *app
```

**Critical Details:**

- **sourceRef.name**: ALWAYS `flux-system` (not `home-ops` or other names)
- **sourceRef.namespace**: ALWAYS `flux-system`
- **Component paths**: Relative to `spec.path` field (e.g., `../../../../components/volsync`)
- **namespace anchor**: Use `&namespace` and reference with `*namespace`
- **app anchor**: Use `&app` for reuse in metadata, labels, and substitutions

### Volsync Backup Pattern

```yaml
# In ks.yaml - postBuild section only
postBuild:
  substitute:
    APP: app-name
    VOLSYNC_CAPACITY: 10Gi
    VOLSYNC_CLAIM: app-name
```

**Backup Backends:**

- **B2 (Backblaze)**: Daily backups, 7-day retention. Object Lock (compliance, 30 days) on the bucket, and its key has no `deleteFiles`: restic's prune hides, and the bucket's lifecycle rule deletes hidden versions 30 days later. Repositories are at `<cluster>/v2/<app>` with `VOLSYNC_B2_RESTIC_PASSWORD_V2` (new in Dec 2026, after the HCP Terraform breach; the old `<cluster>/<app>` repositories were hidden, #2893)
- **Garage** (on the NAS): Hourly backups, 24h/7d/5w retention. Secret `${APP}-volsync-garage-secret` from Doppler `VOLSYNC_LOCAL_BUCKET`; the mover gets `AWS_DEFAULT_REGION=garage` from it
- Both use Restic with S3 protocol

### Gateway API Pattern

```yaml
# HTTPRoute in HelmRelease values
route:
  main:
    hostnames:
      - app.rtrox.io
    parentRefs:
      - name: envoy-internal  # Prefer envoy-internal unless internet access needed
        namespace: network
        sectionName: https
    rules:
      - matches:
          - path:
              type: PathPrefix
              value: /
        backendRefs:
          - name: app-name-main
            port: 8080
```

### Component Usage

```yaml
# In the namespace kustomization.yaml (paths relative to cluster-apps/mini/<ns>/)
components:
  - ../../components/namespace            # Basic namespace
  - ../../components/privileged-namespace # For privileged workloads (instead of namespace)
  - ../../components/flux/alerts          # Error notifications

# In an app's ks.yaml (relative to spec.path, e.g. .../<app>/app)
components:
  - ../../../../components/volsync        # PVC + backup
```

### Apps deployed from their own repo (`proton-mcp`)

`proton-mcp` (Claude's Proton Mail access, private repo `rtrox/proton-mcp`) keeps its workload manifests in its own repo, so it follows a different pattern; reuse it for any app whose manifests live elsewhere:

- **Signed source:** the repo's CI publishes `deploy/` as an OCI artifact (`ghcr.io/rtrox/proton-mcp:deploy-main`, with the image digest it just built) and signs it with Sigstore keyless signing. The OCIRepository (`cluster-apps/mini/proton-mcp/proton-mcp/config/ocirepository.yaml`) accepts only that repo's `ci.yaml` on `main` (`verify.matchOIDCIdentity`); no credential is stored.
- **What stays in home-ops:** the ExternalSecret (the `doppler` store serves any key to any namespace), the HTTPRoute (a route can claim any hostname on the gateways) and the Terraform (`clusters/mini-services/proton_mcp.tf`: the Pocket ID API with ML-DSA-65 access tokens, and one client, secret and access grant per app in `local.proton_mcp_clients`, which is how clients are pinned, since Pocket ID's access tokens carry no `client_id`; never grant access in the UI). Not `infra.yaml`: that gives an app one client, and each app using proton-mcp gets its own. Each client's id and secret are in Doppler `k8s-at-home/min-ci` as `PROTON_MCP_<KEY>_POCKETID_CLIENT`.
- **Limited apply:** the artifact's Kustomization impersonates `proton-mcp-deployer`, and a patch forces its HelmReleases onto `proton-mcp-helm` (`config/rbac.yaml`). Both are namespace Roles with only the kinds the repo ships: never ExternalSecrets, routes or RBAC. The ValidatingAdmissionPolicy `proton-mcp-artifact` (`config/admission-policy.yaml`) limits what those kinds may contain: HelmReleases only as `proton-mcp-helm` from the app-template source home-ops pins by digest; pods with no service-account token and only namespace-local volume kinds (baseline would allow inline NFS); no token Secrets; ceph-block PVCs not bound by name; ClusterIP Services without external IPs or external-dns or Cilium annotations. Keep it in step with any new kind the repo ships. The namespace enforces Pod Security `baseline`.
- **Images** are pinned by the artifact (CI writes the digest), so Renovate has nothing to bump in home-ops for it.

### CloudNativePG & Valkey (`database` namespace)

Shared, cluster-wide database infra for apps that need Postgres or a Redis-compatible cache, in `cluster-apps/mini/database/`. Rebuilt from Chongus's git history (see the note in Overview), adjusted for Mini's Doppler and Garage conventions.

- **CloudNativePG operator** (`cloudnative-pg/app/`): installed via its own OCI Helm chart (`oci://ghcr.io/cloudnative-pg/charts/cloudnative-pg`), `crds.create: true`. Its ExternalSecrets make `cloudnative-pg-secret` (the Postgres superuser, `CNPG_ROOT_CREDENTIALS` -- `username`/`password`) and `cloudnative-pg-garage-secret` (the WAL/base-backup Garage bucket, `CNPG_LOCAL_BUCKET`: `endpoint` (a full URL)/`bucket`/`region`/`application_key_id`/`application_key`, written by the `clusters/mini` stack). The bucket has its own Secret so the cluster Kustomization's `substituteFrom` fails and retries until it exists, instead of rendering stale values.
- **Barman Cloud plugin** (`cloudnative-pg-barman-plugin/`, HelmRelease `plugin-barman-cloud`): backups and WAL archiving go through the CNPG-I Barman Cloud plugin, not CNPG's in-tree `spec.backup.barmanObjectStore` (deprecated, removed in CNPG 1.32.0). It must run in the operator's namespace (`database`), and its chart creates a self-signed cert-manager `Issuer` + client/server `Certificate`s for the operator<->plugin mTLS, so it depends on both `cloudnative-pg` and `cert-manager`. It injects a `plugin-barman-cloud` sidecar into every instance pod; that sidecar's resources come from the ObjectStore's `instanceSidecarConfiguration`, not the HelmRelease.
- **One shared `Cluster`** (`cloudnative-pg/cluster/cluster.yaml`, named `postgres17`): 3-node HA, backs up to Garage on the NAS via the plugin (`spec.plugins` -> ObjectStore `garage` in `cloudnative-pg/cluster/objectstore-garage.yaml`, which holds the bucket, bzip2 compression and the 14-day `retentionPolicy`; `@daily` + immediate `ScheduledBackup` with `method: plugin`). The ObjectStore uses `${ENDPOINT}`/`${BUCKET}` (and the `REGION` key) substituted from `cloudnative-pg-garage-secret` via the `cloudnative-pg-cluster` Kustomization's `postBuild.substituteFrom` -- never hardcode the endpoint/bucket in the manifest. `serverName` goes in the Cluster's plugin `parameters`, never in the ObjectStore (its CRD rejects it). Backup metrics are `barman_cloud_cloudnative_pg_io_*` (the `cnpg_collector_*backup*`/`first_recoverability_point` ones are the deprecated in-tree names), scraped by the Cluster's existing PodMonitor.
- **Per-app database**: each consuming app gets (a) an entry in the shared Cluster's `spec.managed.roles` (password via a `passwordSecret`, *not* auto-generated -- see below) and (b) its own `postgresql.cnpg.io/v1 Database` CR pointing at `postgres17`. Add both directly in `cloudnative-pg/cluster/` (e.g. `database-<app>.yaml`) rather than creating a whole new Cluster per app.
- **Database access (#2842)**: every per-app `Database` CR sets `spec.permissions` to `revoke` `connect` and `temporary` from `public` (PUBLIC has both by default) and `grant` `connect` to `cnpg_metrics_exporter` (the default monitoring query `pg_extensions` has `target_databases: ['*']`, so it connects to every database). The owner keeps CONNECT as owner. A new cross-database reader (like `grafana_stork` on `stork`) needs an explicit `connect` grant in that app's CR. `postgres` (maintenance) and `app` (bootstrap, no app data) stay open on purpose. `pg_hba` is not set in the Cluster spec (CNPG's defaults apply), so database ACLs are the only per-database gate. CNPG applies `permissions` on a spec change, not continuously, so a manual GRANT to PUBLIC stays until the next edit. Before removing a role named in a grant (say `grafana_stork`), remove its entry first: a grant to a missing role fails the CR's reconcile, and `cloudnative-pg-cluster`'s health check then holds the apps that depend on it. Rollback: removing `permissions` does not restore PUBLIC; set `type: grant` for `public` in both `connect` and `temporary`.
- **Why not CNPG's auto-generated app secret**: the Cluster lives in `database`, but consuming apps live in their own namespace (e.g. `default`), and Kubernetes secrets can't be referenced cross-namespace. So the role's password is *not* left to CNPG to generate -- it's sourced from one Doppler secret (e.g. `SURE` with a `postgres_password` key) via **two** ExternalSecrets: one in `database` (feeding `managed.roles[].passwordSecret`) and one in the app's own namespace (feeding the app's env). `DB_HOST`/`DB_PORT`/`POSTGRES_DB`/`POSTGRES_USER` aren't secret -- set them as plain values (`<cluster>-rw.database.svc.cluster.local`, role/db name) directly in the app's HelmRelease.
- **Valkey DB numbers** (shared instance, no auth): Sure uses 1; NetBox (`network/netbox`, chart `netbox-community/netbox-chart`, pocket-id OIDC, Postgres role `netbox`) uses 2 (tasks) and 3 (cache). Take the next free number for a new app.
- **Valkey** (`valkey/app/`): single unauthenticated instance, no persistence -- a pure cache/job-queue store (mirrors the existing `paperless-redis` pattern, swapped to the `valkey/valkey` image). Reachable cluster-wide at `valkey.database.svc.cluster.local:6379`; since there's no auth, no cross-namespace secret problem.
- **App storage that needs multi-pod access** (e.g. a web + worker controller pair both touching uploaded files): don't reach for a `ceph-block` PVC -- it's ReadWriteOnce and can't be mounted by both pods reliably. Point the app at its own Garage bucket instead (`GENERIC_S3_*`-style env vars, or equivalent): add it to `terraform/stacks/clusters/mini/garage.tf`, which writes a `<APP>_LOCAL_BUCKET` secret of the same shape as the CNPG one above (Sure is the example).

## Anti-Patterns (DO NOT USE)

1. **Centralized HelmRepository** - Each app should have its own OCIRepository
2. **SOPS for application secrets** - Use ExternalSecrets + Doppler instead
3. **postBuild substitution from SOPS** - Use ExternalSecrets or direct values
4. **Direct manifest references** - Use components for reusable patterns
5. **Shell scripts for automation** - Use Taskfiles instead
6. **Ingress resources** - Use Gateway API HTTPRoute
7. **Storing secrets in Git** - Even encrypted, prefer ExternalSecrets
8. **Mutable image tags** - Always pin to SHA256 digest
9. **Missing resource limits** - All containers must have memory limits
10. **Raw manifests over Helm charts** - Prefer Helm charts for easier Flux management (not a hard rule, but best practice)
11. **Velero for backups** - Use Volsync instead (Velero is legacy/deprecated)
12. **envoy-external for internal apps** - Prefer envoy-internal unless internet access is explicitly needed
13. **Wrong GitRepository name** - ALWAYS use `flux-system` in sourceRef, never `home-ops` or other names

## Working with External References

When implementing apps from external repos (kubesearch.dev, bjw-s-labs/home-ops, etc.):

1. **Extract** patterns (images, probes, volumes) exactly as-is
2. **Adapt** to Mini standards (nas.rtrox.io, Doppler secrets, envoy-internal, flux-system)
3. **Validate** with flate test before committing

See [full guide](docs/REFERENCE_IMPLEMENTATIONS.md) for detailed workflow and common mistakes.

## Backup and Disaster Recovery

### Volsync Strategy (PRIMARY MECHANISM)

- **Dual-backend**: B2 (daily) + Garage (hourly)
- **Cache storage**: openebs-hostpath (4Gi per app)
- **Source storage**: ceph-block with snapshots
- **Restoration**: Manual trigger via `spec.trigger.manual: restore-once` on the ReplicationDestination (`${APP}-dst`)
- **Status**: Active, preferred backup mechanism for all stateful workloads

### Doppler export

- Weekly CronJob (`security/doppler-export`, Sun 03:00 UTC) downloads every Doppler config (except `tf-at-home/export`, which is generated) with per-config read-only tokens (generated by `foundation` into `tf-at-home/export`, read through the `doppler-export` ClusterSecretStore, which only the `security` namespace may use; its own token comes from `task k8s-bootstrap:doppler-export-token`), age-encrypts each to post-quantum recipients only (`AGE_PQ_RECIPIENTS`, #2461) as `<project>__<config>.json.pq.age` (exports from before #2493 are classic `.json.age`, so keep the old identities). It writes the ciphertext and `manifest.txt` to `nas.rtrox.io:/mnt/rusty/backups/doppler/<date>/` and B2 (`doppler/<date>/` in `k8s-mini-rtrox-io-secrets-backup`, Object Lock compliance 90d), monitored by healthchecks.io. `task doppler:verify-export DIR=<copy> [ONLY=pq]` checks a copy against its manifest on the laptop, printing only file names and secret counts

### NetBox export

- **Nightly CronJob** (`network/netbox-export`, 09:30 UTC; #2573) writes two files, both age-encrypted to the same `AGE_PQ_RECIPIENTS` as the Doppler export: `netbox.dump.pq.age` (a `pg_dump -Fc` of the `netbox` database only, run with NetBox's own `netbox` role from Doppler `NETBOX`) and `netbox-inventory.json.pq.age` (the break-glass inventory: a JSON bundle of the core NetBox API listings, MACs included, read with the read-only token `NETBOX_EXPORT_TOKEN` in `k8s-at-home/min`; fails if a listing is paginated or its count is off), plus `manifest.txt` (sizes, sha256, object counts, no values). It copies them to `nas.rtrox.io:/mnt/rusty/backups/netbox/<date>/` and B2 (`netbox/<date>/` in `k8s-mini-rtrox-io-secrets-backup`, Object Lock compliance 90d, key `NETBOX_EXPORT_BACKBLAZE_BUCKET` from foundation, limited to that prefix, no delete), monitored by healthchecks.io (`netbox_export_ping_url` in `HEALTHCHECKS`, period 1 day, grace 1h). It sits on top of CNPG's whole-cluster Barman backups and the media PVC's Volsync. Restore: `ansible/netbox/README.md`, "Backup and restore"

### Proxmox host

- **VMs**: nightly vzdump to the NAS (`terraform/stacks/proxmox/backups.tf`, 21:00 Pacific), reported to the healthchecks.io check `pve-backup` by Proxmox's own webhooks (Ansible `proxmox` role, tag `notifications`)
- **The host's own configuration**: nightly systemd timer (`pve-host-backup`, 09:00 UTC; Ansible `proxmox` role, tag `host-backup`) uploads Proxmox's `config.db`, `/etc`, root's SSH keys and a disk and package listing to B2 (`pve-host/<date>/` in `k8s-mini-rtrox-io-secrets-backup`, Object Lock compliance 90d), age-encrypted to the shared `age` role's `age_recipients` (also used by `ztnet`; the netbox-export and doppler-export jobs keep their own copy of the list). Secrets in `ansible/prd`: `PVE_HOST_BACKUP_BACKBLAZE_BUCKET` (foundation, list and write under that prefix only), `PVE_HOST_BACKUP_PING_URL` (observability). Restore: [docs/proxmox/README.md](docs/proxmox/README.md#restoring-the-host)

### NetBox discovery

- **Nightly CronJob** (`network/netbox-discovery`, 10:30 UTC; #2573) runs `discovery.py` (stdlib Python on a pinned `python:*-alpine` image) against the apartment router's RouterOS REST API and drafts NetBox devices (role `discovered`) for unknown hosts (`DISCOVERY_SCOPE=drafts`: with the drafts-only `netbox-discovery-cluster` token it stamps last-seen on drafts only; promoted devices are `skip-promoted`, stamped only by laptop runs of `task netbox:discover`), with `NETBOX_DISCOVERY_TOKEN`, `ROUTEROS_NETBOX_RO` and `ROUTEROS_TLS_FINGERPRINT` from `k8s-at-home/min`, monitored by healthchecks.io (`netbox_discovery_ping_url` in `HEALTHCHECKS`, period 1 day, grace 2h). The script's one copy is `cluster-apps/mini/network/netbox-discovery/app/discovery.py` (Kustomize can't read files outside the app directory); `ansible/netbox/discovery.py` is a symlink to it. See [docs/NETBOX.md](docs/NETBOX.md#discovery-draft-devices)

### CloudNative-PG (PostgreSQL)

- **HA**: 3-node cluster with streaming replication
- **Backup**: WAL archiving + base backups to Garage via the Barman Cloud plugin (ObjectStore `garage`)
- **Retention**: 14 days (`retentionPolicy` on the ObjectStore, not the Cluster)
- **Compression**: bzip2 for data and WAL
- **Schedule**: Daily (@daily) + immediate on creation
- **Off-site copy**: nightly rclone copy (`database/cnpg-offsite`, 02:00 UTC) of the Garage bucket to B2 `k8s-mini-rtrox-io-cnpg-offsite` (Object Lock compliance 45d, no delete key), monitored by a healthchecks.io cron check. It copies and never deletes; the bucket's lifecycle rule hides each file 30 days after upload and deletes it 30 days later, so B2 keeps about a 30-day window

### Kopia off-site

- **Off-site copy**: nightly rclone `sync` (`terraform/kopia-offsite`, 11:00 UTC) of the Kopia repository's Garage bucket `kopia-v2` (raw objects, no repository password) to `v2/` in B2 `nas-rtrox-io-kopia-offsite`, monitored by a healthchecks.io cron check; its credentials are Doppler `KOPIA_OFFSITE` in `k8s-at-home/min-ci` (read via `doppler-ci`; the B2 key is foundation's). Sync, because Kopia maintenance deletes unused packs; no age-based rule (packs stay live for years). The job's B2 key has no `deleteFiles`, so deletions are hides, and the lifecycle rule deletes hidden or overwritten versions 30 days later. Source key is read-only. Guards: refuses an empty source or one under 50% of the copy, and `--max-delete` is ~10% of the copy. Stack: `terraform/stacks/truenas/kopia_offsite.tf`

### OpenTofu state history

- **State copy**: nightly rclone sync (`terraform/tofu-state-copy`, 04:00 UTC) of the Cloudflare R2 `tofu-state` bucket (encrypted state, read-only token) to the versioned B2 bucket `rtrox-tofu-state-history` (no delete key, so B2 keeps old versions; Object Lock compliance 90d), monitored by a healthchecks.io cron check

## Network Architecture

### Cilium CNI

- **IPAM**: Kubernetes mode (10.244.0.0/16)
- **Routing**: Native routing with auto-direct node routes
- **Load Balancer**: Maglev algorithm, DSR (Direct Server Return) mode
- **KubeProxy**: Replaced by eBPF
- **Features**: BBR bandwidth manager, IPv4 BigTCP, Gateway API support
- **Observability**: Hubble UI and relay enabled

### Load Balancer IP Allocation

- **Pool**: 172.19.32.0/24 (Cilium LBIPAM)
- **External Gateway**: 172.19.32.2 (Cloudflare Tunnel, internet-accessible)
- **Internal Gateway**: 172.19.32.1 (Local network, Tailscale-accessible)

### DNS

- **External-DNS**: Cloudflare provider
- **Sources**: Gateway HTTPRoute and CRD for the public instance (envoy-external routes only); Service, Gateway HTTPRoute and CRD for the internal one
- **Policy**: Sync (create/update/delete records)
- **Integration**: Automatic DNS via Gateway API annotations
- **Public vs internal zone**: both zones are named `rtrox.io`, so `--domain-filter` can't separate them. Private names live only in Knot; the public Cloudflare zone holds only public ones (the cleanup of #2531, merged after the DNS soak). The public instance (`external-dns`) takes HTTPRoutes on `envoy-external` only (`--gateway-name=envoy-external`, no `service` source) and DNSEndpoints labelled `dns.rtrox.io/zone!=internal`, so envoy-internal routes, `min-int` and the Services get no Cloudflare record. The internal instance (`external-dns-internal`, RFC2136 with TSIG key `external-dns` to Knot at 172.21.99.5, AXFR to list, policy `sync`, txt owner `mini`, prefix `k8s.`) runs `--label-filter=dns.rtrox.io/zone!=public` over every route, Service and DNSEndpoint: unlabelled envoy-external routes land in both zones, envoy-internal routes and Services only in Knot, and `public` ones (Bluesky's apex route, cloudflared's `min-ext` CNAME to the tunnel) only in Cloudflare. With `policy: sync`, labelling an existing public object `internal` deletes its Cloudflare record on the next loop. Knot can't hold a CNAME at the apex and Terraform owns the internal apex A, so any route at the apex `rtrox.io` must be labelled `public` (Bluesky is). The internal zone's `min-ext` is a separate A record (172.19.32.2, envoy-external) from the `external-dns-internal` app's DNSEndpoint, so internal clients skip the tunnel; `min-int` comes from the envoy-internal Service's hostname annotation, in Knot only. Terraform (`dns` stack) owns the hosts, apex and mail/verification names (host A records exist only in Knot; only `ztnet`, a public droplet, and the mail records are also in Cloudflare); external-dns owns only route hostnames, `min-int`/`min-ext` and its registry TXTs (`k8s.*`), so never give a Kubernetes object a name Terraform writes. Knot's ACL for the `external-dns` key allows update and transfer only from mini's node IPs (pod egress is SNATed by Cilium)
- **Completeness gate before Blocky forwards `rtrox.io`**: `task dns:check-internal-zone` (`SERVER=host:port` replaces the defaults; the script's `--server` repeats) lists the public Cloudflare zone with the read-only `CLOUDFLARE_DNS_TOKEN` from `tf-at-home/ci` and fails if Knot can't answer any name or type (skips: apex NS, `_acme-challenge*`, the public external-dns registry TXTs). Prints names and types only. By default checks ns1, ns2, ns3 and ns4 (all on :8053) and compares their serials with the primary's. Mini's knot-secondary (172.19.32.203) isn't checked by default, since its source ranges refuse the laptop. Rerun it before each forwarding change. Since the public cleanup (#2531) the public zone holds no private names, so the gate no longer covers them: a lost internal-only record (say `nas`) passes it. `task dns:check-internal-names` covers those, from NetBox (exact addresses, every default secondary).
- **Internal zone primary VM**: the internal `rtrox.io` zone's hidden Knot primary is `knot-primary` (172.21.99.5, Proxmox VM), configured by the Ansible `knot` role (`task ansible:knot-apply`; native CZ.NIC Knot 3.6 package, journal-backed zone, TSIG keys from `KNOT_TSIG`, ACLs in the role's `defaults/main.yaml`). See ansible/README.md.
- **Internal zone secondaries**: ns1, ns2, ns3 and ns4 run the same `knot` role in `secondary` mode (dns-a1, a Proxmox VM, was a fifth until retired 2026-12-17, #2847; CZ.NIC package for their Debian codename: bookworm on ns1/ns2, trixie on ns3/ns4) on **port 8053**, on the host's address and 127.0.0.1 (Blocky keeps :53; Blocky's `conditional.mapping` sends `rtrox.io` to 127.0.0.1:8053 via `blocky_conditional_mapping` in group_vars, with no fallback upstream: Knot is authoritative, so a missing name is NXDOMAIN, never a public lookup; each resolver has a second authoritative upstream at the same site, never across sites (ns1/ns2 and ns3/ns4: their own and each other's), queried in parallel, since Blocky takes the first answer that isn't a SERVFAIL, though a stale secondary can briefly answer NXDOMAIN for a new name (`KnotSecondarySerialLag` covers it); **CNAMEs in the internal zone must point inside `rtrox.io`**, because Blocky's conditional forward doesn't chase them (the protonmail DKIM CNAMEs are the accepted exception: only external receivers query them); the apartment's reverse zones `20-23.172.in-addr.arpa` (one per VLAN /16, `dns_apartment_reverse_zones`) are served by the primary and carried only by the apartment's secondaries (ns3, ns4, mini's; `knot_secondary_zones`), whose Blockys map them to the same upstreams as `rtrox.io`, never ns1/ns2; blackbox probes `21.172.in-addr.arpa` on each (`KnotSecondaryReverseSerialLag`); mini's CoreDNS (a Flux HelmRelease, `cluster-apps/mini/kube-system/coredns`, not Talos's) has an `rtrox.io` server block forwarding to 172.19.32.203 then ns3's and ns4's 172.21.99.3/.4:8053 (since #2848), `policy sequential`, no public fallback). They transfer from 172.21.99.5:53 with the `transfer` key (`KNOT_TRANSFER_TSIG`), accept NOTIFY only from the primary signed with it, keep the zone in a small journal and write no zone file. In mini, `cluster-apps/mini/network/knot-secondary` (one replica, emptyDir, config an ExternalSecret from `KNOT_TRANSFER_TSIG` in doppler-ci, port 5353 in the pod) is the fifth, reachable at LoadBalancer 172.19.32.203:53 and its ClusterIP. The primary NOTIFYs all five (`knot_notify_remotes`, from the inventory). Blackbox probes each secondary's SOA and the `KnotSecondarySerialLag` warning fires when one trails the primary's serial for 30m. **Client names**: the apartment's resolvers (ns3, ns4: `blocky_upstream` in the group_vars, `127.0.0.1:8053`) point Blocky's `clientLookup` at those reverse zones, so the query log and the Loki DNS dashboard show `name (IP)` (a bare IP where no PTR exists yet); ns1/ns2 keep the house router, which has no reverse zones.
- **Kea DHCP (ns3/ns4)**: the Ansible `kea` role runs Kea 3.0 (native ISC package, pinned) as an HA hot-standby pair (ns3 primary, ns4 standby; peers on their own addresses, basic auth `KEA_HA_PASSWORD` from the `dns` stack) with DDNS into Knot (`KEA_DDNS_TSIG`, names `<label>.<vlan>.apt.rtrox.io`: every VLAN keeps the client's first label via the ddns-tuning hook, `dhcp-<address>` when it sends none, and generic labels (`kea_ddns_generic_names`: `iphone`, `android-<hex>`, ...) get the address's last two octets appended, e.g. `iphone-250-14`; the PTRs are how Blocky names clients, since its client lookup asks the apartment's Knot secondaries). HA is single-threaded on purpose: 3.0's dedicated HA listener doesn't check basic auth; an nftables table `inet kea` limits the HTTP control socket (tcp/8000) to the partner and loopback. Kea has its own `serial: 1` play, kept LAST in site.yaml (a failure under `serial` skips every later play), `order: reverse_sorted`, and the primary refuses to restart before a standby that is in the run is verified and checks Kea after each host's restart. **Named reservations** (off with `kea_reservations_from_netbox`): fixed devices (the Sonos, printers, cameras) get a NetBox reservation in a subnet whose NetBox prefix has `kea_reservations` set (the iot device-class subnets, outside the pool), and Kea publishes the NetBox name's first label (`hostname` on the reservation, class `named-reservation` so the ddns-tuning expression returns '' and keeps it), not the client's. The flag is the single declaration: the Kea guard and Knot's `kea-ddns-reverse` /24s read it from NetBox (#2920 C3), `inventory/check.py` and the `dns` stack's static PTRs from the frozen `sites.yaml` (until C5 and C4); a subnet with a reservation sends DDNS itself. Reservations never go to core hosts: the role's guard covers ansible-managed hosts of any NetBox status, the NAS, every Proxmox guest, whole infra subnets (NetBox prefixes by `subnet_name`), LoadBalancer pools (role `loadbalancer` and their `moves_to`), routers (`dhcp_router`) and served DNS servers (`dhcp_dns_servers`). The role reads the subnets, pools and DHCP settings through the `netbox_ipam` lookup (`site_vlans`, `sites`; offline from the IPAM snapshot), never `sites.yaml`; `kea_guard_expected` fails the play if a site, a guarded subnet of a site, a pool or its `moves_to` disappears, and a pool check (`tasks/pools.yaml`) fails it if a served pool touches a /24 holding a core or inventory address (`check.py`'s rule on Kea's real input). **Per VLAN**: it serves only the VLANs in `kea_serve_vlans` (`inventory/group_vars/dns_apartment_pis.yaml`; guest since 2026-12-14, iot since 2026-12-15 and management, #2670), each through the router's DHCP relay with the router's own server disabled but kept as the fallback. Reservations from NetBox (`dhcp-reservation` tag, view-only `NETBOX_KEA_TOKEN`) are on (`kea_reservations_from_netbox`); the play fails before writing if NetBox is unreachable or a core static host is tagged. **Reservation sync** (#2886): each subnet's `reservations` is an include file (`<?include "/etc/kea/reservations/<vlan>.json"?>`); `kea-reservation-sync.service` on each Pi (its own view-only token `NETBOX_KEA_SYNC_TOKEN`) imports the role's own `filter_plugins/kea.py` and re-runs the apply's checks (the host-level guard live from NetBox inside `kea_netbox_reservations`; the address-level guard from the last apply's `inputs.json`, refusing to run if that is empty), `kea-dhcp4 -t`s the result and, only if a reservation differs from Kea's `config-get`, swaps the files and runs `systemctl restart isc-kea-dhcp4-server` (not `config-reload`, which reloads hooks with no rollback), only while both HA peers are `hot-standby` and in touch (primary 20 s later); if Kea doesn't come back it restores the old files and restarts again, and it never restarts twice for the same content (not after a restart that left drift, and not after one Kea didn't come back from, until NetBox changes or a Kea apply). Bytes-only differences are written without a restart; any failure keeps the last good files. Triggered by NetBox's signed webhook (listener `kea-sync-webhook` on :8091, threaded with a cap and a per-connection deadline, mini's nodes only in `inet kea`; it only touches a trigger file), a 10 s debounce, and an hourly drift timer; failed runs retry every 5 min, three times. A Kea apply stops the sync's timer and path on both Pis first and starts them again after installing (a failed apply leaves them stopped until the next one; `KeaReservationSyncMissing` fires). Metrics `kea_reservation_sync_*`, warnings `KeaReservationSync{Failing,Missing,RestartFailed,DriftStuck}`. A new reservation needs no apply. Apply ns4, then ns3. See ansible/README.md, "Kea DHCP"
- **Cold start**: [docs/INTERNAL_DNS.md](docs/INTERNAL_DNS.md) has the power-up order after a full power loss, and the `git grep` that finds every hard-coded copy of the DNS addresses (for the phase 8 move).

### Certificates

- **Issuer**: Let's Encrypt (cert-manager)
- **Storage**: Kubernetes Secret resources
- **Automation**: cert-manager + external-dns
- **TLS**: Gateway API tls.certificateRefs

## Monitoring and Alerting

### Prometheus Stack

- **Retention**: 14 days local, long-term via Thanos (compactor in `cluster-apps/base/thanos`): raw 90 days, 5m downsampled 1 year, 1h 5 years (downsampling on since 2026-12-02); about 0.57 GB/day raw in Garage
- **Storage**: 55Gi ceph-block
- **Scrape interval**: 1m
- **Thanos**: S3 backend (Garage on the NAS) with compression
- **Resources**: 100m CPU request, 2000M memory limit

### Components

- **Alertmanager**: 1Gi storage, 5m resolve timeout
- **Grafana**: Separate deployment
- **Loki**: Log aggregation
- **Alloy**: Log collection
- **Exporters**: blackbox, node, kube-state-metrics, graphite (the awair exporter is disabled until about May 2027)

### Alerts

- **Flux errors**: Automatic notifications to Alertmanager
- **PrometheusRule**: Custom rules for Volsync, CNPG, Flux
- **NAS disks and pools**: the `nas-exporters` app on the main NAS (`terraform/stacks/truenas/nas_exporters.tf`: smartctl_exporter plus node-exporter, no cron job: pool state is live from ZFS kstats, percent full an estimate from dataset space that leaves out snapshots) is scraped through `metrics.nas.rtrox.io` (ScrapeConfigs `nas-smartctl`, `nas-node`); the `nas-disks` PrometheusRule alerts on failing S.M.A.R.T., failed self-tests, a pool not online or missing (critical) and on sectors, temperature, pool capacity and a down exporter (warning)
- **Proxmox host**: Debian's node-exporter plus the `pve-host-metrics` script (Ansible `proxmox` role, tag `metrics`; LVM thin pool and NVMe health every 5 minutes), reachable only from mini's nodes (the unit's own IP filter), scraped as ScrapeConfig `pve-node`; the `pve-host` PrometheusRule is critical for a failing drive and for the VM storage or root disk over 90%, warning for the rest (80%, memory, wear, temperature, stale or missing metrics)
- **Dead-man's switch**: the always-firing `Watchdog` alert routes to healthchecks.io about once a minute (`healthchecks-watchdog` receiver, URL from the `alertmanager-healthchecks` ExternalSecret, Doppler `HEALTHCHECKS` / `watchdog_ping_url`). The check (5m period, 10m grace) alerts if pings stop. Managed by the `observability` stack (phase 7), which writes `HEALTHCHECKS`
- **Routing**: every alert except Watchdog and InfoInhibitor goes to Discord (`ALERTMANAGER_DISCORD` webhook). Pushover (the phone) gets only `severity=critical` alerts plus `KubePodCrashLooping` and `LastFailedArchiveTime`, firing at priority 0 and resolved at -1 (silent). Nothing uses priority 1 or 2: the owner doesn't want to be woken, and those bypass Quiet Hours. Watchdog goes only to healthchecks.io. Keep critical for things that need action

## Testing and Validation

### Tool Requirements

All validation tasks require tools managed via [mise](https://mise.jdx.dev/). Ensure tools are installed:

```bash
mise install
```

**Note**: Tasks use `mise exec` to run tools, so mise doesn't need to be activated in your shell.

### Pre-commit Hooks

- Trailing whitespace removal
- End-of-file fixing
- YAML linting (.github/lint/.yamllint.yaml)
- SOPS secret prevention

### GitHub Actions CI

1. **Pre-commit checks**: Run hooks on changed files
2. **YAML lint**: Validate all YAML syntax
3. **Renovate validation**: Check Renovate config
4. **Flate test**: Dry-run all Kustomizations and HelmReleases
5. **Flate diff**: Generate PR diffs for review

**Merge gate**: the "Protect main" ruleset requires a pull request, signed
commits, and two status checks from GitHub Actions:
`flate-mini / Flate successful` and `simple-checks / Lint successful`. Both are
aggregate jobs that always report (they pass when their parts are skipped), so
they cannot hang a PR. Branches need not be up to date with main. The ruleset
has no bypass actors, so a red check blocks everyone: fix it or re-run it. When
renaming or splitting those aggregate jobs, update the ruleset in the same
change or every merge will block on a check name that no longer exists.

**flate is pinned to 0.8.0** (since 2026-11-30): 0.8.1's and 0.8.2's
changed-only diff fails on both sides for any kube-prometheus-stack values
change (`HelmRelease rook-ceph/rook-ceph not found`; upstream flate#1736's fix
in 0.8.2 doesn't cover it, tested 2026-12-02, #2407), which
blocks `Flate successful`. The pin is the `version:` input on the flate action
in `.github/workflows/flate-mini.yaml` (a SHA-pinned action otherwise installs
the flate matching its tag) plus `.mise.toml`, and
`.github/renovate/allowedVersions.json5` skips 0.8.1 and 0.8.2 (flate is never
automerged). When reviewing a Renovate
bump to a newer flate: it only touches `.mise.toml`, so also bump the workflow's
`version:` input, check `flate diff` passes on a kube-prometheus-stack values
change, and drop the Renovate rule.

### Local Validation

**Quick validation** (recommended for iterative development):

```bash
export CLUSTER_NAME=mini
task flux:test-quick
```

- Validates the Flux Kustomizations (structure, kustomize builds, substitutions)
- Does NOT render Helm charts (avoids registry rate limits)
- Fast: ~7 seconds
- Use this after making changes to verify correctness

**Full validation** (comprehensive, may hit rate limits):

```bash
export CLUSTER_NAME=mini
task flux:test
```

- Validates structure AND renders every HelmRelease's chart (what CI runs)
- May fail with `403: denied` if GHCR rate limits are hit
- Slower: ~15 seconds
- Expect exactly 2 `ConflictingProducers` warnings for the Gateway API
  `safe-upgrades` policy: a known false positive (the Envoy Gateway chart
  skips that object via Helm `lookup` when the cluster already has it, which
  flate cannot evaluate offline). Any other warning is worth a look.
- To avoid rate limits, authenticate with GHCR:

  ```bash
  # Create GitHub PAT with read:packages scope
  echo "YOUR_TOKEN" | docker login ghcr.io -u YOUR_GITHUB_USERNAME --password-stdin
  ```

**Other validation tasks**:

```bash
# List all Flux resources
task flux:list CLUSTER_NAME=mini

# Build specific resources
task flux:build CLUSTER_NAME=mini RESOURCE_TYPE=hr RESOURCE_NAME=tuppr

# Compare rendered output against main (needs a local `main`; no worktree)
task flux:diff CLUSTER_NAME=mini

# Test Talos configuration
task talos:generate-clusterconfig CLUSTER_NAME=mini
```

### Recommended Workflow After Making Changes

1. **Make changes** to Flux resources
2. **Quick validate**: `task flux:test-quick CLUSTER_NAME=mini`
3. **Review diff**: `task flux:diff CLUSTER_NAME=mini` (if comparing to main)
4. **Commit** if validation passes
5. **CI will run** full validation with authenticated GHCR access


## Troubleshooting

See [Troubleshooting Guide](docs/TROUBLESHOOTING.md) for detailed debugging procedures.

**Home-ops specific:**
- **Doppler**: Verify token with `kubectl get secret doppler-token -n external-secrets`
- **Volsync**: Check replication status with `kubectl get replicationsource -A`
- **Ceph**: Health check via `kubectl -n rook-ceph exec -it deploy/rook-ceph-tools -- ceph status`

## Bootstrap & Recovery

See [Bootstrap Guide](docs/BOOTSTRAP.md) for detailed procedures.

**Quick bootstrap:**
```bash
task talos:generate-clusterconfig
task talos:apply-clusterconfig
task k8s-bootstrap:talos-cluster
task k8s-bootstrap:apps
```
## Common Operations

### Adding a New Application (Mini Pattern)

#### First: Determine the Namespace

Before adding an application, decide which Kubernetes namespace it belongs in:

- **Use existing namespace** if the app fits the category (e.g., `observability`, `network`, `database`)
- **Create new namespace** only if:
  - The app represents a new functional category
  - The app requires different security/privilege levels
  - The app is logically isolated from existing namespaces

#### To add an app to an EXISTING namespace

1. Navigate to: `cluster-apps/mini/[namespace]/`
2. Create app directory: `cluster-apps/mini/[namespace]/[app-name]/`
3. Create `app/` subdirectory
4. Add `helmrelease.yaml` with chartRef to OCIRepository
5. Add `ocirepository.yaml` for chart source
6. Add `externalsecret.yaml` if secrets needed
7. Add `app/kustomization.yaml` listing resources
8. Add `ks.yaml` Flux Kustomization with dependencies
9. Add `./[app-name]/ks.yaml` to namespace `kustomization.yaml` resources list
10. Commit and push - Flux will reconcile

#### To create a NEW namespace directory

1. Create directory: `cluster-apps/mini/[namespace-name]/`
2. Create `kustomization.yaml` with:
   - `namespace: [namespace-name]`
   - `components:` - Use `../../components/namespace` (standard) or `../../components/privileged-namespace` (if elevated permissions needed)
   - `resources: []` - Will list app ks.yaml files
3. Follow steps above to add first app
4. Commit and push - Flux will auto-discover the new namespace

### Porting Archived Bitty Config to Mini

Bitty was decommissioned, so there's no live cluster to migrate from. To reuse something from `.archive/bitty/cluster-apps/`, which is on the old pattern:

1. Review the archived app configuration
2. Convert Ingress to HTTPRoute
3. Convert HelmRepository ref to OCIRepository
4. Move SOPS secrets to Doppler + ExternalSecret
5. Remove postBuild substitution from SOPS
6. Add components for namespace/volsync if needed
7. Update versions, since Renovate doesn't track `.archive/`
8. Deploy to Mini
9. Test thoroughly

### Updating Application

1. Update image tag (with SHA256) in helmrelease.yaml
2. Commit and push
3. Flux reconciles automatically
4. Monitor: `flux get helmrelease <name> -n <namespace> --watch`

### Rotating Secrets

1. Update value in Doppler
2. ExternalSecrets syncs automatically (refresh interval)
3. Reloader restarts pods if annotation present
4. Manual: `kubectl rollout restart deployment <name> -n <namespace>`

## Naming Conventions

- **Applications**: kebab-case (paperless-ngx, kube-prometheus-stack)
- **Namespaces**: lowercase, hyphenated when needed (default, observability, system, rook-ceph)
- **Variables**: SCREAMING_SNAKE_CASE (APP, VOLSYNC_CAPACITY)
- **Labels**: Kubernetes standard (app.kubernetes.io/name)
- **Files**: lowercase with extension (helmrelease.yaml, ks.yaml)
- **Flux Kustomization**: `ks.yaml`
- **Kustomize Kustomization**: `kustomization.yaml`

## Security Considerations

- **Non-root containers**: Default security context for all apps
- **Read-only filesystems**: Where possible
- **Pod Security Standards**: privileged-namespace component for exceptions
- **Network policies**: Handled by Cilium (default deny not currently implemented)
- **Secret encryption**: SOPS with age keys
- **Image verification**: SHA256 pinning required
- **Resource limits**: All containers must have memory limits
- **RBAC**: Minimal permissions via HelmRelease serviceAccount

## Development Tools

All development tools are managed via [.mise.toml](.mise.toml). Run `mise install` to set up the environment.

**Critical requirement:** All application containers must define memory limits.
