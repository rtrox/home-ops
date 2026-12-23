"""Unit tests for inventory_to_netbox.py: `python -m unittest discover -s ansible/netbox/tests`."""

import json
import re
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import inventory_to_netbox as t  # noqa: E402
import netbox_keys as k  # noqa: E402

MAC = re.compile(r"\b[0-9a-f]{2}([:-])[0-9a-f]{2}(\1[0-9a-f]{2}){4}\b", re.I)


NOT_OBJECTS = {"tags", "primary_ips", "sync_tag"}


def check_tagged(tc, d):
    for kind, objs in d.items():
        if kind in NOT_OBJECTS:
            continue
        tc.assertTrue(objs, kind)
        for o in objs:
            tc.assertIn("inventory-sync", o["tags"], kind)


def check_slug_references(tc, d):
    """Every reference, run through the collection's slug rule, hits an emitted slug."""
    slugs = {
        kind: {o["slug"] for o in d[kind]}
        for kind in ("sites", "rirs", "manufacturers", "device_types", "device_roles", "cluster_types")
    }
    for kind, ss in slugs.items():
        for s in ss:
            tc.assertEqual(k.slugify(s), s, f"{kind} slug {s} is not in slug form")
    names = {kind: {o["name"] for o in d[kind]} for kind in ("clusters",)}
    refs = []
    refs += [("sites", o["site"]) for o in d["prefixes"] + d["vlans"] + d["clusters"]]
    refs += [("sites", o["vlan"]["site"]) for o in d["prefixes"] if o["vlan"]]
    refs += [("rirs", o["rir"]) for o in d["aggregates"]]
    refs += [("manufacturers", o["manufacturer"]) for o in d["device_types"]]
    refs += [("cluster_types", o["cluster_type"]) for o in d["clusters"]]
    refs += [("sites", o["site"]) for o in d["devices"]]
    refs += [("device_roles", o["role"]) for o in d["devices"]]
    refs += [("device_types", o["device_type"]) for o in d["devices"]]
    for kind, ref in refs:
        tc.assertIn(k.slugify(ref), slugs[kind], f"{kind}: {ref}")
        tc.assertEqual(k.slugify(ref), ref, f"{kind}: {ref} is not a slug")
    tc.assertIn("pve", names["clusters"])


class Fixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = t.render(HERE / "fixture")

    def by(self, kind, key, val):
        return next(x for x in self.d[kind] if x[key] == val)

    def test_site_status(self):
        self.assertEqual(self.by("sites", "slug", "one")["status"], "active")
        self.assertEqual(self.by("sites", "slug", "apartment")["status"], "active")
        self.assertEqual(self.by("sites", "slug", "spare")["status"], "planned")

    def test_prefixes(self):
        p = {x["prefix"]: x for x in self.d["prefixes"]}
        self.assertEqual(p["10.0.0.0/14"]["status"], "container")
        self.assertEqual(p["2001:db8::/48"]["status"], "container")
        self.assertEqual(p["10.0.0.0/16"]["vlan"]["vid"], 10)
        self.assertEqual(p["10.0.2.0/24"]["vlan"]["name"], "lan")
        self.assertIn("2001:db8:0:10::/64", p)

    def test_router_outside_vlan_skipped(self):
        gws = [x["address"] for x in self.d["ip_addresses"] if "gateway" in x["tags"]]
        self.assertNotIn("10.9.0.254/16", gws)
        self.assertIn("10.0.0.254/16", gws)

    def test_dhcp_and_gateway(self):
        r = self.d["ip_ranges"][0]
        self.assertEqual(r["start_address"], "10.0.1.1/16")
        self.assertIn("dhcp", r["tags"])
        gw = self.by("ip_addresses", "address", "10.0.0.254/16")
        self.assertIn("gateway", gw["tags"])
        self.assertIsNone(gw["role"])

    def test_device(self):
        dev = self.by("devices", "name", "web1")
        self.assertEqual(dev["role"], "web")
        self.assertEqual(dev["status"], "active")
        ips = {x["address"]: x for x in self.d["ip_addresses"]}
        self.assertEqual(ips["10.0.2.1/16"]["dns_name"], "web1.example.org")
        self.assertEqual(
            ips["10.0.2.1/16"]["interface"], {"name": "eth0", "device": "web1"}
        )
        self.assertIn("10.0.2.2/16", ips)
        self.assertIn("10.1.0.5/16", ips)  # the IoT VLAN's prefix length
        self.assertIn(
            {"kind": "device", "name": "web1", "address": "10.0.2.1/16"},
            self.d["primary_ips"],
        )

    def test_offline_and_unmanaged(self):
        self.assertEqual(self.by("devices", "name", "old")["status"], "offline")
        self.assertEqual(self.by("devices", "name", "old")["role"], "down")
        self.assertEqual(self.by("devices", "name", "thing")["role"], "unmanaged")

    def test_slug_references(self):
        check_slug_references(self, self.d)

    def test_vm_left_to_terraform(self):
        # The proxmox stack registers VMs (#2917): the sync emits no VM, no
        # interface, IP or primary IP for it, only its role and the cluster.
        self.assertNotIn("virtual_machines", self.d)
        self.assertNotIn("vm_interfaces", self.d)
        self.assertNotIn("vm1", [x["name"] for x in self.d["devices"]])
        self.assertNotIn("10.0.2.20/16", [x["address"] for x in self.d["ip_addresses"]])
        self.assertNotIn("vm1", [p["name"] for p in self.d["primary_ips"]])
        self.assertIn("guests", {r["slug"] for r in self.d["device_roles"]})
        self.assertEqual(self.by("clusters", "name", "pve")["cluster_type"], "proxmox")

    def test_mini_nodes_left_to_terraform(self):
        # The clusters/mini stack registers mini's nodes (the mini-nodes
        # subnet): no device, interface, IP or primary IP for them, but their
        # role and the generic device type stay. node1's group k8snodes has
        # no other host, so the role is there because of node1.
        self.assertNotIn("node1", [x["name"] for x in self.d["devices"]])
        self.assertNotIn("node1", [x["device"] for x in self.d["interfaces"]])
        self.assertNotIn("10.0.2.31/16", [x["address"] for x in self.d["ip_addresses"]])
        self.assertNotIn("node1", [p["name"] for p in self.d["primary_ips"]])
        self.assertIn("k8snodes", {r["slug"] for r in self.d["device_roles"]})
        self.assertIn("generic", {x["slug"] for x in self.d["device_types"]})
        # Another unmanaged host is still synced.
        self.assertEqual(self.by("devices", "name", "thing")["role"], "unmanaged")

    def test_vip_and_skips(self):
        vip = self.by("ip_addresses", "address", "10.0.2.40/16")
        self.assertEqual(vip["role"], "VIP")
        self.assertIsNone(vip["interface"])
        names = [x["name"] for x in self.d["devices"]]
        self.assertNotIn("dns-vip", names)
        self.assertNotIn("noaddr", names)

    def test_everything_tagged(self):
        check_tagged(self, self.d)


class RealInventory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = t.render()

    def test_everything_tagged(self):
        check_tagged(self, self.d)

    def test_slug_references(self):
        check_slug_references(self, self.d)

    def test_house_management_gateway(self):
        gws = [x["address"] for x in self.d["ip_addresses"] if "gateway" in x["tags"]]
        self.assertIn("172.28.0.254/16", gws)
        self.assertEqual(len(gws), 8)

    def test_roles_keep_underscores(self):
        slugs = {r["slug"] for r in self.d["device_roles"]}
        self.assertIn("dns_apartment_pis", slugs)
        self.assertEqual(
            self.by_name("ns3.rtrox.io")["role"], "dns_apartment_pis"
        )

    def by_name(self, n):
        return next(x for x in self.d["devices"] if x["name"] == n)

    def test_no_mac_fields_or_values(self):
        text = json.dumps(self.d)
        self.assertNotIn("mac_address", text)
        self.assertFalse(MAC.search(text))

    def test_counts_and_uniqueness(self):
        d = self.d
        self.assertEqual(len(d["sites"]), 4)
        # The Proxmox VMs are the proxmox stack's: only their roles remain.
        self.assertNotIn("virtual_machines", d)
        names = {x["name"] for x in d["devices"]}
        for vm in ("runner.rtrox.io", "knot-primary.rtrox.io", "devvm.rtrox.io"):
            self.assertNotIn(vm, names)
        self.assertLessEqual(
            {"runners", "dns_primary", "devvms"}, {r["slug"] for r in d["device_roles"]}
        )
        # mini's nodes are the clusters/mini stack's: no device, IP or primary
        # IP; their role stays (the NAS has it too).
        for n in ("node01", "node02", "node03"):
            fqdn = f"{n}.mini.rtrox.io"
            self.assertNotIn(fqdn, names)
            self.assertNotIn(fqdn, [p["name"] for p in d["primary_ips"]])
            self.assertNotIn(fqdn, [x["dns_name"] for x in d["ip_addresses"]])
        self.assertIn("unmanaged", {r["slug"] for r in d["device_roles"]})
        for kind, key in (
            ("prefixes", "prefix"),
            ("ip_addresses", "address"),
            ("devices", "name"),
            ("vlans", None),
        ):
            ks = [(x["site"], x["vid"]) if key is None else x[key] for x in d[kind]]
            self.assertEqual(len(ks), len(set(ks)), kind)
        self.assertEqual(len(d["devices"]), len(d["interfaces"]))
        self.assertEqual(len(d["primary_ips"]), len(d["devices"]))
        self.assertEqual({p["kind"] for p in d["primary_ips"]}, {"device"})

    def test_known_hosts(self):
        devs = {x["name"]: x for x in self.d["devices"]}
        self.assertEqual(devs["avahi.rtrox.io"]["status"], "offline")
        self.assertEqual(devs["nas.rtrox.io"]["role"], "unmanaged")
        self.assertEqual(devs["ns1.rtrox.io"]["role"], "dns")
        self.assertIn("172.21.1.13/16", [x["address"] for x in self.d["ip_addresses"]])
        vips = [x["address"] for x in self.d["ip_addresses"] if x["role"] == "VIP"]
        self.assertEqual(len(vips), 2)


class LoadBalancerPool(unittest.TestCase):
    def test_pool_prefix_rendered_bare(self):
        # The sync creates the bare prefix; its role, moves_to and reserved
        # addresses are seed_inventory.py's (#2920).
        d = t.render()
        pool = next(x for x in d["prefixes"] if x["prefix"] == "172.19.32.0/24")
        self.assertIsNone(pool["vlan"])
        self.assertEqual(pool["site"], "apartment")
        self.assertNotIn("role", pool)
        self.assertNotIn("172.19.32.1/24", [x["address"] for x in d["ip_addresses"]])


class Keys(unittest.TestCase):
    def test_tags_and_device_types_keyed_by_slug(self):
        self.assertEqual(
            k.desired_key("tags", {"name": "Gateway", "slug": "gateway"}), "gateway"
        )
        self.assertEqual(k.existing_key("tags", {"name": "Other", "slug": "gateway"}), "gateway")
        self.assertEqual(
            k.desired_key("device_types", {"slug": "generic", "manufacturer": "generic"}),
            k.existing_key(
                "device_types", {"slug": "generic", "manufacturer": {"slug": "acme"}}
            ),
        )

    def test_truncated_listing_raises(self):
        for body in (
            {"count": 3, "next": None, "results": [{}, {}]},
            {"count": 2, "next": "http://x/?offset=2", "results": [{}, {}]},
        ):
            with self.assertRaises(k.TruncatedListing):
                k.check_page("devices", body)
            with self.assertRaises(k.TruncatedListing):
                k.missing(
                    {kind: [] for kind in k.ENDPOINTS} | {"primary_ips": []},
                    [{"kind": "devices", "objects": k.check_page("devices", body)}],
                )
        self.assertEqual(
            k.check_page("devices", {"count": 1, "next": None, "results": [{"a": 1}]}),
            [{"a": 1}],
        )

    def test_filter_wrapper_rejects_truncated(self):
        sys.path.insert(0, str(HERE.parent / "filter_plugins"))
        import netbox_sync as f

        with self.assertRaises(k.TruncatedListing):
            f.nb_report(
                {kind: [] for kind in k.ENDPOINTS},
                [{"item": {"kind": "sites"}, "json": {"count": 2, "next": None, "results": [{}]}}],
                "inventory-sync",
            )

    def test_names_lists_keys(self):
        m = {kind: [] for kind in k.ENDPOINTS}
        m["sites"] = [{"slug": "x"}]
        self.assertEqual(k.names({}, m), ["sites x"])

    def test_missing_creates_only_what_is_absent(self):
        want = {kind: [] for kind in k.ENDPOINTS}
        want["primary_ips"] = [
            {"kind": "device", "name": "a", "address": "10.0.0.1/24"},
            {"kind": "device", "name": "b", "address": "10.0.0.2/24"},
        ]
        want["devices"] = [{"name": "a"}, {"name": "b"}]
        want["sites"] = [{"slug": "x"}, {"slug": "y"}]
        found = [
            {"kind": "devices", "objects": [{"name": "b"}]},
            {"kind": "sites", "objects": [{"slug": "x"}]},
        ]
        m = k.missing(want, found)
        self.assertEqual(m["devices"], [{"name": "a"}])
        self.assertEqual(m["sites"], [{"slug": "y"}])
        # An existing device keeps its primary IP; only the new one gets one.
        self.assertEqual([p["name"] for p in m["primary_ips"]], ["a"])

    def test_primary_ip_fills_only_empty_synced(self):
        want = {kind: [] for kind in k.ENDPOINTS}
        want["devices"] = [{"name": n} for n in ("tagged-empty", "tagged-set", "hand-empty")]
        want["primary_ips"] = [
            {"kind": "device", "name": n, "address": "10.0.0.%d/24" % i}
            for i, n in enumerate(("tagged-empty", "tagged-set", "hand-empty"), 1)
        ]
        tag = [{"slug": k.SYNC_TAG, "name": k.SYNC_TAG}]
        found = [
            {
                "kind": "devices",
                "objects": [
                    {"name": "tagged-empty", "tags": tag, "primary_ip4": None},
                    {"name": "tagged-set", "tags": tag, "primary_ip4": {"id": 7}},
                    {"name": "hand-empty", "tags": [], "primary_ip4": None},
                ],
            }
        ]
        m = k.missing(want, found)
        self.assertEqual(m["devices"], [])
        # Only the synced device with no primary IP gets one; a set primary IP
        # and a hand-made device are never touched.
        self.assertEqual([p["name"] for p in m["primary_ips"]], ["tagged-empty"])

    def test_never_vms(self):
        # VMs are the proxmox stack's (#2917): the sync neither lists nor
        # creates them, and never sets a VM's primary IP.
        self.assertNotIn("virtual_machines", k.ENDPOINTS)
        self.assertNotIn("vm_interfaces", k.ENDPOINTS)
        want = {kind: [] for kind in k.ENDPOINTS}
        want["primary_ips"] = [{"kind": "virtual_machine", "name": "vm", "address": "10.0.0.1/24"}]
        self.assertEqual(k.missing(want, [])["primary_ips"], [])

    def test_report_names_only(self):
        want = {kind: [] for kind in k.ENDPOINTS}
        want["devices"] = [{"name": "a", "status": "active", "description": "d"}]
        found = [
            {
                "kind": "devices",
                "objects": [
                    {
                        "name": "a",
                        "status": {"value": "offline"},
                        "description": "d",
                        "tags": [{"slug": "inventory-sync"}],
                    },
                    {"name": "gone", "tags": [{"slug": "inventory-sync"}]},
                    {"name": "hand-made", "tags": []},
                ],
            }
        ]
        lines = k.report(want, found, "inventory-sync")
        self.assertEqual(
            sorted(lines),
            [
                "devices a: status differs from the YAML",
                "devices gone: tagged inventory-sync but no longer in the YAML",
            ],
        )


if __name__ == "__main__":
    unittest.main()
