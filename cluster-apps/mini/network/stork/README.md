# Stork

ISC Stork server 2.6.1, the UI and monitoring for the Kea DHCP pair on ns3 and
ns4 (#2556 section E), at <https://stork.rtrox.io> (envoy-internal, internal
zone only).

- **Image:** `ghcr.io/rtrox/home-ops/stork-server`, built by
  `.github/workflows/stork-image.yaml` from `images/stork-server/Dockerfile`
  (ISC's signed `isc-stork-server` deb; ISC publishes no server image). The
  HelmRelease pins it by digest. **The digest in `app/helmrelease.yaml` is a
  placeholder (all zeros) until the image's first build**: set it from that
  run's summary before this app merges.
- **State:** all in Postgres, `database/postgres17`, role and database `stork`
  (`database/cloudnative-pg/cluster/database-stork.yaml`), including Stork's
  own CA, server key and certificate and server token. No PVC, no Volsync: the
  CNPG backups cover it. Losing the database means re-registering every agent.
- **The database holds Kea's secrets:** Stork stores each Kea daemon's full
  configuration, including the HA basic-auth password (`KEA_HA_PASSWORD`) and
  the `kea-ddns` TSIG secret. So the `stork` database, and its backups (CNPG's
  Barman backups to Garage, then the off-site copy to B2), carry those
  secrets. `HideSensitiveData` only masks them in Stork's API output, not in
  the database. Rotating either secret leaves the old value in the backups
  until they expire.
- **Schema:** the `db-up` init container runs `stork-tool db-up` before each
  start; the server would migrate at start anyway. Migrations only go forward,
  so a Stork upgrade is undone only by a restore (Renovate never automerges
  Stork).
- **Secrets:** Doppler `STORK` (`k8s-at-home/min`, by hand, below):
  `postgres_password`, `admin_password`. OIDC client: `STORK_POCKETID_CLIENT`
  (`k8s-at-home/min-ci`), written by the `clusters/mini-services` stack from
  `infra.yaml`.

## Before the first deploy: Doppler `STORK`

**Merge precondition:** `STORK` must exist in `k8s-at-home/min`, with both
`postgres_password` and `admin_password`, before this app merges. The
`stork-postgres-role` ExternalSecret is part of `cloudnative-pg-cluster`
(`wait: true`): without the key that Kustomization goes Ready=False and stalls
everything that depends on it (netbox, sure, n8n) until the key exists, when it
heals by itself.

The owner creates it once. Values travel only through pipes, nothing is
printed and nothing lands on a command line:

```sh
{ openssl rand -hex 32; openssl rand -hex 24; } | jq -Rnc '[inputs] | {postgres_password: .[0], admin_password: .[1]}' | doppler secrets set STORK --project k8s-at-home --config min > /dev/null
```

Then `task doppler:notes` pushes its note (`.taskfiles/doppler/notes.yaml`).

## DHCP leases dashboard (Grafana)

Grafana's "DHCP leases (Kea)" dashboard
(`observability/grafana/app/dashboard/dhcp-leases.json`) lists the current
leases: address, subnet, the name the client requested, the name Kea gave it,
a conflict flag (several leases computed the same name, so one holds it in DNS
under `check-with-dhcid`), expiry and the Stork machine(s) holding it.

- **Leases** come from this database through a read-only role,
  `grafana_stork` (`database/cloudnative-pg/cluster`, password from Doppler
  `GRAFANA_STORK`). The `grant-grafana` init container in this app's
  HelmRelease (it runs as the `stork` role, which owns the tables) revokes
  everything and grants SELECT on only the columns the query reads, at every
  start. Not `pg_read_all_data`: the database holds Kea's secrets. A Stork
  upgrade that renames one of those columns fails the init container: update
  the grants and the dashboard's SQL together.
- **Requested name** is not in the lease. The Kea role logs it with the
  `kea-dhcp4.ddns` logger at debug (`kea_log_client_names`), Alloy ships the
  journal to Loki, and the dashboard joins the two by MAC. It only covers
  clients whose packets were logged after the logging went on (7 days back).
  HA keeps both daemons' leases, so every lease shows both machines.
- **Fingerprint columns** (vendor class, option 60; parameter request list,
  option 55, in hex) come from Kea's forensic-log hook (`libdhcp_legal_log.so`,
  syslog mode, `kea_log_client_fingerprint`), which writes one single-line
  journal entry per acknowledged DHCPREQUEST (a new lease or a renewal; about
  100 bytes, so roughly two a day per client and nothing on the SD card)
  tagged `KEAFP`, shipped by Alloy like the rest of the journal. Nothing is
  stored in any table. A client that sent different values over 7 days shows
  one row per combination. The lines hold each client's MAC and fingerprint:
  keep the dashboard private.
- **VLAN names:** the VLAN column is `subnet-name` from the Kea subnet's
  `user-context` (the `sites.yaml` VLAN name, set by the kea role, the key Stork
  shows as the subnet name), read from `local_subnet` (granted by
  `grant-grafana`); until Kea is re-applied it falls back to the prefix.
- **Keep the dashboard private** (no public dashboard link): it shows MACs. If
  the Stork data source fails right after the first deploy, restart Grafana
  once (Reloader doesn't reload on a Secret's creation).
- **Owner steps, before merging:** create Doppler `GRAFANA_STORK` in
  `k8s-at-home/min`; without it the `grafana-stork-postgres-role`
  ExternalSecret is part of `cloudnative-pg-cluster` (`wait: true`) and that
  Kustomization stalls, as for `STORK`:

  ```sh
  openssl rand -hex 32 | jq -Rnc '{postgres_password: .}' | doppler secrets set GRAFANA_STORK --project k8s-at-home --config min > /dev/null
  ```

  Then `task doppler:notes` pushes its note. After merge, apply the `kea` role
  to ns4 then ns3 (`task ansible:apply`, one host at a time) to turn the
  logging on.

## Logging in

- **SSO (normal):** "Pocket ID" on the login page. Only the pocket-id group
  `admins` may sign in (`STORK_OIDC_GROUP_ALLOW`), and it maps to Stork's
  `super-admin` group (`STORK_OIDC_MAP_GROUPS`, `STORK_OIDC_GROUP_SUPER_ADMIN`).
  Stork re-applies the mapping at each login, so removing someone from
  `admins` locks them out at their next login (their current session lasts
  until it expires or is deleted in Users).
- **Break-glass:** the local user `admin` (the internal, not the
  OIDC, method on the login page) with Doppler `STORK.admin_password`. The `set-admin` init container writes
  that password, and clears Stork's must-change-password flag, at every pod
  start, so to rotate it change the Doppler value and restart the pod (the
  Reloader annotation does it when the Secret changes). A password changed in
  the UI lasts only until the next restart. Don't delete or rename `admin`:
  the init container fails without it, and the pod won't start. Read the value from Doppler's
  dashboard; never print it in a shell.

## Agents (ns3, ns4)

The `isc-stork-agent` on each Kea host (an Ansible role, a separate task)
registers with the **agent-token** flow: no shared registration secret.

- `STORK_AGENT_SERVER_URL=https://stork.rtrox.io` (registration only goes
  agent to server, over the HTTPRoute).
- `STORK_AGENT_HOST` = the host's own static address (from the inventory),
  `STORK_AGENT_PORT=8080`. After registration the server connects to the agent
  there over gRPC with mutual TLS (certificates from Stork's CA, issued at
  registration).
- **Firewall on each host:** allow 8080/tcp (Stork's gRPC) and 9547/tcp (the
  agent's Kea Prometheus exporter, if Prometheus scrapes it) from mini's
  nodes 172.21.31.1, .2 and .3. The server's traffic leaves the pod SNATed to
  the node's address, so pod CIDRs don't need to be allowed.

### Approving an agent

1. Start the agent. Its log ends with `registration completed successfully`;
   its token is in its log and `/var/lib/stork-agent/tokens/agent-token.txt`.
2. In Stork: Services > Machines > **Unauthorized**. Check that the agent token
   shown matches the host's, then Action > **Authorize**.
3. Repeat for the other host.
4. Once both are authorized: Configuration > Settings > Security, uncheck
   **Enable machine registration**. Restarts with the same agent token still
   work; a new token (a rebuilt host) needs it checked again for that moment.

## Metrics and alerts

`STORK_SERVER_ENABLE_METRICS=true`: `/metrics` (no auth) is scraped through the
Service by the chart's ServiceMonitor. The HTTPRoute answers 404 for any path
starting with `/metrics` (an Envoy Gateway `HTTPRouteFilter` direct response),
since Stork matches that prefix as a plain string. That 404 is best-effort
hygiene, not a security boundary: Envoy may not decode a percent-encoded path
(`/%6Detrics`) that Stork does decode and serve. The route is internal only,
and the metrics are counts any pod in the cluster can scrape anyway.

Alerts (warning, Discord only): `StorkMachineUnreachable` fires when
`storkserver_auth_unreachable_machine_total` stays above 0 for 15 minutes;
`StorkServerDown` fires when the server's scrape target is down or missing for
10 minutes (the first alert is silent then).

## Upgrading

Bump `ARG STORK_VERSION` in `images/stork-server/Dockerfile` (Renovate opens
it; never automerged), merge, and take the new digest from the image
workflow's summary into `app/helmrelease.yaml`. Read ISC's release notes first:
the new server migrates the database at start. Re-check the `set-admin` init
container's table and column names against the new release's migrations
(`backend/server/database/migrations`).
