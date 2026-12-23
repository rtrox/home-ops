"""Tests for inventory_parity.py: a small inventory against a fake NetBox. No network."""

import copy
import pathlib
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import inventory_fixture as fx  # noqa: E402

p = fx.load("inventory_parity")
MAC = re.compile(r"\b[0-9a-f]{2}([:-])[0-9a-f]{2}(\1[0-9a-f]{2}){4}\b", re.I)


def run(data):
    return p.compare(p.yaml_model(fx.SITES, fx.HOSTS), p.index(data))


def fields(diffs):
    return sorted((d.field, d.obj) for d in diffs)


def ip_of(data, address):
    return next(a for a in data["ip_addresses"] if a["address"] == address)


class Model(unittest.TestCase):
    def setUp(self):
        self.m = p.yaml_model(fx.SITES, fx.HOSTS)

    def test_hosts_and_vips(self):
        names = {h["name"] for h in self.m["hosts"]}
        self.assertEqual(names, {"ns1", "vm1", "nas", "node1"})
        self.assertEqual([v["name"] for v in self.m["vips"]], ["dns-vip"])
        self.assertEqual(self.m["vips"][0]["address"], "10.0.99.10/16")

    def test_nas_fields(self):
        nas = next(h for h in self.m["hosts"] if h["name"] == "nas")
        self.assertEqual(nas["address"], "10.0.1.12/16")
        self.assertEqual(nas["bmc_address"], "10.2.1.12/16")
        self.assertEqual(nas["app_address"], "10.0.1.13/16")
        self.assertEqual(nas["subnet"], "10.0.1.0/24")
        self.assertEqual(nas["role"], "unmanaged")
        self.assertFalse(nas["ansible_managed"])
        # moves_to is per address: the primary, the app alias and the BMC.
        self.assertEqual(nas["moves_to"], {"10.0.1.12": "10.5.1.12", "10.0.1.13": "10.5.1.13", "10.2.1.12": "10.5.2.12"})

    def test_roles_status_and_managed(self):
        h = {x["name"]: x for x in self.m["hosts"]}
        self.assertEqual(h["ns1"]["role"], "dns")
        self.assertEqual(h["ns1"]["status"], "active")
        self.assertTrue(h["ns1"]["ansible_managed"])
        self.assertEqual(h["vm1"]["role"], "guests")

    def test_groups_are_transitive(self):
        h = {x["name"]: x for x in self.m["hosts"]}
        self.assertEqual(h["vm1"]["groups"], ["guests", "vms"])
        self.assertEqual(h["nas"]["groups"], ["unmanaged"])
        self.assertEqual(h["nas"]["subnet_name"], "servers")
        self.assertIsNone(h["ns1"]["subnet_name"])

    def test_sites(self):
        self.assertEqual(self.m["supernet"], "10.0.0.0/8")
        s = {x["slug"]: x for x in self.m["sites"]}
        self.assertEqual(s["house"]["status"], "active")
        self.assertEqual(s["house"]["he_prefix"], "2001:db8::/48")
        self.assertIn("2001:db8:0:100::/64", [v["cidr"] for v in self.m["vlan_prefixes"]])

    def test_vlans_and_pool(self):
        v = {(x["site"], x["name"]): x for x in self.m["vlans"]}
        self.assertEqual(v[("one", "lan")]["dns_servers"], ["10.0.99.10", "10.0.99.3"])
        self.assertEqual(v[("one", "lan")]["lease_time"], 86400)
        self.assertIsNone(v[("one", "iot")]["dns_servers"])
        self.assertIsNone(v[("one", "management")]["router"])
        pool = self.m["pools"][0]
        self.assertEqual(pool["reserved"][0], {"name": "envoy-internal", "address": "10.9.32.1/24", "moves_to": "10.5.32.1"})
        self.assertIsNone(pool["reserved"][1]["moves_to"])

    def test_real_inventory_loads(self):
        m = p.load_yaml_model()
        self.assertTrue(any(s["kea_reservations"] for s in m["subnets"]))
        self.assertEqual(len(m["vips"]), 2)
        self.assertTrue(m["pools"])


class Compare(unittest.TestCase):
    def test_matching_netbox_has_no_differences(self):
        self.assertEqual(run(fx.netbox()), [])

    def test_unseeded_fails_only_on_seed_fields(self):
        got = {d.field for d in run(fx.netbox(seeded=False))}
        self.assertEqual(got, {"subnet.name", "subnet.purpose", "subnet.kea_reservations", "vlan.dhcp_router",
                               "vlan.dhcp_dns_servers", "vlan.dhcp_lease_time", "pool.role", "pool.reserved",
                               "moves_to", "host.subnet_name"})

    def test_subnet_name(self):
        d = fx.netbox()
        d["prefixes"][3]["custom_fields"]["subnet_name"] = "mini-nodes"  # 10.0.31.0/24 is `nodes`
        d["prefixes"][1]["custom_fields"]["subnet_name"] = "lan"  # a VLAN prefix, no subnet
        self.assertEqual(
            fields(run(d)),
            [("host.subnet_name", "node1"), ("host.subnet_name", "ns1"), ("subnet.name", "10.0.0.0/16"),
             ("subnet.name", "one/lan/nodes")],
        )

    def test_groups(self):
        d = fx.netbox()
        d["vms"][0]["cluster"] = {"name": "other"}
        d["devices"][0]["status"] = {"value": "offline"}
        got = run(d)
        self.assertEqual(fields(got), [("host.groups", "ns1"), ("host.groups", "vm1"), ("host.status", "ns1")])
        ns1 = next(x for x in got if x.field == "host.groups" and x.obj == "ns1")
        self.assertEqual((ns1.want, ns1.have), (["dns", "pis"], ["offline"]))

    def test_netbox_groups_rules(self):
        dev = {"tags": [{"slug": "ansible-managed"}], "status": {"value": "active"}, "role": {"slug": "dns"}}
        self.assertEqual(p.netbox_groups("device", dev), ["dns", "pis"])
        self.assertEqual(p.netbox_groups("device", {**dev, "tags": []}), ["unmanaged"])
        self.assertEqual(p.netbox_groups("device", {**dev, "status": {"value": "planned"}}), ["offline"])
        vm = {**dev, "role": {"slug": "runners"}, "cluster": {"name": "pve"}}
        self.assertEqual(p.netbox_groups("vm", vm), ["runners", "vms"])

    def test_sites_and_supernet(self):
        d = fx.netbox()
        d["aggregates"] = []
        d["sites"][1]["name"] = "Home"
        d["prefixes"] = [x for x in d["prefixes"] if x["prefix"] not in ("2001:db8::/48", "2001:db8:0:100::/64")]
        self.assertEqual(
            fields(run(d)),
            [("site.he_prefix", "house"), ("site.name", "house"), ("site.supernet", "supernet"),
             ("vlan.cidr", "house/trusted")],
        )

    def test_site_block_must_be_a_container(self):
        d = fx.netbox()
        d["prefixes"][0]["status"] = {"value": "active"}
        self.assertIn(("site.block_status", "one"), fields(run(d)))

    def test_kea_flag_on_another_prefix(self):
        d = fx.netbox()
        d["prefixes"][1]["custom_fields"]["kea_reservations"] = True
        self.assertEqual(fields(run(d)), [("subnet.kea_reservations", "10.0.0.0/16")])

    def test_missing_subnet(self):
        d = fx.netbox()
        d["prefixes"] = [x for x in d["prefixes"] if x["prefix"] != "10.0.31.0/24"]
        got = fields(run(d))
        self.assertIn(("subnet.cidr", "one/lan/nodes"), got)
        # node1's most specific prefix is now the VLAN's.
        self.assertIn(("host.subnet", "node1"), got)

    def test_subnet_on_wrong_vlan(self):
        d = fx.netbox()
        d["prefixes"][2]["vlan"] = {"id": 2}
        self.assertIn(("subnet.vlan", "one/lan/servers"), fields(run(d)))

    def test_vlan_fields(self):
        d = fx.netbox()
        lan = d["vlans"][0]
        lan["vid"] = 101
        lan["description"] = "other"
        lan["custom_fields"].update(dhcp_router="10.0.254.2", dhcp_dns_servers=["10.0.99.3"], dhcp_lease_time=3600)
        self.assertEqual(
            fields(run(d)),
            [("vlan.dhcp_dns_servers", "one/lan"), ("vlan.dhcp_lease_time", "one/lan"),
             ("vlan.dhcp_router", "one/lan"), ("vlan.purpose", "one/lan"), ("vlan.vid", "one/lan")],
        )

    def test_types_are_strict(self):
        # A JSON string or a numeric string is not what readers get typed.
        d = fx.netbox()
        d["vlans"][0]["custom_fields"]["dhcp_dns_servers"] = '["10.0.99.10", "10.0.99.3"]'
        d["vlans"][0]["custom_fields"]["dhcp_lease_time"] = "86400"
        self.assertEqual(fields(run(d)), [("vlan.dhcp_dns_servers", "one/lan"), ("vlan.dhcp_lease_time", "one/lan")])

    def test_dhcp_range(self):
        d = fx.netbox()
        d["ip_ranges"][0]["end_address"] = "10.0.251.254/16"
        self.assertEqual(fields(run(d)), [("vlan.dhcp_range", "one/lan")])
        d = fx.netbox()
        d["ip_ranges"][0]["end_address"] = "10.0.252.254/24"
        self.assertEqual(fields(run(d)), [("vlan.dhcp_range", "one/lan")])
        d["ip_ranges"] = []
        self.assertEqual(fields(run(d)), [("vlan.dhcp_range", "one/lan")])

    def test_host_address_dns_and_length(self):
        d = fx.netbox()
        a = ip_of(d, "10.0.99.3/16")
        a["address"] = "10.0.99.3/24"
        a["dns_name"] = "other.example.org"
        self.assertEqual(fields(run(d)), [("host.dns_name", "ns1"), ("host.prefix_length", "ns1")])

    def test_host_site_role_status_managed_description(self):
        d = fx.netbox()
        ns1 = d["devices"][0]
        ns1["site"] = {"slug": "house"}
        ns1["role"] = {"slug": "other"}
        ns1["status"] = {"value": "planned"}
        ns1["tags"] = []
        ns1["description"] = ""
        self.assertEqual(
            fields(run(d)),
            [("host.ansible_managed", "ns1"), ("host.description", "ns1"), ("host.groups", "ns1"), ("host.role", "ns1"),
             ("host.site", "ns1"), ("host.status", "ns1")],
        )

    def test_host_vlan_from_prefix_tree(self):
        d = fx.netbox()
        d["prefixes"][1]["vlan"] = {"id": 2}  # 10.0.0.0/16 now linked to iot
        got = fields(run(d))
        self.assertIn(("host.vlan", "ns1"), got)
        self.assertIn(("vlan.cidr_vlan", "one/lan"), got)

    def test_bmc_is_the_oob_ip(self):
        d = fx.netbox()
        d["devices"][1]["oob_ip"] = None
        got = fields(run(d))
        self.assertIn(("host.bmc_address", "nas"), got)
        # The BMC's IP is then an IP the YAML doesn't account for.
        self.assertIn(("host.extra_addresses", "nas (not in the YAML)"), got)

    def test_missing_extra_and_app_address(self):
        d = fx.netbox()
        d["ip_addresses"] = [a for a in d["ip_addresses"] if a["address"] not in ("10.1.99.3/16", "10.0.1.13/16")]
        got = fields(run(d))
        self.assertIn(("host.extra_addresses", "ns1 iot"), got)
        self.assertIn(("host.app_address", "nas"), got)
        self.assertIn(("moves_to", "ip 10.0.1.13"), got)

    def test_extra_on_another_interface(self):
        d = fx.netbox()
        ip_of(d, "10.1.99.3/16")["assigned_object_id"] = 9
        self.assertEqual(fields(run(d)), [("host.extra_addresses_interface", "ns1 iot")])

    def test_unexpected_ip_on_host(self):
        d = fx.netbox()
        d["ip_addresses"].append(fx._ip(200, "10.0.99.33/16", "ns1"))
        self.assertEqual(fields(run(d)), [("host.extra_addresses", "ns1 (not in the YAML)")])

    def test_missing_host(self):
        d = fx.netbox()
        d["vms"] = []
        self.assertEqual(fields(run(d)), [("host.exists", "vm1")])

    def test_vip(self):
        d = fx.netbox()
        v = ip_of(d, "10.0.99.10/16")
        v["role"] = None
        v["dns_name"] = "vip.example.org"
        self.assertEqual(fields(run(d)), [("vip.dns_name", "dns-vip"), ("vip.role", "dns-vip")])

    def test_pool(self):
        d = fx.netbox()
        pool = next(x for x in d["prefixes"] if x["prefix"] == "10.9.32.0/24")
        pool["role"] = None
        r = ip_of(d, "10.9.32.1/24")
        r["status"] = {"value": "active"}
        r["description"] = "x"
        d["ip_addresses"].append(fx._ip(201, "10.9.32.7/24", status="reserved"))
        self.assertEqual(
            fields(run(d)),
            [("pool.reserved", "one/mini/10.9.32.7"), ("pool.reserved_description", "one/mini/envoy-internal"),
             ("pool.reserved_status", "one/mini/envoy-internal"), ("pool.role", "one/mini")],
        )

    def test_moves_to_anywhere(self):
        d = fx.netbox()
        ip_of(d, "10.0.1.12/16")["custom_fields"]["moves_to"] = "10.5.1.99"
        d["devices"][0]["custom_fields"]["moves_to"] = "10.5.99.3"
        d["prefixes"][0]["custom_fields"]["moves_to"] = "10.4.0.0/14"
        self.assertEqual(
            fields(run(d)),
            [("moves_to", "device ns1"), ("moves_to", "ip 10.0.1.12"), ("moves_to", "prefix 10.0.0.0/14")],
        )

    def test_moves_to_vlan(self):
        d = fx.netbox()
        d["prefixes"] = [x for x in d["prefixes"] if x["prefix"] != "10.5.0.0/16"]
        got = fields(run(d))
        self.assertIn(("host.moves_to_vlan", "nas"), got)
        self.assertIn(("host.moves_to_vlan", "node1"), got)

    def test_truncated_listing_refused(self):
        class NB(p.NetBox):
            def request(self, method, path, body=None):
                return {"count": 2, "next": "x", "results": [{}]}

        with self.assertRaises(SystemExit):
            NB("https://example.invalid", "t").list("ipam/prefixes/")

    def test_expect_and_summary(self):
        d = fx.netbox()
        d["devices"][0]["role"] = {"slug": "other"}
        diffs = run(d)
        counted, expected, counts = p.summarize(diffs, {"ns1:host.role", "ns1:host.groups"})
        self.assertEqual((counted, len(expected)), ([], 2))
        counted, _, counts = p.summarize(diffs, set())
        self.assertEqual(dict(counts), {"host.groups": 1, "host.role": 1})

    def test_expect_with_value(self):
        d = fx.netbox()
        d["devices"][0]["role"] = {"slug": "other"}
        diffs = [x for x in run(d) if x.field == "host.role"]
        counted, expected, _ = p.summarize(diffs, p.parse_expect(["ns1:host.role=other"]))
        self.assertEqual((counted, len(expected)), ([], 1))
        # Any other NetBox value is counted.
        counted, expected, _ = p.summarize(diffs, p.parse_expect(["ns1:host.role=truenas"]))
        self.assertEqual((len(counted), expected), (1, []))
        self.assertEqual(p.parse_expect(["a:b=[x, y]", "c:d"]), {"a:b": "[x, y]", "c:d": None})

    def test_out_of_scope_listed(self):
        text = " ".join(p.OUT_OF_SCOPE)
        for key in ("clusters", "firewall", "permanent"):
            self.assertIn(key, text)

    def test_lines_have_no_mac(self):
        d = fx.netbox(seeded=False)
        d["devices"][0]["description"] = "aa:bb:cc:dd:ee:ff"
        for diff in run(d):
            self.assertFalse(MAC.search(diff.line()), diff.field)
        self.assertNotIn("dcim/interfaces/", p.LISTINGS.values())


if __name__ == "__main__":
    unittest.main()


class NetboxYamlTies(unittest.TestCase):
    """PI_ROLES and VM_CLUSTER are copies of inventory/netbox.yaml's group rules."""

    TEXT = (pathlib.Path(__file__).resolve().parents[3] / "inventory" / "netbox.yaml").read_text()

    def _rule(self, group):
        m = re.search(rf"^  {group}: (.+)$", self.TEXT, re.M)
        self.assertIsNotNone(m, f"no `{group}` group rule in netbox.yaml")
        return m.group(1)

    def test_pi_roles(self):
        m = re.search(r"role\.slug in \[([^\]]*)\]", self._rule("pis"))
        self.assertIsNotNone(m)
        self.assertEqual(set(re.findall(r"'([^']+)'", m.group(1))), p.PI_ROLES)

    def test_vm_cluster(self):
        m = re.search(r"cluster\.name \| default\(''\)\) == '([^']+)'", self._rule("vms"))
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), p.VM_CLUSTER)
