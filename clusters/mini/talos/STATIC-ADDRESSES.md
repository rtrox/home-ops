# Static addresses for mini's nodes (#2556)

Mini's three nodes took their addresses from the router's DHCP static leases.
Core hosts must not depend on DHCP, so they moved to static addresses that pin
what DHCP gave them: the same address, prefix, gateway and metric. Steps 1 to 2
(#2591) did that in the legacy `machine.network.interfaces` form; step 3
(#2593) moves the same result to the Talos 1.14 network documents.

**Steps 2 and 3 each flap eth2 once on the node being changed.**

- **Why (step 2):** Talos gives an address spec from DHCP priority 1024 and a
  legacy static `addresses:` entry priority 0 (`address_spec.go`). The ID is
  the same but the priority differs, so Talos deletes 172.21.31.N/16 and adds
  it again.
- **Why (step 3):** the priority stays 0, but the address spec's ID changes
  from `eth2/172.21.31.N/16` to `lan0/172.21.31.N/16`. A LinkConfig's
  addresses keep the document's name (the alias) in the spec ID
  (`controllers/network/address_config.go`, `processMachineConfig`; `AddressID`
  in `address_merge.go` doesn't resolve aliases), although applying the
  address does resolve the alias to the link (`address_spec.go`). So the
  old spec is torn down, which deletes the address from the kernel, and the
  new one adds it back (`address_spec.go`, `syncAddress`).
- **What the kernel does:** this is eth2's only IPv4 address, so removing it
  flushes every IPv4 route on eth2. That includes the default route and
  Cilium's direct node routes (`autoDirectNodeRoutes`: each peer's
  10.244.x.0/24 via that peer's address).
- **What comes back by itself:** Talos restores its own routes.
- **What may not:** Cilium has to re-add its node routes, and it may not do so
  promptly. Until it does, pod-to-pod traffic between this node and the others
  is cut, while Ready, etcd, Ceph and the Talos routes all look fine.
- **LoadBalancer traffic is hit too:**
  - LoadBalancer IPs aren't announced per node, and the Services use
    `externalTrafficPolicy: Cluster`.
  - So while this node's pod routes are missing, LB flows the router sends to
    this node are dropped unless the backend runs on this node.
  - Affected: envoy-internal (172.19.32.1), envoy-external (.2), dns-a2's
    Blocky (172.19.32.53, apartment DNS; clients fall back to dns-a1) and
    knot-secondary (.203).
  - Cordoning doesn't help. It doesn't steer LB flows, and it doesn't evict
    running pods such as cloudflared.
- **Why we accept it:** step 2 couldn't keep the priority (only the
  new-style documents have `routePriority`), and step 3 can't keep the ID
  without naming the link `eth2` in the LinkConfig, which gives up the
  bus-path pinning (see `control-plane/08-network.yaml`). So the procedure
  below keeps the outage short: it polls Cilium's routes right after the
  apply, and restarts the node's Cilium agent at about 60s if they aren't
  back.
- **After step 3:** route changes (gateway, metric, new routes) never touch the
  address, so they don't flap Cilium's routes (a metric change changes the
  default route's ID, so that one route is deleted and re-added: a short gap
  in the default route only). Changing the address itself, its
  `routePriority` or the alias name still does: treat those like step 3.
- **Prefer a quiet hour.**

| Node   | Port                   | Address        | Default route                 | MTU                   |
| ------ | ---------------------- | -------------- | ----------------------------- | --------------------- |
| node01 | eth2, PCI 0000:05:00.0 | 172.21.31.1/16 | via 172.21.254.1, metric 1024 | 1500 (driver default) |
| node02 | eth2, PCI 0000:05:00.0 | 172.21.31.2/16 | via 172.21.254.1, metric 1024 | 1500 (driver default) |
| node03 | eth2, PCI 0000:05:00.0 | 172.21.31.3/16 | via 172.21.254.1, metric 1024 | 1500 (driver default) |

DHCP supplies nothing else today:

- The hostname is pinned by `all/01-hostname.yaml.tpl`.
- The resolvers come from `control-plane/03-dns.yaml`.
- NTP is Talos's default (time.cloudflare.com).
- IPv6 addresses come from router advertisements, not DHCP, and none of these
  steps touch them.

## Steps

There are four steps, each its own PR. Each step is merged and applied on
every node it touches before the next one is reviewed. Steps 1 to 2 are done
(Dec 2026) and are kept here as history: they edited
`control-plane/08-interfaces.yaml`, which step 3 replaced with
`control-plane/08-network.yaml`.

- Step 1.5's branch is based on step 1's, and step 2's has step 1.5 merged in.
- Once a step lands, merge main into the next branch. Always merge, never
  rebase, since force-pushes are denied.

1. **Narrow the selector** (`control-plane/08-interfaces.yaml`, all nodes):
   - Change `busPath: "0*"` to `busPath: "0000:05:00.0"`, with DHCP still on.
   - The old selector matched all four NICs. The new one matches only eth2:
     the X710's first SFP+ port, at the same bus path on all three nodes.
   - This does **not** stop DHCP on the unplugged eth0, eth1 and eth3. Without
     new-style network documents, Talos runs its default-layer DHCP on every
     physical link the config doesn't cover. Their dhcp4 operators move from
     the `configuration` layer to `default`; `dhcp4/eth2` stays at
     `configuration`.
   - Why busPath: MACs never go in this repo, and `driver: i40e` would match
     both X710 ports.
   - Residual risk: if the card moves to another PCI slot, the selector
     matches nothing.
     - Talos skips the entry with a warning, and default DHCP runs on every
       link, so the node still comes up, on DHCP.
     - That DHCP sends a MAC-based client-id, so it may get a different
       address.
     - The fix is on the console. Under secureboot/UKI the kernel cmdline
       can't be edited, so use the Talos dashboard's network config screen,
       which writes the platform network config to META.
2. **Ignore the spare ports** (step 1.5, `08-interfaces.yaml`, all nodes):
   - Add `ignore: true` entries for eth0 (`0000:03:00.0`), eth1
     (`0000:04:00.0`) and eth3 (`0000:05:00.1`).
   - For an ignored link, Talos creates no link spec, address, route or DHCP
     operator. Without this, a spare port cabled later would take a lease and
     a second default route at metric 1024.
   - Talos leaves an ignored link's admin state alone: removing its link spec
     doesn't bring a physical link down. The ports stay admin-up until the next
     boot, and after a boot nothing brings them up.
   - Cilium's `devices: eth+` selects by name (today it lists all four ports
     on every node). `ignore` doesn't rename or remove a link.
   - This is a separate step because it changes all three nodes. That way the
     static patches' dry run shows only the target node.
3. **Static address** (step 2, `node/<host>/NN-static-address.yaml`, one node
   at a time):
   - Each patch has the same selector, `dhcp: false`, the address, and the
     default route with an explicit metric.
   - It merges into 08's eth2 entry because the selectors match. Each node
     renders four entries: the static one for eth2 and three `ignore`s.
   - Keep 08 and the three patches in step: a different selector would add a
     second entry for the same port.
4. **Network documents** (step 3, #2593, `control-plane/08-network.yaml` and
   the three `node/<host>/NN-static-address.yaml`, one node at a time):
   - 08 holds a `LinkAliasConfig` named `lan0` (CEL selector
     `link.bus_path == "0000:05:00.0"`, the same port as the old
     deviceSelector) and the shared `LinkConfig` `lan0`: up, default route via
     172.21.254.1 at metric 1024.
   - Each node patch is a `LinkConfig` `lan0` with only the node's address;
     topf merges it into 08's document by kind and name. Keep the name in step.
   - No `DHCPv4Config`/`DHCPv6Config`. Any LinkConfig turns off Talos's
     default-layer DHCP and its default link-up for links the config doesn't
     name, so the spare ports stay unconfigured without `ignore` entries
     (`RunDefaultDHCPOperators`, `pkg/machinery/config/container/container.go`).
   - The default route's spec is identical to step 2's (same ID
     `inet4/172.21.254.1//1024`, metric, table, protocol). The address keeps
     priority 0, but its ID changes to `lan0/...`, so step 3 flaps once (top
     of this file).
   - New residual risk: if the card moves slots, the alias matches nothing and
     no default DHCP runs, so the node has no IPv4 network until fixed from the
     console (the dashboard's network config screen, as in step 1).

## Before you start

- Render and validate: `task talos:validate-clusterconfig CLUSTER_NAME=mini`.
- Use the full node name in `NODE=`, e.g. `NODE=node03.mini.rtrox.io`.
  - `apply-node` runs `talosctl --nodes {{.NODE}} health` after the apply, and
    the short name `node03` doesn't resolve from the laptop.
  - The full name does resolve, and it still matches topf's node filter.
  - If the full name doesn't resolve either, run the health check by address
    (see Rollback).
- `apply-node` needs a rendered `clusterconfig/talosconfig` (a precondition):
  run `task talos:generate-clusterconfig CLUSTER_NAME=mini` first. The
  rendered files are gitignored and hold secrets; delete them when done.
- **After step 2 or step 3 merges, all three node patches are in main.**
  - Never run `task talos:apply-clusterconfig` without `DRY_RUN=true`: it would
    flap all three nodes at once.
  - **Step 3 pre-check, before the PR merges:** on main, the cluster dry run
    must say "no changes to apply" on every node, so the only diff step 3
    applies is its own.
  - Apply node by node only, with `talos:apply-node`.
- Run from a non-interactive shell (an agent), add `CONFIRM=false`. Without it
  `topf apply` asks for confirmation, gets no answer, **skips the apply**, and
  the task still exits 0 after its health check (seen in step 1, Dec 2026).
  After every apply, check the live selector, which prints no secrets. Up to
  step 2:
  `talosctl -n 172.21.31.N get machineconfig -o json | jq -r .spec | yq -r '.machine.network.interfaces[]?.deviceSelector.busPath'`.
  From step 3 (must print the selector once, and the line above nothing):
  `talosctl -n 172.21.31.N get machineconfig -o json | jq -r .spec | yq -r 'select(.kind == "LinkAliasConfig") | .selector.match'`.
- **Step 3 only: etcd on a control-plane node.** While the address is gone
  (tens to hundreds of milliseconds, estimated from the Talos source, not
  measured), a node with no etcd subnet can advertise one of its IPv6
  router-advertisement addresses as its etcd peer URL and then switch back: two
  member updates that need quorum
  (`internal/app/machined/pkg/controllers/etcd/spec.go`,
  `etcd/advertised_peer.go`). **The owner's decision (Dec 13) is to pin the
  subnets first:** `cluster.etcd.advertisedSubnets` and `listenSubnets` and the
  kubelet's `nodeIP.validSubnets` are `172.21.31.0/24` (PR #2728,
  `ETCD-SUBNETS.md`; its rendered-config comparison and apply steps are
  there). **Apply that on all three nodes, with its checks, before step 3**:
  with a subnet set, Talos writes no new etcd spec while no address matches, so
  the peer URL can't change in the flap. Kubelet is safe either way
  (the kubelet's node IP controller keeps the last node IP while no address matches). Still check after each step 3
  apply that `talosctl -n 172.21.31.3 etcd members` lists every peer URL as
  `https://172.21.31.N:2380` and `etcd status` answers for all three nodes.
- **Step 3 only: leader and recovery.** Before each apply check the leader
  (`talosctl -n 172.21.31.1,172.21.31.2,172.21.31.3 etcd status`): if the target
  node leads, `talosctl -n <node> etcd forfeit-leadership` first (with the
  owner's approval). Confirm console access to the MS-A2s before the first node:
  after step 3 there is no DHCP fallback. `TOPF_MODE=try` makes Talos revert
  the change unless it is re-applied within the timeout (topf 0.6.2; the
  timeout is unverified here), the only automatic recovery if a node becomes
  unreachable, but a revert flaps the node again.
- Prefix each apply with `TOPF_MODE=no-reboot`.
  - topf's default mode is `auto`, which reboots if topf is told the change
    needs one (topf's own handling is unverified here).
  - With `no-reboot`, topf asks Talos not to reboot, and a change that needs
    one is refused instead.
  - A network change should apply live, so a refusal means stop and ask.
  - Talos 1.14.5 itself never reboots on an apply (its `AUTO` becomes
    `NO_REBOOT`; checked in the #2728 review). topf's own `auto` handling is
    not verified here, so keep `no-reboot`.
- **If the nodes were rebooted after #2728** (the listen narrowing), etcd is
  bound to `172.21.31.N` instead of every address, so during this step's flap
  its socket is bound to an address that is briefly gone. The review expects
  etcd to recover when the address returns, but that wasn't tested: **do this
  step before rebooting for the narrowing** (`ETCD-SUBNETS.md`, step 4), as the
  order there says, and check `etcd members` and `etcd status` after each
  node.

## Order

The order is the owner's choice; this one is a suggestion.

1. **node03 first.** It runs the GPU workloads, so a problem shows up quickly
   and only the GPU apps are affected. Meanwhile node01 and node02 keep etcd
   quorum and the API.
2. Then node02.
3. node01 last.

## Per node (every step uses the same procedure)

1. **Step 2 only: check that the router still has the node's static lease.** If
   the change goes wrong, the node falls back to the same address. On the
   router:

   ```
   /ip dhcp-server lease print count-only where address=172.21.31.3 dynamic=no
   ```

   The count must be 1.

2. **Dry run of the whole cluster:**

   ```
   task talos:apply-clusterconfig CLUSTER_NAME=mini DRY_RUN=true
   ```

   What the diff should contain:
   - **Step 1:** all three nodes, limited to the deviceSelector.
   - **Step 1.5:** all three nodes, limited to the three added `ignore`
     entries.
   - **Step 2:** only nodes whose patch isn't applied yet, limited to the eth2
     entry (`dhcp`, `addresses`, `routes`). Already-applied nodes say "no
     changes to apply".
   - **Step 3:** only nodes not yet converted: `machine.network.interfaces`
     removed (the eth2 entry and the three `ignore`s), plus the
     `LinkAliasConfig` and `LinkConfig` `lan0` documents added. Converted
     nodes say "no changes to apply".
   - Any other diff, or any sign that a reboot is required: stop.

3. **Dry run of this node:**

   ```
   task talos:apply-node CLUSTER_NAME=mini NODE=node03.mini.rtrox.io DRY_RUN=true
   ```

4. **Steps 2 and 3: cordon the node.**

   ```
   kubectl cordon node03
   ```

   - A drain is optional.
   - If you drain, mind the Rook/Ceph PodDisruptionBudgets: never drain a
     second node while Ceph isn't HEALTH_OK.

5. **Apply this node** (with the owner's approval):

   ```
   TOPF_MODE=no-reboot task talos:apply-node CLUSTER_NAME=mini NODE=node03.mini.rtrox.io CONFIRM=false
   ```

   - **Steps 2 and 3 (the node is cordoned):** add `HEALTH=false`.

     ```
     TOPF_MODE=no-reboot task talos:apply-node CLUSTER_NAME=mini NODE=node03.mini.rtrox.io CONFIRM=false HEALTH=false
     ```

     The task's trailing `talosctl health` waits for every node to be
     schedulable, so on a cordoned node it hangs forever (seen in step 2: the
     apply had finished in about a second). With health skipped, the checks in
     steps 6 and 8 are mandatory: they replace it.
   - In steps 2 and 3, expect the flap described at the top: the address is
     removed and re-added, the routes on eth2 are flushed, Talos restores its
     own, and Cilium's direct node routes must come back. In step 3 the
     removal and re-add can be a moment apart, while Talos sets the `lan0`
     alias on eth2.
   - Watch from a second terminal:
     - `talosctl -n 172.21.31.3 get addresses`
     - `talosctl -n 172.21.31.3 get routes`
     - `kubectl get nodes`

6. **Steps 2 and 3: check that Cilium's routes are back.** Both checks must pass:
   - **(a) Node routes.** Poll every 10 seconds, starting right after the
     apply. There must be exactly 2 lines, one via each of the two peer node
     addresses. The command prints only destination and gateway:

     ```
     talosctl -n 172.21.31.3 get routestatus -o json | jq -r 'select(((.spec.dst // "") | test("^10\\.244\\.[0-9]+\\.0/24$")) and .spec.outLinkName == "eth2") | "\(.spec.dst) via \(.spec.gateway)"'
     ```

   - **(b) Cilium health.** The `Cluster health: 3/3 reachable (<time>)` line
     must show 3/3, and its timestamp must be **later than the apply time**.
     - The background probe runs about every 2 minutes, so wait up to about 2
       minutes for a fresh one.
     - `--probe` doesn't force a fresh probe on Cilium 1.20.5 (it's a hidden
       flag; tested), so don't rely on it.
     - Until the timestamp is fresh, only check (a) protects you.

     ```
     kubectl -n kube-system exec $(kubectl -n kube-system get pod -l k8s-app=cilium --field-selector spec.nodeName=node03 -o name) -c cilium-agent -- cilium-health status
     ```

   - If (a) isn't back about 60 seconds after the apply, or (b) isn't 3/3 once
     it is fresh:
     1. Ask the owner to approve deleting that node's cilium pod:
        `kubectl -n kube-system delete pod -l k8s-app=cilium --field-selector spec.nodeName=node03`.
     2. Re-check (a) and (b).
   - Only when both pass: `kubectl uncordon node03`.

7. **Check the result:**
   - **Step 1:**
     - `talosctl -n 172.21.31.3 get addressstatus` and `get routes` show eth2
       unchanged.
     - `talosctl -n 172.21.31.3 get operatorspecs -o yaml` shows `dhcp4/eth2`
       at layer `configuration`, and the dhcp4 operators of eth0, eth1 and
       eth3 at layer `default`.
   - **Step 1.5:**
     - `get operatorspecs` lists only `dhcp4/eth2`.
     - eth2's address and route are unchanged.
   - **Step 2:**
     - `get addressspecs` shows `eth2/172.21.31.3/16` from the `configuration`
       layer, not `operator`.
     - `get routespecs` shows one default route, from the `configuration`
       layer, with the same gateway (172.21.254.1) and metric (1024) as
       before. Its prefsrc and protocol change (protocol `boot` becomes
       `static`), which is harmless.
     - `get operatorspecs` has no dhcp4 entries left.
     - `get resolvers` still shows 172.21.99.10, 172.21.99.3, then 1.1.1.1.
   - **Step 3:**
     - eth2 carries the alias (prints `lan0`, and nothing about the MAC):
       `talosctl -n 172.21.31.3 get linkstatuses -o json | jq -r 'select(.metadata.id == "eth2") | .spec.alias'`.
     - `get addressspecs` shows `lan0/172.21.31.3/16` from the
       `configuration` layer, and no `eth2/172.21.31.3/16`.
     - `get addressstatus` shows 172.21.31.3/16 on eth2 again.
     - `get routespecs` shows one default route,
       `inet4/172.21.254.1//1024`, from the `configuration` layer, metric
       1024.
     - `get operatorspecs` is still empty, and `get linkspecs` has no spec for
       eth0, eth1 or eth3.
     - `get resolvers` still shows 172.21.99.10, 172.21.99.3, then 1.1.1.1.

8. **Wait before the next node** until all of these hold:
   - The node is Ready and uncordoned: `kubectl get nodes`.
   - Steps 2 and 3: checks (a) and (b) from item 6 passed.
   - etcd has 3 healthy members:

     ```
     talosctl -n 172.21.31.3 etcd members
     talosctl -n 172.21.31.1,172.21.31.2,172.21.31.3 etcd status
     ```

   - Ceph is HEALTH_OK:

     ```
     kubectl -n rook-ceph exec deploy/rook-ceph-tools -- ceph status
     ```

## Rollback

- **Normal path:**
  1. Revert the step: drop the node's static patch, drop the `ignore`
     entries, or restore 08's old selector.
  2. Dry-run.
  3. Re-apply that node.
  - Reverting step 2 puts the node back on DHCP, which hands out the same
    address from the router's static lease.
  - **That is a bigger flap than the forward change.** The static address goes
    away, and eth2 has no IPv4 address at all until the DHCP ACK arrives.
  - Use the same procedure as step 2: cordon first, re-apply, then require
    checks (a) and (b), deleting the cilium pod if needed. Uncordon only after
    both pass.
  - Reverting step 3 (revert its PR, then re-apply node by node) puts the
    legacy form back. The address ID changes back to `eth2/...`, so it flaps
    once more, like the forward change (it may not: if the kernel alias is
    removed before the `lan0` spec is torn down, the teardown sees no link and
    leaves the address): same procedure. The node should stay on its static
    address throughout. Removing the `LinkConfig` switches Talos's default DHCP
    back on (`RunDefaultDHCPOperators`), so a DHCP operator can start for a
    moment before the restored legacy entries are processed; a lease would sit
    below the configured address's layer.
- **If `mini.rtrox.io` or the node names are unreachable, go by address:**
  - Talos API: `talosctl -n 172.21.31.N -e 172.21.31.N ...`
  - Kubernetes API through a healthy node:
    `kubectl --server https://172.21.31.N:6443 ...`. If TLS rejects the
    address, add `--tls-server-name mini.rtrox.io`.
- **If a node has no network at all**, for example after a selector mistake:
  - Recover from the console.
  - Under secureboot/UKI, use the Talos dashboard's network config screen
    (platform network config in META) to bring the network up. Kernel cmdline
    edits aren't possible.
  - Then apply the corrected config.
