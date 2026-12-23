"""Tests for seed_inventory.py against a fake NetBox. No network."""

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import inventory_fixture as fx  # noqa: E402

p = fx.load("inventory_parity")
s = fx.load("seed_inventory")
MAC = re.compile(r"\b[0-9a-f]{2}([:-])[0-9a-f]{2}(\1[0-9a-f]{2}){4}\b", re.I)
MODEL = p.yaml_model(fx.SITES, fx.HOSTS)


def plan(data):
    return s.plan(MODEL, p.index(data))


def lines(changes):
    return [line for c in changes for line in c.lines()]


def ip_of(data, address):
    return next(a for a in data["ip_addresses"] if a["address"] == address)


class Seed(unittest.TestCase):
    def test_seeded_netbox_plans_nothing(self):
        self.assertEqual(plan(fx.netbox()), ([], []))

    def test_seed_then_parity_then_idempotent(self):
        nb = fx.FakeNetBox(fx.netbox(seeded=False))
        changes, reports = plan(nb.data)
        self.assertEqual(reports, [])
        self.assertTrue(changes)
        s.apply(nb, changes, out=lambda _: None)
        self.assertEqual(p.compare(MODEL, p.index(nb.data)), [])
        self.assertEqual(plan(nb.data), ([], []))

    def test_mapping(self):
        changes, _ = plan(fx.netbox(seeded=False))
        got = lines(changes)
        self.assertIn("prefix 10.1.13.0/24 (one/iot/streaming): kea_reservations False -> True", got)
        self.assertIn("prefix 10.0.1.0/24 (one/lan/servers): purpose - -> Servers", got)
        self.assertIn("vlan one/lan: dhcp_dns_servers - -> [10.0.99.10, 10.0.99.3]", got)
        self.assertIn("vlan one/lan: dhcp_lease_time - -> 86400", got)
        self.assertIn("vlan house/trusted: dhcp_router - -> 10.5.0.254", got)
        self.assertIn("prefix 10.9.32.0/24 (pool one/mini): role - -> loadbalancer", got)
        self.assertIn("prefix 10.9.32.0/24 (pool one/mini): moves_to - -> 10.5.32.0/24", got)
        self.assertIn("create ip 10.9.32.1/24 (mini reserved envoy-internal): status=reserved, "
                      "description=envoy-internal, moves_to=10.5.32.1", got)
        self.assertIn("ip 10.2.1.12/16 (nas): moves_to - -> 10.5.2.12", got)
        self.assertIn("ip 10.0.31.1/16 (node1): moves_to - -> 10.5.31.1", got)
        # VLAN prefixes and the VLAN tree's descriptions are never touched.
        self.assertFalse([c for c in changes if "description" in c.body and c.path.startswith("ipam/prefixes/")])
        posts = [c for c in changes if c.method == "POST"]
        self.assertEqual(sorted(c.body["address"] for c in posts), ["10.9.32.1/24", "10.9.32.200/24"])

    def test_pool_role_by_slug(self):
        changes, _ = plan(fx.netbox(seeded=False))
        pool = next(c for c in changes if c.path == "ipam/prefixes/18/")
        self.assertEqual(pool.body, {"role": {"slug": "loadbalancer"}, "custom_fields": {"moves_to": "10.5.32.0/24"}})

    def test_patch_sends_only_changed_custom_fields(self):
        d = fx.netbox()
        d["prefixes"][2]["custom_fields"]["purpose"] = None
        changes, _ = plan(d)
        self.assertEqual([(c.method, c.path, c.body) for c in changes],
                         [("PATCH", "ipam/prefixes/12/", {"custom_fields": {"purpose": "Servers"}})])

    def test_description_only_where_empty(self):
        d = fx.netbox()
        d["devices"][1]["description"] = ""
        d["devices"][0]["description"] = "Hand-written"
        changes, reports = plan(d)
        self.assertEqual([(c.path, c.body) for c in changes], [("dcim/devices/2/", {"description": "NAS"})])
        self.assertTrue(any("ns1" in r and "never overwritten" in r for r in reports))

    def test_terraform_description_reported(self):
        d = fx.netbox()
        d["devices"][2]["description"] = ""
        changes, reports = plan(d)
        self.assertEqual(changes, [])
        self.assertTrue(any("node1" in r and "managed-by-terraform" in r for r in reports))

    def test_terraform_vm_ip_custom_fields_reported(self):
        model = p.yaml_model(fx.SITES, fx.HOSTS)
        vm = next(h for h in model["hosts"] if h["name"] == "vm1")
        vm["moves_to"] = {"10.0.1.30": "10.5.1.30"}
        changes, reports = s.plan(model, p.index(fx.netbox()))
        self.assertEqual(changes, [])
        self.assertTrue(any("10.0.1.30" in r and "sets custom fields" in r for r in reports))

    def test_terraform_device_ip_custom_fields_written(self):
        # clusters/mini ignores custom_fields on its nodes' IPs.
        d = fx.netbox()
        ip_of(d, "10.0.31.1/16")["custom_fields"]["moves_to"] = None
        changes, reports = plan(d)
        self.assertEqual(reports, [])
        self.assertEqual([(c.path, c.body) for c in changes],
                         [("ipam/ip-addresses/107/", {"custom_fields": {"moves_to": "10.5.31.1"}})])

    def test_extra_address_created_on_primary_interface(self):
        d = fx.netbox()
        d["ip_addresses"] = [a for a in d["ip_addresses"] if a["address"] != "10.1.99.3/16"]
        changes, reports = plan(d)
        self.assertEqual(reports, [])
        (c,) = changes
        self.assertEqual(c.method, "POST")
        self.assertEqual(c.body["address"], "10.1.99.3/16")
        self.assertEqual((c.body["assigned_object_type"], c.body["assigned_object_id"]), ("dcim.interface", 1))
        self.assertEqual(c.body["tags"], [{"slug": "inventory-sync"}])

    def test_extra_address_elsewhere_reported(self):
        d = fx.netbox()
        a = ip_of(d, "10.1.99.3/16")
        a["assigned_object"] = {"id": 9, "name": "eth0", "device": {"name": "other"}}
        changes, reports = plan(d)
        self.assertEqual(changes, [])
        self.assertTrue(any("10.1.99.3" in r and "already in NetBox on other" in r for r in reports))

    def test_missing_prefix_and_vlan_reported(self):
        d = fx.netbox()
        d["prefixes"] = [x for x in d["prefixes"] if x["prefix"] not in ("10.0.31.0/24", "10.9.32.0/24")]
        d["vlans"] = [v for v in d["vlans"] if v["name"] != "iot"]
        changes, reports = plan(d)
        self.assertEqual(changes, [])
        self.assertEqual(len([r for r in reports if "task netbox:sync" in r]), 3)

    def test_reserved_ip_existing_is_patched(self):
        d = fx.netbox()
        r = ip_of(d, "10.9.32.1/24")
        r["status"] = {"value": "active"}
        r["description"] = ""
        r["custom_fields"]["moves_to"] = None
        changes, _ = plan(d)
        self.assertEqual([(c.method, c.path, c.body) for c in changes],
                         [("PATCH", "ipam/ip-addresses/109/",
                           {"status": "reserved", "description": "envoy-internal",
                            "custom_fields": {"moves_to": "10.5.32.1"}})])

    def test_reserved_ip_assigned_reported(self):
        d = fx.netbox()
        r = ip_of(d, "10.9.32.1/24")
        r["assigned_object"] = {"id": 9, "name": "eth0", "device": {"name": "other"}}
        r["status"] = {"value": "active"}
        changes, reports = plan(d)
        self.assertEqual(changes, [])
        self.assertTrue(any("10.9.32.1" in r and "assigned to other" in r for r in reports))

    def test_vid_mismatch_reported(self):
        d = fx.netbox(seeded=False)
        d["vlans"][0]["vid"] = 101
        changes, reports = plan(d)
        self.assertTrue(any("vlan one/lan" in r and "vid" in r for r in reports))
        self.assertFalse([c for c in changes if c.path == "ipam/vlans/1/"])

    def test_output_has_no_mac(self):
        d = fx.netbox(seeded=False)
        d["devices"][1]["description"] = ""
        changes, reports = plan(d)
        for line in lines(changes) + reports:
            self.assertFalse(MAC.search(line), line)


if __name__ == "__main__":
    unittest.main()
