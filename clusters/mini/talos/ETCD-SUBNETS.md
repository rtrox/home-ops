# Pinning etcd's and the kubelet's subnets

`control-plane/17-etcd-subnets.yaml` and `control-plane/01-node.yaml` fix the
addresses etcd and the kubelet may use to the nodes' subnet, `172.21.31.0/24`.
The nodes also hold IPv6 router-advertisement addresses on eth2. A network
change that removes and re-adds eth2's IPv4 address (the Talos 1.14 network
documents, #2593) could make etcd advertise one of those for a moment and then
switch back: two member updates that need quorum. With the subnets pinned the
advertised peer URL cannot change.

## What changes

Rendered config before and after, compared field by field (the rendered
documents hold secrets, so only these fields are read):

| Field | Before | After |
| --- | --- | --- |
| `cluster.etcd.advertisedSubnets` | unset | `172.21.31.0/24` |
| `cluster.etcd.listenSubnets` | unset | `172.21.31.0/24` |
| `KubeNodeConfig` `nodeIP.validSubnets` | `172.16.0.0/12` | `172.21.31.0/24` |

Everything else in all three nodes' rendered documents is identical.

What Talos derives from them
(`internal/app/machined/pkg/controllers/etcd/spec.go`, v1.14.5):

- **Advertised address: unchanged.** Before: the first routed address, which is
  `172.21.31.N` (live `etcdspecs`). After: the node's current addresses inside
  the subnet. Each node has exactly one IPv4 address there, its own, so the
  peer URL stays `https://172.21.31.N:2380`.
- **Listen addresses: narrower, but only at etcd's next start.** Before:
  `0.0.0.0` for peers and clients. After: the node's address in the subnet, plus
  `127.0.0.1` for clients (the kube-apiserver connects to 127.0.0.1). Talos
  defaults `listenSubnets` to `advertisedSubnets`, so setting only the
  advertised one would have narrowed it anyway; both are explicit. Nothing else
  connects to etcd: the `kubeEtcd` scrape in kube-prometheus-stack is off.
  **The running etcd keeps its old sockets.** The etcd service reads the spec
  only when it starts (`system/services/etcd.go`, `PreFunc`), nothing restarts
  it when the spec changes, and in Talos 1.14.5 an apply never reboots (`auto`
  becomes `no-reboot`). So after the apply `etcdspecs` shows the narrow
  addresses while etcd still listens on every address
  (`talosctl -n 172.21.31.N netstat -l -t`), until the node's next reboot (the
  next Talos upgrade by tuppr, or a reboot you choose, see "Apply", step 4).
- **While no address matches** (a flap, a missing address), Talos keeps the
  last etcd spec instead of writing a new one, so etcd isn't restarted with a
  wrong address, and the advertised-peer controller only updates a member when
  the peer URL differs. **This holds with the pin applied and no reboot, which
  is the protection #2710 needs**; it doesn't depend on the listen narrowing.
  At a boot the node needs its static address first, which is how it already
  comes up.
- **kubelet:** the node IP is already `172.21.31.N` (it is the only address in
  `172.16.0.0/12`); the narrower range only rules out a later second one.

Talos 1.14.5 has no etcd document: `cluster.etcd` is the legacy v1alpha1 field.
(A new `EtcdMemberConfig` document is in Talos's main branch only.)

## Apply

Same procedure as `STATIC-ADDRESSES.md` ("Before you start", "Per node"): one
node at a time with `task talos:apply-node`, the full node name in `NODE=`,
`CONFIRM=false` from a non-interactive shell, never `apply-clusterconfig`
without `DRY_RUN=true`. Each apply is the owner's gated command.

1. **Dry run** (`task talos:apply-clusterconfig CLUSTER_NAME=mini DRY_RUN=true`).
   Each node must show only the three fields above (and nothing from
   `network`). In Talos 1.14.5 an apply never reboots, in any mode, so none is
   expected; if the dry run or the apply says otherwise, stop and ask. (The
   review used a newer `talosctl` than the nodes' 1.14.5; the dry run's
   validation on the nodes is the real check.)
2. **Before each node:** check the etcd leader
   (`talosctl -n 172.21.31.1,172.21.31.2,172.21.31.3 etcd status`). If the
   target node leads, run `talosctl -n <node> etcd forfeit-leadership` first.
   On Dec 13 node01 led, so it needs that when its turn comes. Start with
   node03 (GPU apps only), then node02, then node01.
3. **After each node, before the next:** all of these must hold.
   - Three members, none a learner, every peer URL `https://172.21.31.N:2380`:
     `talosctl -n 172.21.31.3 etcd members`.
   - `talosctl -n 172.21.31.1,172.21.31.2,172.21.31.3 etcd status` answers for
     all three, with one leader and no errors.
   - The node's etcd spec has the pinned addresses:
     `talosctl -n 172.21.31.N get etcdspecs -o json | jq -c '.spec | {advertisedAddresses, listenPeerAddresses, listenClientAddresses}'`
     must print `["172.21.31.N"]`, `["172.21.31.N"]` and `["127.0.0.1","172.21.31.N"]`.
     This is the spec, not the running sockets (see above).
   - The node is Ready with `InternalIP` `172.21.31.N`
     (`kubectl get nodes -o wide`), and Ceph is `HEALTH_OK`
     (`kubectl -n rook-ceph exec deploy/rook-ceph-tools -- ceph health`).
4. **Optional, the owner's call: a controlled reboot to put the listen
   narrowing in place.** Without it the narrowing arrives at the next reboot
   anyway, such as tuppr's next Talos upgrade, and #2710 doesn't need it (the
   advertised-address protection is already live). Rebooting first would mean
   #2710's flap runs with etcd bound to `172.21.31.N` instead of every address;
   the review expects etcd to recover when the address returns, but that wasn't
   tested. So **do #2710 first, then reboot**, or accept the surprise at the next
   upgrade. If you reboot, one node at a time, with the leader check and
   `forfeit-leadership` first. After each: `talosctl -n 172.21.31.N netstat -l -t`
   shows `172.21.31.N:2380`, `127.0.0.1:2379` and `172.21.31.N:2379` and no
   wildcard etcd sockets, plus the etcd and Ceph checks above. Ceph has one mon
   per node and keeps quorum; `talosctl reboot` doesn't consult
   PodDisruptionBudgets (the CNPG primary's allows 0 disruptions, so CNPG fails
   over), and if a node could be down for more than 10 minutes, set
   `ceph osd set noout` first and unset it after.
5. **Roll back** by reverting this change and applying the same way, one node at
   a time. The advertised subnet goes at once; etcd goes back to listening on
   every address only after the node's next reboot.

The apply only changes these fields; it doesn't touch eth2, so there's no
network flap in this step. Do it **before** the network documents (#2593).
