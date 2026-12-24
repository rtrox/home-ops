"""Unit tests for the knot role's filter plugin (no Ansible needed).

Run: python -m unittest discover -s ansible/roles/knot/tests (pre-commit runs it).
Made-up inventories only, except two tests that read the real, frozen
inventory/hosts.yaml and sites.yaml (addresses and names, no MACs): the dns
stack still writes its PTRs from them until phase C4 of #2920, so the ACL the
role derives from NetBox (with which parity keeps them equal) must accept
them. Phase E deletes those two with the files.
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
    """The filter's input, {name: {address, dns_name}}, from per-group host maps."""
    out = {}
    for hosts in groups.values():
        out.update(hosts)
    return out


def flatten(hosts_doc):
    """Every host of hosts.yaml, as the role's knot_static_ptr_hosts gives them."""
    out = {}
    for group in (hosts_doc["all"]["children"] or {}).values():
        for name, h in ((group or {}).get("hosts") or {}).items():
            out[name] = {"address": str((h or {}).get("address") or ""), "dns_name": str((h or {}).get("dns_name") or "")}
    return out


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

    def test_hosts_must_be_a_mapping(self):
        with self.assertRaisesRegex(knot.AnsibleFilterError, "mapping"):
            names("not a mapping", ZONES, POOLS)

    def test_empty_strings_count_as_missing(self):
        d = doc(a={"vip": {"address": "172.21.99.10", "dns_name": ""}, "x.rtrox.io": {"address": "", "dns_name": "x.rtrox.io"}})
        self.assertEqual(names(d, ZONES, POOLS), [])
        with self.assertRaises(knot.AnsibleFilterError):
            names(doc(a={"knot-primary.rtrox.io": {"address": "", "dns_name": ""}}), ZONES, POOLS, ["knot-primary.rtrox.io"])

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
        hosts = flatten(yaml.safe_load((inv / "hosts.yaml").read_text()))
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


reserved = knot.knot_reservation_reverse_names


def vlans(**subnets):
    return {"iot": {"dhcp": {"start": "172.22.250.2", "end": "172.22.251.254"},
                    "subnets": {n: {"cidr": c, **extra} for n, (c, extra) in subnets.items()}}}


class ReservationReverseNames(unittest.TestCase):
    def test_a_slash23_is_two_slash24s_and_a_slash24_one(self):
        v = vlans(ha=("172.22.10.0/23", {"kea_reservations": True}), cam=("172.22.15.0/24", {"kea_reservations": True}))
        self.assertEqual(reserved(v), ["10.22.172.in-addr.arpa.", "11.22.172.in-addr.arpa.", "15.22.172.in-addr.arpa."])

    def test_unflagged_subnets_are_left_out(self):
        v = vlans(ha=("172.22.10.0/23", {"kea_reservations": True}), other=("172.22.20.0/24", {}),
                  off=("172.22.30.0/24", {"kea_reservations": False}))
        self.assertEqual(reserved(v), ["10.22.172.in-addr.arpa.", "11.22.172.in-addr.arpa."])

    def test_a_slash25_covers_its_whole_slash24(self):
        self.assertEqual(reserved(vlans(a=("172.22.12.128/25", {"kea_reservations": True}))), ["12.22.172.in-addr.arpa."])

    def test_sorted_by_address_whatever_the_subnet_order(self):
        v = vlans(cam=("172.22.15.0/24", {"kea_reservations": True}), ha=("172.22.10.0/23", {"kea_reservations": True}))
        self.assertEqual(reserved(v), ["10.22.172.in-addr.arpa.", "11.22.172.in-addr.arpa.", "15.22.172.in-addr.arpa."])

    def test_no_flag_no_names(self):
        self.assertEqual(reserved(vlans(a=("172.22.12.0/24", {}))), [])
        self.assertEqual(reserved({}), [])

    def test_a_subnet_sharing_a_slash24_with_the_pool_fails(self):
        with self.assertRaisesRegex(knot.AnsibleFilterError, "pool"):
            reserved(vlans(a=("172.22.250.0/24", {"kea_reservations": True})))

    def test_a_flagged_subnet_in_a_vlan_without_dhcp_fails(self):
        with self.assertRaisesRegex(knot.AnsibleFilterError, "no dhcp"):
            reserved({"x": {"subnets": {"a": {"cidr": "172.22.12.0/24", "kea_reservations": True}}}})

    def test_larger_than_a_slash16_fails(self):
        with self.assertRaises(knot.AnsibleFilterError):
            reserved(vlans(a=("172.16.0.0/12", {"kea_reservations": True})))

    def test_a_static_host_in_a_reservation_slash24_fails_the_static_filter(self):
        reverse = reserved(vlans(a=("172.22.12.0/24", {"kea_reservations": True})))
        d = doc(a={"bad.rtrox.io": {"address": "172.22.12.9", "dns_name": "bad.rtrox.io"}})
        with self.assertRaisesRegex(knot.AnsibleFilterError, "DHCP pool"):
            names(d, ZONES + ["22.172.in-addr.arpa"], POOLS + reverse)

    def test_the_real_sites_yaml(self):
        import yaml

        inv = ROOT.parents[2] / "inventory"
        v = yaml.safe_load((inv / "sites.yaml").read_text())["sites"]["apartment"]["vlans"]
        got = reserved(v)
        self.assertEqual(got, [f"{c}.22.172.in-addr.arpa." for c in (10, 11, 12, 13, 14, 15)])
        hosts = flatten(yaml.safe_load((inv / "hosts.yaml").read_text()))
        zones = [f"{x['cidr'].split('.')[1]}.{x['cidr'].split('.')[0]}.in-addr.arpa" for x in v.values()]
        names(hosts, zones, got, ["knot-primary.rtrox.io"])  # raises if a static PTR lands in a reservation /24


if __name__ == "__main__":
    unittest.main()
