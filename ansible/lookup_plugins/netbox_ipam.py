"""The `netbox_ipam` lookup: VLANs and LoadBalancer reservations from NetBox
(issue #2920, phases C2 and C3; they came from inventory/sites.yaml before).

    lookup('netbox_ipam', 'vlan', site='apartment', name='management')
        -> {name, vid, cidr, router[, dhcp: {start, end}]}
    lookup('netbox_ipam', 'vlans', site='apartment')
        -> [the same, for every VLAN of the site, by VLAN ID]
    lookup('netbox_ipam', 'reserved', site='apartment', name='envoy-internal')
        -> '172.19.32.1'
    lookup('netbox_ipam', 'site_vlans', site='apartment')
        -> {<vlan>: {id, purpose, cidr, router, dhcp, dns_servers, lease_time,
                     subnets: {<name>: {cidr, purpose[, kea_reservations]}}}}
           (sites.yaml's sites.<site>.vlans, for the kea and knot roles)
    lookup('netbox_ipam', 'sites')
        -> {<site>: {vlans: <as site_vlans>, loadbalancer_pools: {<name>: {cidr[, moves_to]}}}}
           (every site with a VLAN or a pool, for Kea's reservation guard)

The source follows the inventory, as preflight.yaml decides it: with
inventory/netbox.yaml, NetBox itself (its api_endpoint, the view-only
NETBOX_INVENTORY_TOKEN the ansible:* tasks export); with the offline snapshot
(OFFLINE=true), the IPAM snapshot written next to it by task
netbox:inventory-snapshot (refused if it is older than the inventory snapshot
by more than MAX_IPAM_SNAPSHOT_LAG_SECONDS). Any other inventory fails. Never falls back to the
YAML, and never to the snapshot when NetBox is down: every failure (NetBox
unreachable, a missing, ambiguous or malformed object) fails the task with the
object's name. The selection logic is ansible/netbox/netbox_ipam.py.
"""

from __future__ import annotations

import importlib.util
import pathlib

from ansible.errors import AnsibleLookupError
from ansible.plugins.lookup import LookupBase

DOCUMENTATION = r"""
name: netbox_ipam
short_description: VLANs and LoadBalancer reservations from NetBox
description:
  - See the module docstring (ansible/lookup_plugins/netbox_ipam.py).
options:
  _terms:
    description: The query, one of vlan, vlans, reserved, site_vlans, sites.
    required: true
  site:
    description: The NetBox site slug.
  name:
    description: The VLAN name (vlan) or the reserved address's description (reserved).
"""

_CORE = pathlib.Path(__file__).resolve().parents[1] / "netbox" / "netbox_ipam.py"
_spec = importlib.util.spec_from_file_location("home_ops_netbox_ipam", _CORE)
core = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(core)

# Cached per process, by source: within one process a source is read (NetBox
# fetched, or the snapshot loaded) once, however many values it renders. Ansible
# runs each task in a forked worker process, so in a play this lasts one task;
# a value templated in the controller process itself keeps it for the run.
_CACHE: dict = {}


def _source(variables) -> tuple[str, pathlib.Path]:
    sources = list((variables or {}).get("ansible_inventory_sources") or [])
    if len(sources) != 1:
        raise core.IpamError("the inventory must be exactly one source (inventory/netbox.yaml or the offline snapshot)")
    src = pathlib.Path(str(sources[0])).resolve()
    if src.name == "netbox.yaml":
        return "netbox", src
    if src.name == core.SNAPSHOT_NAME:
        return "offline", src
    raise core.IpamError(f"inventory {src.name} is neither inventory/netbox.yaml nor the offline snapshot")


def _listings(variables) -> dict:
    import os

    kind, path = _source(variables)
    key = (kind, str(path))
    if key not in _CACHE:
        if kind == "offline":
            _CACHE[key] = core.read_snapshot(path.parent / core.IPAM_SNAPSHOT_NAME, inventory_snapshot=path)
        else:
            _CACHE[key] = core.fetch(core.api_endpoint(path), os.environ.get(core.TOKEN_ENV, ""))
    return _CACHE[key]


class LookupModule(LookupBase):
    def run(self, terms, variables=None, **kwargs):
        if len(terms) != 1 or not isinstance(terms[0], str):
            raise AnsibleLookupError("netbox_ipam: give exactly one query (vlan, vlans, reserved, site_vlans or sites)")
        try:
            return [core.query(_listings(variables), terms[0], **kwargs)]
        except core.IpamError as e:
            raise AnsibleLookupError(f"netbox_ipam: {e}") from None
