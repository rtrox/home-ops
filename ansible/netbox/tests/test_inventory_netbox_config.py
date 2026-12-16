"""Runs inventory/netbox.yaml through the real netbox.netbox.nb_inventory plugin
against a fake NetBox (made-up objects, fake serials, no MACs): no network.

Needs ansible-core, the pinned collection and pytz, so it is skipped by the
stdlib-only `task netbox:test` and CI; `task netbox:inventory-test` runs it.
"""

import importlib.util
import json
import os
import pathlib
import tempfile
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("inventory_diff", HERE.parent / "inventory_diff.py")
idiff = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(idiff)
CONFIG = HERE.parents[2] / "inventory" / "netbox.yaml"
COLLECTIONS = pathlib.Path(os.environ.get("ANSIBLE_COLLECTIONS_PATH", HERE.parent / ".collections"))

try:
    import pytz  # noqa: F401  (the plugin refuses to run without it)
    import yaml
    from ansible.parsing.dataloader import DataLoader
    from ansible.plugins.loader import init_plugin_loader

    init_plugin_loader([str(COLLECTIONS)])
    from ansible.cli.inventory import InventoryCLI
    from ansible.inventory.manager import InventoryManager
    from ansible.vars.manager import VariableManager
    from ansible_collections.netbox.netbox.plugins.inventory import nb_inventory as nb
    from packaging import version

    HAVE_PLUGIN = True
except Exception:  # pragma: no cover - the stdlib-only run
    HAVE_PLUGIN = False

TOKEN = "nbt_fakekey.fakesecret"


def ref(i, slug, **extra):
    return {"id": i, "slug": slug, "name": slug, **extra}


SITES = {1: ref(1, "apartment", prefix_count=0), 2: ref(2, "house", prefix_count=0)}
ROLES = {
    s: ref(n, s)
    for n, s in enumerate(
        ["dns", "avahi", "dns_apartment_pis", "proxmox", "runners", "dns_apartment", "dns_primary", "unmanaged", "discovered", "ztnet"],
        start=1,
    )
}
MANAGED = [{"id": 1, "name": "ansible-managed", "slug": "ansible-managed"}]
OTHER_TAG = [{"id": 2, "name": "inventory-sync", "slug": "inventory-sync"}]


def device(i, name, role, site, ip, status="active", tags=MANAGED, ctx=None, virtual=False, cluster=None, oob=None):
    d = {
        "id": i,
        "name": name,
        "role": ROLES[role] if role else None,
        "site": SITES[site],
        "status": {"value": status, "label": status.title()},
        "tags": tags + OTHER_TAG,
        "primary_ip": {"id": i, "address": f"{ip}/16", "family": {"value": 4}},
        "primary_ip4": {"id": i, "address": f"{ip}/16", "family": {"value": 4}},
        "primary_ip6": None,
        "oob_ip": {"id": i + 500, "address": oob} if oob else None,
        "platform": None,
        "tenant": None,
        "config_context": ctx or {},
        "local_context_data": None,
        "custom_fields": {"os_version": "13"},
        "virtual_chassis": None,
    }
    if virtual:
        d.update({"cluster": cluster, "vcpus": 2, "memory": 2048, "disk": 20})
    else:
        d.update(
            {
                "serial": f"FAKE-{i}",
                "asset_tag": None,
                "device_type": {"id": 1, "slug": "generic", "manufacturer": {"id": 1, "slug": "generic"}},
                "rack": None,
                "location": None,
                "cluster": None,
            }
        )
    return d


PVE = {"id": 1, "name": "pve", "type": {"id": 1}, "group": None, "site": SITES[1]}
DO = {"id": 2, "name": "digitalocean-sfo3", "type": {"id": 2}, "group": None, "site": SITES[1]}

DEVICES = [
    # ansible_user stands for a key from a site- or role-wide context: not
    # in the allowlist, so it must stay inside netbox_config_context.
    device(1, "ns1.rtrox.io", "dns", 2, "172.30.99.1", ctx={"keepalived_state": "MASTER", "ansible_user": "root"}),
    device(
        2, "avahi.rtrox.io", "avahi", 2, "172.30.99.3", status="offline",
        ctx={"vlan_interfaces": [{"interface": "eth0", "vlan_id": 200}]},
    ),
    device(3, "ns3.rtrox.io", "dns_apartment_pis", 1, "172.21.99.3", ctx={"keepalived_state": "MASTER", "vlan": "trusted"}),
    device(4, "pve.rtrox.io", "proxmox", 1, "172.21.1.21", ctx={"proxmox_ssh_github_username": "rtrox"}),
    device(5, "node01.mini.rtrox.io", "unmanaged", 1, "172.21.31.1", tags=[], ctx={"subnet": "mini-nodes"}),
    device(6, "nas.rtrox.io", "unmanaged", 1, "172.21.1.12", tags=[], ctx={"app_address": "172.21.1.13", "ssh_user": "nasadmin"}, oob="172.20.1.12/16"),  # BMC -> oob_address
    # An empty or null ssh_user must set nothing (group_vars' user applies).
    device(11, "emptyuser.rtrox.io", "unmanaged", 1, "172.21.1.40", tags=[], ctx={"ssh_user": ""}),
    device(12, "nulluser.rtrox.io", "unmanaged", 1, "172.21.1.41", tags=[], ctx={"ssh_user": None}),
    device(13, "blankuser.rtrox.io", "unmanaged", 1, "172.21.1.42", tags=[], ctx={"ssh_user": "  "}),
    # Tagged-less host with a play role: must not get the play's group.
    device(7, "new-pi.rtrox.io", "dns", 1, "172.21.99.9", tags=[]),
    # Offline but unmanaged: not in `offline` (that group is managed hosts only).
    device(8, "backup.rtrox.io", "unmanaged", 2, "172.30.1.22", status="offline", tags=[]),
    # Tagged but planned: offline, no role group, not in pis.
    device(9, "planned-pi.rtrox.io", "dns", 1, "172.21.99.8", status="planned"),
    # A draft (role discovered). The real query filters it out (this fake
    # ignores filters), and the pre-flight fails if one ever arrives.
    device(14, "draft.rtrox.io", "discovered", 1, "172.21.99.20", status="planned", tags=[]),
    # Tagged and active but no role: offline too (in no role group).
    device(10, "norole.rtrox.io", None, 1, "172.21.99.7"),
]
VMS = [
    device(101, "runner.rtrox.io", "runners", 1, "172.21.1.30", virtual=True, cluster=PVE),
    device(102, "dns-a1.rtrox.io", "dns_apartment", 1, "172.21.99.1", virtual=True, cluster=PVE),
    device(103, "knot-primary.rtrox.io", "dns_primary", 1, "172.21.99.5", virtual=True, cluster=PVE),
    # The ZTNet droplet (a public address in real life): a VM in a cloud cluster.
    device(104, "ztnet.rtrox.io", "ztnet", 1, "203.0.113.9", virtual=True, cluster=DO),
]
DNS_NAMES = {1: "ns1.rtrox.io", 3: "ns3.rtrox.io", 4: "pve.rtrox.io", 5: "node01.mini.rtrox.io", 101: "runner.rtrox.io"}


def ip_objects():
    out = []
    for d in DEVICES + VMS:
        virtual = d["id"] > 100
        out.append(
            {
                "id": d["id"],
                "address": d["primary_ip4"]["address"],
                "dns_name": DNS_NAMES.get(d["id"], ""),
                "assigned_object_id": 1000 + d["id"],
                "assigned_object_type": "virtualization.vminterface" if virtual else "dcim.interface",
                "assigned_object": {"id": 1000 + d["id"], "name": "eth0"},
            }
        )
    return out


def page(results):
    return {"count": len(results), "next": None, "results": results}


@unittest.skipUnless(HAVE_PLUGIN, "needs ansible-core, pytz and the netbox.netbox collection")
class NetboxInventoryConfigTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.urls = []
        cls.headers = {}

        def fake_fetch(plugin, url):
            cls.urls.append(url)
            cls.headers = dict(plugin.headers)
            path = url.split("netbox.rtrox.io", 1)[1].split("?", 1)[0]
            query = url.split("?", 1)[1] if "?" in url else ""
            if path == "/api/dcim/devices/":
                return page([d for d in DEVICES if "has_primary_ip=true" in query])
            if path == "/api/virtualization/virtual-machines/":
                return page([v for v in VMS if "has_primary_ip=true" in query])
            if path == "/api/ipam/ip-addresses/":
                return page(ip_objects())
            if path == "/api/dcim/sites/":
                return page(list(SITES.values()))
            if path == "/api/dcim/device-roles/":
                return page(list(ROLES.values()))
            if path == "/api/virtualization/clusters/":
                return page([PVE])
            return page([])

        def fake_docs(plugin):
            plugin.api_version = version.parse("4.5")
            params = ["has_primary_ip", "status__n", "status", "tag", "role", "role__n"]
            plugin.allowed_device_query_parameters = params
            plugin.allowed_vm_query_parameters = params

        cfg = yaml.safe_load(CONFIG.read_text())
        with tempfile.TemporaryDirectory() as d:
            # Next to the real group_vars, as inventory/netbox.yaml is.
            path = pathlib.Path(d, "test.netbox.yaml")
            path.write_text(yaml.safe_dump(cfg))
            pathlib.Path(d, "group_vars").symlink_to(CONFIG.parent / "group_vars")
            loader = DataLoader()
            with (
                mock.patch.object(nb.InventoryModule, "_fetch_information", fake_fetch),
                mock.patch.object(nb.InventoryModule, "fetch_api_docs", fake_docs),
                mock.patch.dict(os.environ, {"NETBOX_INVENTORY_TOKEN": TOKEN}),
            ):
                cls.inv = InventoryManager(loader=loader, sources=[str(path)])
                # What `task netbox:inventory-diff` feeds the comparer.
                out = pathlib.Path(d, "list.json")
                try:
                    InventoryCLI(["ansible-inventory", "-i", str(path), "--list", "--output", str(out)]).run()
                except SystemExit:
                    pass
                cls.listing = json.loads(out.read_text())
            vm = VariableManager(loader=loader, inventory=cls.inv)
            cls.all_vars = {
                h: vm.get_vars(host=cls.inv.get_host(h), include_hostvars=False)
                for h in ("ns1.rtrox.io", "ns3.rtrox.io", "nas.rtrox.io", "emptyuser.rtrox.io", "nulluser.rtrox.io", "blankuser.rtrox.io")
            }

    def test_list_output_through_the_comparer(self):
        inv = idiff.Inventory(self.listing)
        self.assertEqual(inv.var("ns3.rtrox.io", "address"), "172.21.99.3")  # unsafe marker unwrapped
        self.assertEqual(inv.var("ns3.rtrox.io", "ansible_user"), "rtrox")  # group_vars/all.yaml
        self.assertEqual(inv.var("ns1.rtrox.io", "ansible_user"), "rtrox")  # not the context's root
        self.assertEqual(inv.members["pis"], {"ns1.rtrox.io", "ns3.rtrox.io"})
        self.assertNotIn("netbox_serial", json.dumps(idiff.compare(inv, inv)))

    def test_group_vars_load_and_context_cannot_override_them(self):
        # ns1's context has ansible_user: root; group_vars/all.yaml says rtrox.
        self.assertEqual(self.all_vars["ns1.rtrox.io"]["ansible_user"], "rtrox")
        self.assertIn("blocky_redis_address", self.all_vars["ns1.rtrox.io"])  # group_vars/dns.yaml
        # the apartment Pis ask their own Knot secondary (a template, so check the prefix)
        self.assertTrue(str(self.all_vars["ns3.rtrox.io"]["blocky_upstream"]).startswith("127.0.0.1:"))

    def test_parsed(self):
        # A plugin failure only warns and leaves an empty inventory.
        self.assertEqual(len(self.inv.get_hosts()), len(DEVICES) + len(VMS))

    def members(self, group):
        g = self.inv.groups.get(group)
        return sorted(h.name for h in g.get_hosts()) if g else []

    def hv(self, host):
        return self.inv.get_host(host).get_vars()

    def test_bearer_token_from_env(self):
        self.assertEqual(self.headers.get("Authorization"), f"Bearer {TOKEN}")

    def test_queries(self):
        dev = next(u for u in self.urls if "/api/dcim/devices/" in u)
        self.assertIn("has_primary_ip=true", dev)
        self.assertIn("status__n=decommissioning", dev)
        # Drafts (role discovered) never reach the inventory: the cluster's
        # discovery token can create one with a real host's name.
        self.assertIn("role__n=discovered", dev)
        self.assertNotIn("exclude=config_context", dev)
        for skipped in ("/api/dcim/interfaces/", "/api/ipam/services/", "/api/dcim/racks/", "/api/ipam/prefixes"):
            self.assertFalse([u for u in self.urls if skipped in u], skipped)

    def test_drafts_are_flagged_for_the_preflight(self):
        self.assertIs(self.hv("ns1.rtrox.io")["netbox_discovered"], False)
        self.assertIs(self.hv("draft.rtrox.io")["netbox_discovered"], True)

    def test_no_cache(self):
        self.assertFalse(yaml.safe_load(CONFIG.read_text())["cache"])

    def test_only_active_tagged_hosts_get_role_groups(self):
        for g in ("dns", "pis", "unmanaged", "avahi"):
            self.assertNotIn("planned-pi.rtrox.io", self.members(g), g)
            self.assertNotIn("avahi.rtrox.io", self.members(g) if g != "unmanaged" else [], g)
        self.assertIn("planned-pi.rtrox.io", self.members("offline"))

    def test_tagged_host_without_role_is_offline(self):
        self.assertIn("norole.rtrox.io", self.members("offline"))
        groups = {g.name for g in self.inv.get_host("norole.rtrox.io").get_groups()}
        self.assertEqual(groups, {"all", "offline"})

    def test_context_keys_outside_the_allowlist_stay_nested(self):
        v = self.hv("ns1.rtrox.io")
        self.assertNotIn("ansible_user", v)
        self.assertEqual(v["netbox_config_context"]["ansible_user"], "root")
        self.assertNotIn("vlan", v)  # not in ns1's context: nothing set

    def test_empty_ssh_user_sets_no_host_var_and_group_vars_win(self):
        for h in ("emptyuser", "nulluser", "blankuser"):
            name = f"{h}.rtrox.io"
            self.assertNotIn("ansible_user", self.hv(name), name)
            self.assertEqual(self.all_vars[name]["ansible_user"], "rtrox", name)
        self.assertEqual(self.all_vars["nas.rtrox.io"]["ansible_user"], "nasadmin")

    def test_role_groups_only_for_tagged_hosts(self):
        self.assertEqual(self.members("dns"), ["ns1.rtrox.io"])
        self.assertEqual(self.members("dns_apartment_pis"), ["ns3.rtrox.io"])
        self.assertEqual(self.members("proxmox"), ["pve.rtrox.io"])
        self.assertEqual(self.members("runners"), ["runner.rtrox.io"])
        self.assertEqual(self.members("ztnet"), ["ztnet.rtrox.io"])
        self.assertEqual(
            self.members("unmanaged"),
            [
                "backup.rtrox.io", "blankuser.rtrox.io", "draft.rtrox.io", "emptyuser.rtrox.io", "nas.rtrox.io",
                "new-pi.rtrox.io", "node01.mini.rtrox.io", "nulluser.rtrox.io",
            ],
        )

    def test_meta_groups(self):
        self.assertEqual(self.members("pis"), ["ns1.rtrox.io", "ns3.rtrox.io"])
        self.assertEqual(self.members("offline"), ["avahi.rtrox.io", "norole.rtrox.io", "planned-pi.rtrox.io"])
        self.assertEqual(self.members("vms"), ["dns-a1.rtrox.io", "knot-primary.rtrox.io", "runner.rtrox.io"])

    def test_oob_address(self):
        self.assertEqual(self.hv("nas.rtrox.io")["oob_address"], "172.20.1.12/16")
        self.assertNotIn("oob_address", self.hv("ns3.rtrox.io"))
        self.assertNotIn("oob_address", self.hv("runner.rtrox.io"))

    def test_composed_vars(self):
        v = self.hv("ns3.rtrox.io")
        self.assertEqual(v["ansible_host"], "172.21.99.3")
        self.assertEqual(v["address"], "172.21.99.3")
        self.assertEqual(v["site"], "apartment")
        self.assertEqual(v["dns_name"], "ns3.rtrox.io")
        self.assertEqual(v["keepalived_state"], "MASTER")
        self.assertEqual(v["vlan"], "trusted")
        self.assertEqual(self.hv("runner.rtrox.io")["site"], "apartment")
        self.assertEqual(self.hv("node01.mini.rtrox.io")["subnet"], "mini-nodes")
        self.assertEqual(self.hv("nas.rtrox.io")["app_address"], "172.21.1.13")
        self.assertEqual(self.hv("nas.rtrox.io")["ansible_user"], "nasadmin")
        self.assertNotIn("ansible_user", self.hv("pve.rtrox.io"))
        self.assertEqual(self.hv("pve.rtrox.io")["proxmox_ssh_github_username"], "rtrox")
        self.assertEqual(self.hv("avahi.rtrox.io")["vlan_interfaces"], [{"interface": "eth0", "vlan_id": 200}])
        self.assertNotIn("dns_name", self.hv("knot-primary.rtrox.io"))

    def test_plugin_vars_are_namespaced(self):
        v = self.hv("ns1.rtrox.io")
        for name in ("tags", "status", "role", "serial", "custom_fields", "platform", "config_context"):
            self.assertNotIn(name, v)
        self.assertIn("netbox_serial", v)
        self.assertIn("ansible-managed", v["netbox_tags"])
        self.assertTrue(v["netbox_ansible_managed"])
        self.assertFalse(self.hv("nas.rtrox.io")["netbox_ansible_managed"])


if __name__ == "__main__":
    unittest.main()
