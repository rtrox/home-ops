"""Unit tests for the knot role's filter plugin (no Ansible needed).

Run: python -m unittest discover -s ansible/roles/knot/tests (pre-commit runs it).
Made-up inventories only, except the last test, which reads the real
inventory/hosts.yaml and sites.yaml (addresses and names, no MACs).
"""

import importlib.util
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("knot_filters", ROOT / "filter_plugins" / "knot.py")
knot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(knot)
names = knot.knot_static_ptr_names

ZONES = ["20.172.in-addr.arpa", "21.172.in-addr.arpa"]
POOLS = ["250.21.172.in-addr.arpa.", "251.21.172.in-addr.arpa."]


def doc(**groups):
    return {"all": {"children": {g: {"hosts": hosts} for g, hosts in groups.items()} | {"parent": {"children": {"a": None}}}}}


class StaticPtrNames(unittest.TestCase):
    def test_hosts_with_a_dns_name_in_the_zones(self):
        d = doc(a={"pve.rtrox.io": {"address": "172.21.1.21", "dns_name": "pve.rtrox.io"}},
                b={"kvm": {"address": "172.20.31.5", "dns_name": "kvm.rtrox.io"}})
        self.assertEqual(names(d, ZONES, POOLS), ["21.1.21.172.in-addr.arpa.", "5.31.20.172.in-addr.arpa."])

    def test_addresses_outside_the_zones_are_skipped(self):
        d = doc(a={"ns1.rtrox.io": {"address": "172.30.99.1", "dns_name": "ns1.rtrox.io"}})
        self.assertEqual(names(d, ZONES, POOLS), [])

    def test_hosts_without_a_forward_name_or_address_are_skipped(self):
        d = doc(a={
            "vip": {"address": "172.21.99.10"},
            "other": {"address": "172.21.99.11", "dns_name": "other.example.com"},
            "apex": {"address": "172.21.99.12", "dns_name": "rtrox.io"},
            "lookalike": {"address": "172.21.99.13", "dns_name": "notrtrox.io"},
            "noaddr.rtrox.io": {"dns_name": "noaddr.rtrox.io"},
        })
        self.assertEqual(names(d, ZONES, POOLS), [])

    def test_extra_hosts_by_inventory_name(self):
        d = doc(a={"knot-primary.rtrox.io": {"address": "172.21.99.5"}})
        self.assertEqual(names(d, ZONES, POOLS, ["knot-primary.rtrox.io"]), ["5.99.21.172.in-addr.arpa."])

    def test_a_missing_extra_host_fails(self):
        with self.assertRaises(knot.AnsibleFilterError):
            names(doc(a={}), ZONES, POOLS, ["knot-primary.rtrox.io"])

    def test_a_static_host_in_a_pool_slash24_fails(self):
        d = doc(a={"bad.rtrox.io": {"address": "172.21.251.7", "dns_name": "bad.rtrox.io"}})
        with self.assertRaisesRegex(knot.AnsibleFilterError, "DHCP pool"):
            names(d, ZONES, POOLS)

    def test_two_hosts_on_one_address_fail(self):
        d = doc(a={"x.rtrox.io": {"address": "172.21.1.9", "dns_name": "x.rtrox.io"}},
                b={"y.rtrox.io": {"address": "172.21.1.9", "dns_name": "y.rtrox.io"}})
        with self.assertRaisesRegex(knot.AnsibleFilterError, "share the address"):
            names(d, ZONES, POOLS)

    def test_zones_and_pools_with_or_without_the_trailing_dot(self):
        d = doc(a={"pve.rtrox.io": {"address": "172.21.1.21", "dns_name": "pve.rtrox.io"}})
        self.assertEqual(names(d, [z + "." for z in ZONES], [p.rstrip(".") for p in POOLS]),
                         ["21.1.21.172.in-addr.arpa."])

    def test_no_zones_gives_no_names(self):
        d = doc(a={"pve.rtrox.io": {"address": "172.21.1.21", "dns_name": "pve.rtrox.io"}})
        self.assertEqual(names(d, [], POOLS), [])

    def test_the_real_inventory_has_no_name_in_a_pool_slash24(self):
        """The repo's own files: the filter must not raise, and every name lies outside the pools."""
        import yaml  # pre-commit installs pyyaml for this hook

        inv = ROOT.parents[2] / "inventory"
        hosts = yaml.safe_load((inv / "hosts.yaml").read_text())
        vlans = yaml.safe_load((inv / "sites.yaml").read_text())["sites"]["apartment"]["vlans"].values()
        zones, pools = [], []
        for v in vlans:  # as dns_apartment_reverse_zones and knot_kea_ddns_reverse_names derive them
            o = v["cidr"].split("/")[0].split(".")
            zones.append(f"{o[1]}.{o[0]}.in-addr.arpa")
            if "dhcp" in v:
                s, e = v["dhcp"]["start"].split("."), v["dhcp"]["end"].split(".")
                pools += [f"{c}.{s[1]}.{s[0]}.in-addr.arpa." for c in range(int(s[2]), int(e[2]) + 1)]
        got = names(hosts, zones, pools, ["knot-primary.rtrox.io"])
        self.assertIn("5.99.21.172.in-addr.arpa.", got)  # knot-primary
        for n in got:
            self.assertNotIn(n.split(".", 1)[1], pools)


if __name__ == "__main__":
    unittest.main()
