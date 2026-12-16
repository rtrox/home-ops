"""Tests for inventory_diff.py with made-up `ansible-inventory --list` outputs.
Standard library only; no host or NetBox is touched."""

import copy
import importlib.util
import io
import json
import pathlib
import tempfile
import unittest
import unittest.mock

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("inventory_diff", HERE.parent / "inventory_diff.py")
idiff = importlib.util.module_from_spec(spec)
spec.loader.exec_module(idiff)

# Shaped like `ansible-inventory --list` of hosts.yaml (group_vars merged in).
YAML_LIST = {
    "_meta": {
        "hostvars": {
            "ns3.rtrox.io": {
                "ansible_host": "172.21.99.3", "address": "172.21.99.3", "site": "apartment",
                "vlan": "trusted", "subnet": "network-services", "keepalived_state": "MASTER",
                "dns_name": "ns3.rtrox.io", "purpose": "DNS", "ansible_user": "rtrox",
            },
            "runner.rtrox.io": {
                "ansible_host": "172.21.1.30", "address": "172.21.1.30", "site": "apartment",
                "vlan": "trusted", "subnet": "servers", "dns_name": "runner.rtrox.io",
            },
            "node01.mini.rtrox.io": {
                "address": "172.21.31.1", "site": "apartment", "vlan": "trusted",
                "subnet": "mini-nodes", "dns_name": "node01.mini.rtrox.io",
            },
            "dns-vip-apartment": {"address": "172.21.99.10", "site": "apartment", "vlan": "trusted"},
        }
    },
    "all": {"children": ["ungrouped", "pis", "vms", "unmanaged"]},
    "pis": {"children": ["dns_apartment_pis"]},
    "dns_apartment_pis": {"hosts": ["ns3.rtrox.io"]},
    "vms": {"children": ["runners"]},
    "runners": {"hosts": ["runner.rtrox.io"]},
    "unmanaged": {"hosts": ["node01.mini.rtrox.io", "dns-vip-apartment"]},
}

# The same, as the NetBox plugin would list it (flat groups, netbox_* vars).
NETBOX_LIST = {
    "_meta": {
        "hostvars": {
            "ns3.rtrox.io": {
                "ansible_host": "172.21.99.3", "address": "172.21.99.3", "site": "apartment",
                "vlan": "trusted", "keepalived_state": "MASTER", "dns_name": "ns3.rtrox.io",
                "netbox_serial": "FAKE-SERIAL", "netbox_tags": ["ansible-managed"],
                "ansible_user": "rtrox",  # group_vars, loaded on both sides
            },
            "runner.rtrox.io": {
                "ansible_host": "172.21.1.30", "address": "172.21.1.30", "site": "apartment",
                "dns_name": "runner.rtrox.io",
            },
            "node01.mini.rtrox.io": {
                "ansible_host": "172.21.31.1", "address": "172.21.31.1", "site": "apartment",
                "subnet": "mini-nodes", "dns_name": "node01.mini.rtrox.io",
            },
        }
    },
    "all": {"children": ["ungrouped", "dns_apartment_pis", "pis", "runners", "vms", "unmanaged"]},
    "dns_apartment_pis": {"hosts": ["ns3.rtrox.io"]},
    "pis": {"hosts": ["ns3.rtrox.io"]},
    "runners": {"hosts": ["runner.rtrox.io"]},
    "vms": {"hosts": ["runner.rtrox.io"]},
    "unmanaged": {"hosts": ["node01.mini.rtrox.io"]},
}

VIPS = {"dns-vip-apartment"}


def run(a, b, expect=VIPS):
    return idiff.compare(idiff.Inventory(a), idiff.Inventory(b), expect_only_in_a=expect)


class InventoryTest(unittest.TestCase):
    def test_membership_is_transitive(self):
        inv = idiff.Inventory(YAML_LIST)
        self.assertEqual(inv.members["pis"], {"ns3.rtrox.io"})
        self.assertEqual(inv.members["vms"], {"runner.rtrox.io"})
        self.assertNotIn("all", inv.groups())
        self.assertEqual(inv.groups_of("ns3.rtrox.io"), {"pis", "dns_apartment_pis"})

    def test_hosts_without_vars_count(self):
        doc = {"_meta": {"hostvars": {}}, "all": {"children": ["g"]}, "g": {"hosts": ["bare"]}}
        self.assertEqual(idiff.Inventory(doc).hosts, {"bare"})

    def test_cyclic_children_terminate(self):
        doc = {"a": {"children": ["b"], "hosts": ["x"]}, "b": {"children": ["a"], "hosts": ["y"]}}
        self.assertEqual(idiff.Inventory(doc).members["a"], {"x", "y"})


class CompareTest(unittest.TestCase):
    def test_equivalent_inventories_have_no_diff(self):
        d = run(YAML_LIST, NETBOX_LIST)
        self.assertEqual(d["only_a"], [])
        self.assertEqual(d["only_b"], [])
        self.assertEqual(d["groups"], [])
        self.assertEqual(d["vars"], [])
        self.assertEqual(d["expected_only_a"], ["dns-vip-apartment"])

    def test_ignored_and_out_of_scope_vars(self):
        # purpose (ignored), netbox_* (ignored), the runner's vlan (not in
        # dns_apartment_pis), ns3's subnet (not mini-nodes) and node01's
        # ansible_host (unmanaged) are each on one side only.
        self.assertEqual(run(YAML_LIST, NETBOX_LIST)["vars"], [])

    def test_bmc_address_is_compared_with_the_oob_ip(self):
        a, b = copy.deepcopy(YAML_LIST), copy.deepcopy(NETBOX_LIST)
        a["_meta"]["hostvars"]["runner.rtrox.io"]["bmc_address"] = "172.20.1.12"
        b["_meta"]["hostvars"]["runner.rtrox.io"]["oob_address"] = "172.20.1.12/16"
        self.assertEqual(run(a, b)["vars"], [])
        b["_meta"]["hostvars"]["runner.rtrox.io"]["oob_address"] = "172.20.1.13/16"
        self.assertEqual([v["kind"] for v in run(a, b)["vars"]], ["differ"])
        del b["_meta"]["hostvars"]["runner.rtrox.io"]["oob_address"]
        self.assertEqual([v["kind"] for v in run(a, b)["vars"]], ["only_a"])

    def test_group_vars_missing_on_one_side_are_reported(self):
        # E.g. NetBox's listing loaded no inventory/group_vars.
        y = copy.deepcopy(YAML_LIST)
        y["_meta"]["hostvars"]["ns3.rtrox.io"]["blocky_upstream"] = "172.21.254.1"
        y["_meta"]["hostvars"]["runner.rtrox.io"]["ansible_user"] = "rtrox"
        d = run(y, NETBOX_LIST)["vars"]
        self.assertEqual(
            {(x["kind"], x["host"], x["var"]) for x in d},
            {
                ("only_a", "ns3.rtrox.io", "blocky_upstream"),
                ("only_a", "runner.rtrox.io", "ansible_user"),
            },
        )

    def test_unknown_var_only_in_netbox_is_reported(self):
        nb = copy.deepcopy(NETBOX_LIST)
        nb["_meta"]["hostvars"]["runner.rtrox.io"]["blocky_upstream"] = "1.1.1.1"
        d = run(YAML_LIST, nb)["vars"]
        self.assertEqual([(x["kind"], x["var"], x["b"]) for x in d], [("only_b", "blocky_upstream", "1.1.1.1")])

    def test_unsafe_markers_are_unwrapped(self):
        # ansible-inventory --list writes plugin strings as {"__ansible_unsafe": ...}.
        nb = copy.deepcopy(NETBOX_LIST)
        hv = nb["_meta"]["hostvars"]["ns3.rtrox.io"]
        hv["address"] = {"__ansible_unsafe": "172.21.99.3"}
        hv["keepalived_state"] = {"__ansible_unsafe": "MASTER"}
        self.assertEqual(run(YAML_LIST, nb)["vars"], [])
        self.assertEqual(
            idiff.unwrap([{"interface": {"__ansible_unsafe": "eth0"}, "vlan_id": 200}]),
            [{"interface": "eth0", "vlan_id": 200}],
        )

    def test_expected_group_diff(self):
        # Like avahi: offline in NetBox, so out of its role group and pis, and
        # in an `offline` group hosts.yaml doesn't have here.
        nb = copy.deepcopy(NETBOX_LIST)
        nb["pis"]["hosts"] = []
        nb["dns_apartment_pis"]["hosts"] = []
        nb["offline"] = {"hosts": ["ns3.rtrox.io"]}
        self.assertTrue(run(YAML_LIST, nb)["groups"])  # without the flag: reported
        d = idiff.compare(
            idiff.Inventory(YAML_LIST), idiff.Inventory(nb),
            expect_only_in_a=VIPS, expect_group_diff={"ns3.rtrox.io"},
        )
        self.assertEqual(d["groups"], [])
        self.assertEqual(
            {(e["group"], e["host"], e["in"]) for e in d["expected_groups"]},
            {("pis", "ns3.rtrox.io", "a"), ("dns_apartment_pis", "ns3.rtrox.io", "a"), ("offline", "ns3.rtrox.io", "b")},
        )
        buf = io.StringIO()
        self.assertFalse(idiff.report(d, "hosts.yaml", "netbox", out=buf))
        self.assertIn("Expected group difference (ignored): offline: ns3.rtrox.io only in netbox", buf.getvalue())

    def test_expected_group_diff_keeps_other_hosts_and_vars(self):
        nb = copy.deepcopy(NETBOX_LIST)
        nb["offline"] = {"hosts": ["ns3.rtrox.io", "runner.rtrox.io"]}
        nb["_meta"]["hostvars"]["ns3.rtrox.io"]["keepalived_state"] = "BACKUP"
        d = idiff.compare(
            idiff.Inventory(YAML_LIST), idiff.Inventory(nb),
            expect_only_in_a=VIPS, expect_group_diff={"ns3.rtrox.io"},
        )
        self.assertEqual([(g["group"], g["only_b"]) for g in d["groups"]], [("offline", ["runner.rtrox.io"])])
        self.assertEqual([(v["host"], v["var"]) for v in d["vars"]], [("ns3.rtrox.io", "keepalived_state")])

    def test_unexpected_vip_is_reported(self):
        d = run(YAML_LIST, NETBOX_LIST, expect=set())
        self.assertEqual(d["only_a"], ["dns-vip-apartment"])

    def test_host_only_in_netbox(self):
        nb = copy.deepcopy(NETBOX_LIST)
        nb["unmanaged"]["hosts"].append("printer")
        self.assertEqual(run(YAML_LIST, nb)["only_b"], ["printer"])

    def test_cloud_cluster_vm_only_in_netbox_is_expected(self):
        for cluster in ("digitalocean-sfo3", {"name": "digitalocean-sfo3"}):
            nb = copy.deepcopy(NETBOX_LIST)
            nb["_meta"]["hostvars"]["ztnet.rtrox.io"] = {
                "ansible_host": "203.0.113.9", "address": "203.0.113.9", "netbox_cluster": cluster,
            }
            nb["ztnet"] = {"hosts": ["ztnet.rtrox.io"]}
            nb["all"]["children"].append("ztnet")
            d = run(YAML_LIST, nb)
            self.assertEqual(d["only_b"], [])
            self.assertEqual(d["expected_only_b"], ["ztnet.rtrox.io"])
            self.assertEqual(d["groups"], [])
            self.assertEqual(d["vars"], [])
            out = io.StringIO()
            self.assertFalse(idiff.report(d, "hosts.yaml", "netbox", out))

    def test_other_cluster_vm_only_in_netbox_is_reported(self):
        nb = copy.deepcopy(NETBOX_LIST)
        nb["_meta"]["hostvars"]["vm1"] = {"netbox_cluster": "pve"}
        nb["unmanaged"]["hosts"].append("vm1")
        self.assertEqual(run(YAML_LIST, nb)["only_b"], ["vm1"])

    def test_group_difference(self):
        nb = copy.deepcopy(NETBOX_LIST)
        nb["pis"]["hosts"] = []
        nb["offline"] = {"hosts": ["runner.rtrox.io"]}
        groups = {g["group"]: g for g in run(YAML_LIST, nb)["groups"]}
        self.assertEqual(groups["pis"]["only_a"], ["ns3.rtrox.io"])
        self.assertEqual(groups["offline"]["missing_in"], "a")
        self.assertEqual(groups["offline"]["only_b"], ["runner.rtrox.io"])

    def test_var_differences(self):
        nb = copy.deepcopy(NETBOX_LIST)
        hv = nb["_meta"]["hostvars"]
        del hv["ns3.rtrox.io"]["keepalived_state"]
        hv["ns3.rtrox.io"]["vlan"] = "iot"
        del hv["node01.mini.rtrox.io"]["subnet"]
        hv["runner.rtrox.io"]["ansible_host"] = "172.21.1.31"
        got = {(d["host"], d["var"]): (d["kind"], d.get("a"), d.get("b")) for d in run(YAML_LIST, nb)["vars"]}
        self.assertEqual(
            got,
            {
                ("ns3.rtrox.io", "keepalived_state"): ("only_a", "MASTER", None),
                ("ns3.rtrox.io", "vlan"): ("differ", "trusted", "iot"),
                ("node01.mini.rtrox.io", "subnet"): ("only_a", "mini-nodes", None),
                ("runner.rtrox.io", "ansible_host"): ("differ", "172.21.1.30", "172.21.1.31"),
            },
        )

    def test_managed_scope_uses_either_side(self):
        # A host unmanaged in NetBox but managed in hosts.yaml still compares
        # its ansible_host.
        nb = copy.deepcopy(NETBOX_LIST)
        nb["unmanaged"]["hosts"].append("runner.rtrox.io")
        nb["_meta"]["hostvars"]["runner.rtrox.io"]["ansible_host"] = "1.2.3.4"
        self.assertIn(
            ("runner.rtrox.io", "ansible_host"),
            {(d["host"], d["var"]) for d in run(YAML_LIST, nb)["vars"]},
        )

    def test_sensitive_names_are_compared(self):
        y = copy.deepcopy(YAML_LIST)
        y["_meta"]["hostvars"]["ns3.rtrox.io"]["valkey_password"] = "x"
        self.assertEqual([d["var"] for d in run(y, NETBOX_LIST)["vars"]], ["valkey_password"])


class OutputTest(unittest.TestCase):
    def test_report_never_prints_sensitive_values(self):
        y = copy.deepcopy(YAML_LIST)
        nb = copy.deepcopy(NETBOX_LIST)
        y["_meta"]["hostvars"]["ns3.rtrox.io"]["vlan_interfaces"] = [
            {"interface": "eth0", "vlan_id": 200, "mac": "02:00:00:00:00:01"}
        ]
        nb["_meta"]["hostvars"]["ns3.rtrox.io"]["vlan_interfaces"] = [
            {"interface": "eth0", "vlan_id": 300, "serial_no": "FAKE-SERIAL", "api_token": "nope"}
        ]
        buf = io.StringIO()
        found = idiff.report(run(y, nb), "hosts.yaml", "netbox", out=buf)
        text = buf.getvalue()
        self.assertTrue(found)
        self.assertIn("vlan_interfaces", text)
        self.assertIn("300", text)
        for secret in ("02:00:00:00:00:01", "FAKE-SERIAL", "nope"):
            self.assertNotIn(secret, text)

    def test_sensitive_var_values_are_redacted(self):
        y = copy.deepcopy(YAML_LIST)
        nb = copy.deepcopy(NETBOX_LIST)
        y["_meta"]["hostvars"]["ns3.rtrox.io"]["valkey_password"] = "hunter2"
        nb["_meta"]["hostvars"]["ns3.rtrox.io"]["valkey_password"] = "hunter3"
        nb["_meta"]["hostvars"]["runner.rtrox.io"]["api_token"] = "nope"
        buf = io.StringIO()
        idiff.report(run(y, nb), "hosts.yaml", "netbox", out=buf)
        text = buf.getvalue()
        self.assertIn("valkey_password", text)
        self.assertIn("api_token", text)
        for secret in ("hunter2", "hunter3", "nope"):
            self.assertNotIn(secret, text)

    def test_ssh_user_value_is_redacted(self):
        # A host whose NetBox context sets ssh_user shows up as an ansible_user
        # difference; the account name must never be printed.
        y = copy.deepcopy(YAML_LIST)
        nb = copy.deepcopy(NETBOX_LIST)
        nb["_meta"]["hostvars"]["runner.rtrox.io"]["ansible_user"] = "nasadmin"
        buf = io.StringIO()
        found = idiff.report(run(y, nb), "hosts.yaml", "netbox", out=buf)
        text = buf.getvalue()
        self.assertTrue(found)
        self.assertIn("ansible_user", text)
        self.assertNotIn("nasadmin", text)

    def test_report_clean(self):
        buf = io.StringIO()
        self.assertFalse(idiff.report(run(YAML_LIST, NETBOX_LIST), "hosts.yaml", "netbox", out=buf))
        self.assertIn("No differences", buf.getvalue())

    def test_main_exit_codes(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = pathlib.Path(d, "a.json"), pathlib.Path(d, "b.json")
            a.write_text(json.dumps(YAML_LIST))
            b.write_text(json.dumps(NETBOX_LIST))
            args = [str(a), str(b), "--expect-only-in-yaml", "dns-vip-apartment"]
            with unittest.mock.patch("sys.stdout", io.StringIO()):
                self.assertEqual(idiff.main(args), 0)
                self.assertEqual(idiff.main([str(a), str(b)]), 1)
            nb = copy.deepcopy(NETBOX_LIST)
            nb["offline"] = {"hosts": ["ns3.rtrox.io"]}
            b.write_text(json.dumps(nb))
            with unittest.mock.patch("sys.stdout", io.StringIO()):
                self.assertEqual(idiff.main(args), 1)
                self.assertEqual(idiff.main(args + ["--expect-group-diff", "ns3.rtrox.io"]), 0)


if __name__ == "__main__":
    unittest.main()
