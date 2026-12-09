# Static addresses for mini's nodes (#2556)

Mini's three nodes take their addresses from the router's DHCP static leases.
Core hosts must not depend on DHCP, so they move to static addresses that pin
exactly what DHCP gives them today. Nothing should change on the wire.

| Node   | Port                    | Address        | Default route                   | MTU                |
| ------ | ----------------------- | -------------- | ------------------------------- | ------------------ |
| node01 | eth2, PCI 0000:05:00.0  | 172.21.31.1/16 | via 172.21.254.1, metric 1024   | 1500 (driver default) |
| node02 | eth2, PCI 0000:05:00.0  | 172.21.31.2/16 | via 172.21.254.1, metric 1024   | 1500 (driver default) |
| node03 | eth2, PCI 0000:05:00.0  | 172.21.31.3/16 | via 172.21.254.1, metric 1024   | 1500 (driver default) |

DHCP supplies nothing else today:

- The hostname is pinned by `all/01-hostname.yaml.tpl`.
- The resolvers come from `control-plane/03-dns.yaml`.
- NTP is Talos's default (time.cloudflare.com).

The work is two steps, each a separate PR. **Step 1 is merged and applied on
all three nodes before step 2 is reviewed.** Step 2's branch is based on step 1's.
After step 1 lands, merge main into step 2's branch (a merge, not a rebase,
since force-pushes are denied).

1. **Narrow the selector** (`control-plane/08-interfaces.yaml`):
   - Change `busPath: "0*"` to `busPath: "0000:05:00.0"`, with DHCP still on.
   - The old selector matched all four NICs, so Talos also ran DHCP on the
     unplugged eth0, eth1 and eth3.
   - The new selector matches only eth2: the X710's first SFP+ port, the same
     bus path on all three nodes.
   - Why busPath: MACs never go in this repo, and `driver: i40e` would match
     both X710 ports.
   - Residual risk: moving the card to another PCI slot leaves the node with no
     network config. Recover from the console: fix the selector, or boot and
     apply a corrected config there.
2. **Static address** (`node/<host>/NN-static-address.yaml`):
   - Each patch has the same selector, `dhcp: false`, the address, and the
     default route with an explicit metric.
   - It merges into 08's entry because the selectors match, so each node still
     renders exactly one interface entry.
   - Keep 08 and the three patches in step: a different selector would add a
     second entry for the same port.

## Before you start

- Render and validate: `task talos:validate-clusterconfig CLUSTER_NAME=mini`.
- Use the full node name in `NODE=`, e.g. `NODE=node03.mini.rtrox.io`.
  - `apply-node` runs `talosctl --nodes {{.NODE}} health` after the apply, and
    the short name `node03` does not resolve from the laptop.
  - The full name does resolve, and it still matches topf's node filter.
  - If the full name doesn't resolve either, run the health check by address
    (see Rollback).
- Prefix each apply with `TOPF_MODE=no-reboot`.
  - topf's default mode is `auto`, which reboots if Talos says the change
    needs one.
  - With `no-reboot`, Talos refuses such a change instead of rebooting.
  - A network change should apply live, so a refusal means stop and ask.

## Order

1. **node03 first.** It runs the GPU workloads, so a problem shows up quickly
   and only the GPU apps are affected. node01 and node02 keep etcd quorum and
   the API meanwhile.
2. Then node02.
3. node01 last.

The order is the owner's choice; this is only a suggestion.

## Per node (step 1, then step 2 later with the same procedure)

1. **Step 2 only: check the router still has the node's static lease.** If the
   change goes wrong, the node falls back to the same address. On the router:

   ```
   /ip dhcp-server lease print count-only where address=172.21.31.3 dynamic=no
   ```

   The count must be 1.
2. **Dry run of the whole cluster:**

   ```
   task talos:apply-clusterconfig CLUSTER_NAME=mini DRY_RUN=true
   ```

   - **Step 1:** all three nodes show a diff, limited to the deviceSelector.
   - **Step 2:** only nodes whose patch isn't applied yet show a diff, limited
     to the interface entry (`dhcp`, `addresses`, `routes`). Already-applied
     nodes say "no changes to apply".
   - Any other diff, or any sign that a reboot is required: stop.
3. **Dry run of this node:**

   ```
   task talos:apply-node CLUSTER_NAME=mini NODE=node03.mini.rtrox.io DRY_RUN=true
   ```

4. **Apply this node** (with the owner's approval):

   ```
   TOPF_MODE=no-reboot task talos:apply-node CLUSTER_NAME=mini NODE=node03.mini.rtrox.io
   ```

   - Expect a short address flap on eth2 in step 2, when the DHCP operator
     stops and the static address takes over.
   - During the flap, watch from a second terminal:
     - `talosctl -n 172.21.31.3 get addresses`
     - `talosctl -n 172.21.31.3 get routes`
     - `kubectl get nodes`
5. **Check the result:**
   - **Step 1:**
     - `talosctl -n 172.21.31.3 get addressstatus` and `get routes` show
       eth2 unchanged.
     - `talosctl -n 172.21.31.3 get operatorspecs` lists dhcp4 only on eth2,
       not on eth0, eth1 or eth3.
   - **Step 2:**
     - `get addressspecs` shows `eth2/172.21.31.3/16` from the
       `configuration` layer, not `operator`.
     - `get routespecs` shows one default route via 172.21.254.1, metric
       1024, from the `configuration` layer, not `operator`.
     - `get operatorspecs` has no dhcp4 entries left.
     - `get resolvers` still shows 172.21.99.1 then 1.1.1.1.
6. **Wait before the next node** until all of these hold:
   - The node is Ready: `kubectl get nodes`.
   - etcd has 3 healthy members:

     ```
     talosctl -n 172.21.31.3 etcd members
     talosctl -n 172.21.31.1,172.21.31.2,172.21.31.3 etcd status
     ```

   - Ceph reports HEALTH_OK:

     ```
     kubectl -n rook-ceph exec deploy/rook-ceph-tools -- ceph status
     ```

## Rollback

- **Normal path:**
  1. Revert the change: drop the node's static patch, or restore 08's old
     selector.
  2. Dry-run.
  3. Re-apply that node.
  - Step 2 falls back to DHCP, which hands out the same address from the
    router's static lease.
- **If `mini.rtrox.io` or the node names are unreachable, go by address:**
  - Talos API: `talosctl -n 172.21.31.N -e 172.21.31.N ...`
  - Kubernetes API through a healthy node:
    `kubectl --server https://172.21.31.N:6443 ...`
    (if TLS complains about the address, add `--tls-server-name mini.rtrox.io`).
- **If a node has no network at all**, for example after a selector mistake or
  a moved NIC, recover from the console. Fix the patch, then boot and apply the
  corrected config there.
