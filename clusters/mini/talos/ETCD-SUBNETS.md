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
- **Listen addresses: narrower.** Before: `0.0.0.0` for peers and clients.
  After: the node's address in the subnet, plus `127.0.0.1` for clients (the
  kube-apiserver connects to 127.0.0.1). Talos defaults `listenSubnets` to
  `advertisedSubnets`, so setting only the advertised one would have narrowed
  it anyway; both are explicit. Nothing else connects to etcd: the
  `kubeEtcd` scrape in kube-prometheus-stack is off.
- **While no address matches** (a flap, a missing address), Talos keeps the
  last etcd spec instead of writing a new one, so etcd isn't restarted with a
  wrong address. At a boot the node needs its static address first, which is
  how it already comes up.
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
   `network`). Say whether it needs a reboot: with `TOPF_MODE=no-reboot` Talos
   refuses a change that needs one instead of rebooting. A reboot of one control
   plane node at a time is acceptable (etcd keeps quorum, Ceph keeps its mons);
   if the dry run says one is needed, drop `no-reboot` for the apply.
2. **Before each node:** check the etcd leader
   (`talosctl -n 172.21.31.1,172.21.31.2,172.21.31.3 etcd status`). If the
   target node leads, run `talosctl -n <node> etcd forfeit-leadership` first.
   Start with node03 (GPU apps only), then node02, then node01.
3. **After each node, before the next:** all of these must hold.
   - Three members, none a learner, every peer URL `https://172.21.31.N:2380`:
     `talosctl -n 172.21.31.3 etcd members`.
   - `talosctl -n 172.21.31.1,172.21.31.2,172.21.31.3 etcd status` answers for
     all three, with one leader and no errors.
   - The node's etcd spec shows the narrower listen addresses:
     `talosctl -n 172.21.31.N get etcdspecs -o json | jq -c '.spec | {advertisedAddresses, listenPeerAddresses, listenClientAddresses}'`
     must print `["172.21.31.N"]`, `["172.21.31.N"]` and `["127.0.0.1","172.21.31.N"]`.
   - The node is Ready with `InternalIP` `172.21.31.N`
     (`kubectl get nodes -o wide`), and Ceph is `HEALTH_OK`
     (`kubectl -n rook-ceph exec deploy/rook-ceph-tools -- ceph health`).
4. **Roll back** by reverting this change and applying the same way, one node at
   a time. That returns etcd to listening on every address.

The apply only changes these fields; it doesn't touch eth2, so there's no
network flap in this step. Do it **before** the network documents (#2593).
