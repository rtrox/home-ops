"""Unit tests for the kea role's filter plugin (no Ansible needed).

Run: python -m unittest discover -s ansible/roles/kea/tests (pre-commit runs it).
MACs here are made up and locally administered (02:...).
"""

import importlib.util
import json
import pathlib
import re
import unittest

PLUGIN = pathlib.Path(__file__).resolve().parents[1] / "filter_plugins" / "kea.py"
spec = importlib.util.spec_from_file_location("kea_filters", PLUGIN)
kea = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kea)

ACTIVE = {"value": "active", "label": "Active"}
PLANNED = {"value": "planned", "label": "Planned"}


def ip(address, iface_id, otype="dcim.interface", status=ACTIVE):
    return {"address": address, "status": status, "assigned_object_type": otype, "assigned_object_id": iface_id}


def dcim_iface(iface_id, device_id, name, mac):
    return {"id": iface_id, "name": "eth0", "device": {"id": device_id, "name": name},
            "primary_mac_address": {"mac_address": mac} if mac else None}


def vm_iface(iface_id, vm_id, name, mac):
    return {"id": iface_id, "name": "eth0", "virtual_machine": {"id": vm_id, "name": name},
            "primary_mac_address": {"mac_address": mac}}


SITES = {
    "apartment": {
        "vlans": {
            "management": {"id": 11, "cidr": "172.20.0.0/16", "router": "172.20.254.1",
                           "subnets": {"network-gear": {"cidr": "172.20.99.0/24"},
                                       "mini-kvms": {"cidr": "172.20.31.0/24"},
                                       "nas-kvms": {"cidr": "172.20.11.0/24"}}},
            "trusted": {"id": 100, "cidr": "172.21.0.0/16", "router": "172.21.254.1",
                        "dhcp": {"start": "172.21.250.2", "end": "172.21.252.254"},
                        "dns_servers": ["172.21.99.10", "172.21.99.3"], "lease_time": 86400,
                        "subnets": {"servers": {"cidr": "172.21.1.0/24"},
                                    "network-services": {"cidr": "172.21.99.0/24"},
                                    "mini-nodes": {"cidr": "172.21.31.0/24"}}},
            "iot": {"id": 200, "cidr": "172.22.0.0/16", "router": "172.22.254.1",
                    "dhcp": {"start": "172.22.250.2", "end": "172.22.251.254"},
                    "dns_servers": ["172.21.99.10"], "lease_time": 86400,
                    "subnets": {"home-automation": {"cidr": "172.22.10.0/23", "kea_reservations": True},
                                "streaming": {"cidr": "172.22.13.0/24", "kea_reservations": True},
                                "other": {"cidr": "172.22.20.0/24"}}},
            "guest": {"id": 300, "cidr": "172.23.0.0/16", "router": "172.23.254.1",
                      "dhcp": {"start": "172.23.250.2", "end": "172.23.252.254"},
                      "dns_servers": ["172.23.254.1"], "lease_time": 3600},
        },
        "loadbalancer_pools": {"mini": {"cidr": "172.19.32.0/24", "moves_to": "172.30.32.0/24"}},
    },
}
GUARD_SUBNETS = ["network-services", "servers", "mini-nodes", "network-gear", "mini-kvms", "nas-kvms"]
HOSTS = [
    {"name": "ns3.rtrox.io", "role": "dns_apartment_pis", "managed": True, "addresses": ["172.21.99.3"],
     "vips": ["172.21.99.10"]},
    {"name": "avahi.rtrox.io", "role": "avahi", "managed": True, "addresses": ["172.30.99.3"], "vips": []},
    {"name": "nas.rtrox.io", "role": "unmanaged", "managed": False, "addresses": ["172.21.1.12", "172.21.1.13"],
     "vips": []},
    {"name": "tv", "role": "unmanaged", "managed": False, "addresses": ["172.23.250.40"], "vips": []},
    {"name": "scratch-vm", "role": "unmanaged", "managed": False, "virtual": True, "addresses": ["172.21.1.77"],
     "vips": []},
]


class Reservations(unittest.TestCase):
    def join(self, ips, dcim=(), vms_ifaces=(), devices=(), vms=()):
        return kea.kea_netbox_reservations(list(ips), list(dcim), list(vms_ifaces), list(devices), list(vms), "pve")

    def test_active_ip_on_active_device_is_reserved(self):
        r = self.join([ip("172.23.250.9/16", 1)], [dcim_iface(1, 10, "tv", "02:00:00:00:00:01")],
                      devices=[{"id": 10, "status": ACTIVE}])
        self.assertEqual(r["problems"], [])
        self.assertEqual(r["reservations"][0]["address"], "172.23.250.9")
        self.assertEqual(r["reservations"][0]["mac"], "02:00:00:00:00:01")

    def test_non_active_ip_is_a_problem(self):
        r = self.join([ip("172.23.250.9/16", 1, status={"value": "deprecated"})],
                      [dcim_iface(1, 10, "tv", "02:00:00:00:00:01")], devices=[{"id": 10, "status": ACTIVE}])
        self.assertEqual(r["reservations"], [])
        self.assertIn("not active", r["problems"][0])
        self.assertNotIn("02:00", " ".join(r["problems"]))

    def test_planned_parent_device_is_a_problem(self):
        r = self.join([ip("172.23.250.9/16", 1)], [dcim_iface(1, 10, "discovered-thing", "02:00:00:00:00:01")],
                      devices=[{"id": 10, "status": PLANNED}])
        self.assertEqual(r["reservations"], [])
        self.assertRegex(r["problems"][0], r"device status is planned")
        self.assertNotIn("02:00", " ".join(r["problems"]))

    def test_non_active_parent_vm_is_a_problem(self):
        r = self.join([ip("172.21.250.9/16", 7, otype="virtualization.vminterface")],
                      vms_ifaces=[vm_iface(7, 70, "vmx", "02:00:00:00:00:02")],
                      vms=[{"id": 70, "status": "offline"}])
        self.assertEqual(r["reservations"], [])
        self.assertRegex(r["problems"][0], r"VM status is offline")

    def test_proxmox_guest_is_a_problem(self):
        args = dict(vms_ifaces=[vm_iface(7, 70, "vmx", "02:00:00:00:00:02")])
        ips = [ip("172.21.250.9/16", 7, otype="virtualization.vminterface")]
        r = self.join(ips, vms=[{"id": 70, "status": ACTIVE, "cluster": {"name": "pve"}}], **args)
        self.assertEqual(r["reservations"], [])
        self.assertRegex(r["problems"][0], r"VM in cluster pve")
        self.assertNotIn("02:00", " ".join(r["problems"]))
        ok = self.join(ips, vms=[{"id": 70, "status": ACTIVE, "cluster": {"name": "other"}}], **args)
        self.assertEqual(ok["problems"], [])

    def test_vm_without_cluster_is_a_problem(self):
        ips = [ip("172.21.250.9/16", 7, otype="virtualization.vminterface")]
        for vm in ({"id": 70, "status": ACTIVE}, {"id": 70, "status": ACTIVE, "cluster": None}):
            r = self.join(ips, vms_ifaces=[vm_iface(7, 70, "vmx", "02:00:00:00:00:02")], vms=[vm])
            self.assertEqual(r["reservations"], [])
            self.assertRegex(r["problems"][0], r"no cluster")

    def test_host_level_guard_is_live_from_netbox(self):
        ips = [ip("172.22.13.9/16", 1)]
        iface = [dcim_iface(1, 10, "Thing.rtrox.io", "02:00:00:00:00:01")]
        cases = [
            ({"tags": [{"slug": "ansible-managed"}]}, "tagged ansible-managed"),
            ({"role": {"slug": "dns-apartment-pis"}}, "role dns_apartment_pis is guarded"),
            ({"name": "nas.rtrox.io"}, "kea_guard_hosts"),
            # Whatever its status: an offline core host keeps its address.
            ({"tags": [{"slug": "ansible-managed"}], "status": {"value": "offline"}}, "tagged ansible-managed"),
        ]
        for extra, why in cases:
            dev = dict({"id": 10, "status": ACTIVE, "name": "Thing.rtrox.io"}, **extra)
            r = kea.kea_netbox_reservations(ips, iface, [], [dev], [], "pve", ["dns_apartment_pis"], ["nas.rtrox.io"])
            self.assertEqual(r["reservations"], [], extra)
            self.assertIn(why, r["problems"][0])
            self.assertNotIn("02:00", r["problems"][0])
        dev = {"id": 10, "status": ACTIVE, "role": {"slug": "unmanaged"}, "tags": [{"slug": "dhcp"}]}
        r = kea.kea_netbox_reservations(ips, iface, [], [dev], [], "pve", ["dns_apartment_pis"], ["nas.rtrox.io"])
        self.assertEqual(r["problems"], [])

    def test_empty_guard_cluster_is_a_problem(self):
        self.assertIn("kea_guard_vm_cluster is empty", kea.kea_netbox_reservations([], [], [], [], [], "")["problems"][0])

    def test_missing_parent_is_a_problem(self):
        r = self.join([ip("172.23.250.9/16", 1)], [dcim_iface(1, 10, "tv", "02:00:00:00:00:01")], devices=[])
        self.assertRegex(r["problems"][0], r"not found")

    def test_no_mac_and_duplicates(self):
        r = self.join(
            [ip("172.23.250.9/16", 1), ip("172.23.250.10/16", 2), ip("172.23.250.11/16", 3)],
            [dcim_iface(1, 10, "a", "02:00:00:00:00:01"), dcim_iface(2, 11, "b", None),
             dcim_iface(3, 12, "c", "02-00-00-00-00-01")],
            devices=[{"id": i, "status": ACTIVE} for i in (10, 11, 12)])
        self.assertTrue(any("no valid primary MAC" in p for p in r["problems"]))
        self.assertTrue(any("same MAC" in p for p in r["problems"]))


class Guard(unittest.TestCase):
    def sources(self, hosts=HOSTS, sites=SITES, subnets=GUARD_SUBNETS, guard_hosts=("nas.rtrox.io",),
                served=("guest", "trusted")):
        return kea.kea_guard_sources(hosts, sites, ["dns_apartment_pis", "avahi"], list(guard_hosts), list(subnets),
                                     list(served), "apartment")

    def hits(self, addresses):
        g = self.sources()
        self.assertEqual(g["problems"], [])
        res = [{"address": a, "host": "x", "mac": "02:00:00:00:00:09"} for a in addresses]
        return {h["address"]: h["reason"] for h in kea.kea_core_conflicts(res, g["addresses"], g["networks"])}

    def test_guarded_addresses(self):
        hits = self.hits(["172.21.99.3", "172.30.99.3", "172.21.1.13", "172.21.99.10", "172.21.99.77",
                          "172.21.31.9", "172.20.31.5", "172.19.32.200", "172.21.254.1", "172.23.254.1",
                          "172.19.32.53"])
        self.assertEqual(len(hits), 11, hits)
        self.assertIn("nas.rtrox.io", hits["172.21.1.13"])
        self.assertIn("avahi.rtrox.io", hits["172.30.99.3"])  # offline in NetBox, still guarded
        self.assertIn("network-services", hits["172.21.99.77"])

    def test_client_addresses_pass(self):
        self.assertEqual(self.hits(["172.23.250.40", "172.21.250.9", "172.22.10.4"]), {})

    def test_untagged_proxmox_guest_is_guarded(self):
        hits = self.hits(["172.21.1.77"])
        self.assertIn("scratch-vm", hits["172.21.1.77"])

    def test_unmanaged_non_guarded_host_is_not_core(self):
        g = self.sources()
        self.assertNotIn("tv", [a["host"] for a in g["addresses"]])

    def test_missing_sources_fail(self):
        self.assertTrue(any("not in the inventory" in p for p in self.sources(guard_hosts=["gone"])["problems"]))
        self.assertTrue(any("no site has a subnet named nope" in p
                            for p in self.sources(subnets=GUARD_SUBNETS + ["nope"])["problems"]))
        no_pools = {"apartment": dict(SITES["apartment"], loadbalancer_pools={})}
        self.assertTrue(any("LoadBalancer" in p for p in self.sources(sites=no_pools)["problems"]))
        no_vms = [h for h in HOSTS if not h.get("virtual")]
        self.assertTrue(any("no Proxmox guest" in p for p in self.sources(hosts=no_vms)["problems"]))
        self.assertTrue(any("no guarded host" in p for p in self.sources(hosts=[], guard_hosts=[])["problems"]))
        no_addr = [dict(HOSTS[0], addresses=[])]
        self.assertTrue(any("has no address" in p for p in self.sources(hosts=no_addr, guard_hosts=[])["problems"]))


class GuardExpected(unittest.TestCase):
    """kea_guard_expected: the guard can't shrink silently."""

    EXPECTED = {"apartment": {"subnets": ["network-services", "mini-nodes"], "pools": ["mini"]}}

    def problems(self, sites=SITES, expected=None, require_moves_to=True):
        return kea.kea_guard_sources(HOSTS, sites, ["dns_apartment_pis", "avahi"], ["nas.rtrox.io"],
                                     list(GUARD_SUBNETS), ["trusted"], "apartment",
                                     self.EXPECTED if expected is None else expected, require_moves_to)["problems"]

    def test_todays_shape_passes(self):
        self.assertEqual(self.problems(), [])

    def test_a_missing_site_fails(self):
        p = self.problems(expected=dict(self.EXPECTED, house={"subnets": [], "pools": []}))
        self.assertTrue(any("site house is not in NetBox" in x for x in p), p)

    def test_one_sites_copy_of_a_subnet_missing_fails(self):
        import copy

        sites = copy.deepcopy(SITES)
        del sites["apartment"]["vlans"]["trusted"]["subnets"]["mini-nodes"]
        # Another site still has one: the global "no site has it" check would pass.
        sites["house"] = {"vlans": {"trusted": {"id": 100, "cidr": "172.30.0.0/16", "router": "172.30.0.254",
                                                "subnets": {"mini-nodes": {"cidr": "172.30.31.0/24"}}}}}
        p = self.problems(sites=sites)
        self.assertTrue(any("site apartment has no subnet named mini-nodes" in x for x in p), p)

    def test_an_expected_name_outside_the_guard_subnets_fails(self):
        p = self.problems(expected={"apartment": {"subnets": ["home-automation"], "pools": []}})
        self.assertTrue(any("not in kea_guard_subnets" in x for x in p), p)

    def test_a_missing_pool_or_moves_to_fails(self):
        import copy

        sites = copy.deepcopy(SITES)
        sites["apartment"]["loadbalancer_pools"] = {"172.19.32.0/24": {"cidr": "172.19.32.0/24"}}
        self.assertTrue(any("no LoadBalancer pool mini" in x for x in self.problems(sites=sites)))
        sites["apartment"]["loadbalancer_pools"] = {"mini": {"cidr": "172.19.32.0/24"}}
        self.assertTrue(any("has no moves_to" in x for x in self.problems(sites=sites)))
        self.assertEqual(self.problems(sites=sites, require_moves_to=False), [])

    def test_no_expectations_keeps_the_old_behaviour(self):
        self.assertEqual(self.problems(expected={}), [])


class PoolConflicts(unittest.TestCase):
    """kea_pool_conflicts: inventory/check.py's pool /24 rule on Kea's input."""

    def conflicts(self, serve=("trusted", "guest", "iot"), addresses=(), networks=(), inventory=(), reserved=()):
        return kea.kea_pool_conflicts(SITES["apartment"]["vlans"], list(serve), list(addresses), list(networks),
                                      list(inventory), list(reserved))

    def test_todays_fixture_passes_without_the_client(self):
        g = Guard().sources()
        inv = [{"address": a, "host": h["name"]} for h in HOSTS if h["name"] != "tv" for a in h["addresses"]]
        self.assertEqual(self.conflicts(addresses=g["addresses"], networks=g["networks"], inventory=inv), [])

    def test_a_core_address_in_a_pool_slash24_fails(self):
        # 172.21.251.0/24 is inside the pool; .253 is outside the range but in a /24 it touches.
        hits = self.conflicts(addresses=[{"address": "172.21.252.255", "host": "ns9"}])
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["vlan"], "trusted")
        self.assertIn("172.21.252.255 (ns9)", hits[0]["what"])
        self.assertIn("172.21.252.0/24", hits[0]["where"])

    def test_an_inventory_address_fails_unless_reserved(self):
        inv = [{"address": "172.23.250.40", "host": "tv"}]
        hits = self.conflicts(inventory=inv)
        self.assertEqual([h["vlan"] for h in hits], ["guest"])
        self.assertIn("tv", hits[0]["what"])
        self.assertEqual(self.conflicts(inventory=inv, reserved=["172.23.250.40"]), [])
        # Reserved addresses only excuse inventory hosts, never core ones.
        self.assertEqual(len(self.conflicts(addresses=inv, reserved=["172.23.250.40"])), 1)

    def test_a_guarded_network_overlapping_a_pool_slash24_fails(self):
        hits = self.conflicts(networks=[{"cidr": "172.22.251.128/25", "label": "apartment iot cameras"},
                                        {"cidr": "172.21.0.0/16", "label": "too wide"}])
        self.assertEqual({(h["vlan"], h["what"].split()[0]) for h in hits},
                         {("iot", "172.22.251.128/25"), ("trusted", "172.21.0.0/16")})

    def test_only_served_vlans_count_and_names_are_skipped(self):
        self.assertEqual(self.conflicts(serve=["guest"], addresses=[{"address": "172.21.251.9", "host": "x"}]), [])
        self.assertEqual(self.conflicts(addresses=[{"address": "nas.rtrox.io", "host": "x"}]), [])

    def test_no_mac_in_the_output(self):
        hits = self.conflicts(inventory=[{"address": "172.23.250.40", "host": "tv"}])
        self.assertNotRegex(json.dumps(hits), r"([0-9a-f]{2}:){5}")


class Subnets(unittest.TestCase):
    def test_naming_modes(self):
        vlans = SITES["apartment"]["vlans"]
        subnets = {s["user-context"]["vlan"]: s for s in kea.kea_subnets(vlans, ["guest", "trusted"], [], ["trusted"])}
        self.assertEqual(subnets["trusted"]["ddns-qualifying-suffix"], "trusted.apt.rtrox.io.")
        self.assertEqual(subnets["trusted"]["ddns-replace-client-name"], "when-not-present")
        self.assertIn("ddns-tuning", subnets["trusted"]["user-context"])
        self.assertEqual(subnets["guest"]["ddns-qualifying-suffix"], "guest.apt.rtrox.io.")
        self.assertEqual(subnets["guest"]["ddns-replace-client-name"], "always")
        self.assertNotIn("ddns-tuning", subnets["guest"]["user-context"])
        self.assertEqual(subnets["trusted"]["id"], 100)
        self.assertEqual(subnets["trusted"]["user-context"]["subnet-name"], "trusted")
        self.assertEqual(subnets["guest"]["user-context"]["subnet-name"], "guest")
        self.assertEqual(subnets["trusted"]["user-context"]["vlan"], "trusted")
        self.assertNotIn("description", subnets["trusted"]["user-context"])
        with_purpose = {k: dict(v, purpose="Trusted network") for k, v in vlans.items()}
        described = {s["user-context"]["vlan"]: s for s in kea.kea_subnets(with_purpose, ["trusted"], [], [])}
        self.assertEqual(described["trusted"]["user-context"]["description"], "Trusted network")

    def test_unknown_vlan(self):
        with self.assertRaises(Exception):
            kea.kea_subnets(SITES["apartment"]["vlans"], ["nope"])

    def test_expr_check_config(self):
        cfg = kea.kea_expr_check_config(["'a'", "'b'"])
        classes = cfg["Dhcp4"]["client-classes"]
        # The reservation class first (the expressions test membership of it), no test of its own.
        self.assertEqual(classes[0], {"name": kea.RESERVED_CLASS})
        self.assertEqual([c["template-test"] for c in classes[1:]], ["'a'", "'b'"])
        self.assertEqual(len({c["name"] for c in classes}), 3)

    def test_hostname_expr_keeps_first_label_only(self):
        e = kea.kea_hostname_expr("dhcp")
        self.assertIn("split(split(option[81].text, 0x27, 2), '.', 1)", e)
        self.assertIn("match('", e)
        # A client in the reservation class keeps the reserved name: the hook replaces it with any non-empty result.
        self.assertTrue(e.startswith("ifelse(member('named-reservation'), '', ifelse(not option[81].exists"))
        self.assertEqual(e.count("("), e.count(")"))


class GenericNames(unittest.TestCase):
    """Generic client names get the address's last two octets."""

    def generic(self, label, patterns=None):
        # Kea's match() is a full match (std::regex_match), like re.fullmatch.
        patterns = kea.DEFAULT_GENERIC_NAMES if patterns is None else patterns
        regex = kea.kea_generic_names_regex(patterns)
        return bool(regex) and re.fullmatch(regex, label) is not None

    def test_generic_labels_match_case_insensitively(self):
        for label in ["iphone", "ipad", "watch", "android-1a2b3c4d", "esp-ab12cd",
                      "galaxy-s24", "galaxy-", "macbook", "macbook-pro", "macbook-air"]:
            self.assertTrue(self.generic(label), label)
        # The label is lower-cased before the test, so upper-case patterns work too.
        self.assertTrue(self.generic("iphone", ["^iPhone$"]))

    def test_unique_labels_do_not_match(self):
        for label in ["russells-iphone", "iphone-12", "ipads", "watch2", "android-xyz", "android-",
                      "esp32", "laptop", "macbook-m3", "dhcp-172-23-250-7", "sonoszp"]:
            self.assertFalse(self.generic(label), label)

    def test_escapes_keep_their_case(self):
        self.assertEqual(kea.kea_generic_names_regex([r"^Pixel-\D+$"]), r"(?:^pixel-\D+$)")

    def test_bad_patterns_fail(self):
        for bad in ["(", "it's", "", None]:
            with self.assertRaises(kea.AnsibleFilterError):
                kea.kea_generic_names_regex([bad])

    def test_expression_appends_the_last_two_octets(self):
        e = kea.kea_hostname_expr("dhcp")
        addr = "ifelse(option[50].exists, option[50].hex, pkt4.ciaddr)"
        suffix = (f"'-' + uint8totext(substring({addr}, 2, 1)) + '-' + uint8totext(substring({addr}, 3, 1))")
        self.assertIn(suffix, e)
        self.assertIn("match('" + kea.kea_generic_names_regex(kea.DEFAULT_GENERIC_NAMES), e)
        self.assertEqual(e.count("("), e.count(")"))
        # Reserved clients and clients without a name are decided before the generic test.
        self.assertLess(e.index("member('named-reservation')"), e.index("(?:^iphone$)"))
        self.assertLess(e.index("not option[81].exists and not option[12].exists, ''"), e.index("(?:^iphone$)"))

    def test_the_base_is_cut_so_the_label_stays_valid(self):
        e = kea.kea_hostname_expr("dhcp")
        self.assertIn(", 0, 55) + '-' + ", e)
        self.assertEqual(55 + len("-255-255"), 63)

    def test_generic_names_are_optional(self):
        plain = kea.kea_hostname_expr("dhcp", [])
        self.assertNotIn("(?:", plain)
        self.assertNotIn(", 0, 55)", plain)
        self.assertEqual(plain.count("("), plain.count(")"))

    def test_subnets_pass_the_list_on(self):
        vlans = SITES["apartment"]["vlans"]
        subnets = kea.kea_subnets(vlans, ["trusted"], [], ["trusted"], "apt.rtrox.io.", "dhcp", ["^foo$"])
        expr = subnets[0]["user-context"]["ddns-tuning"]["hostname-expr"]
        self.assertIn("match('(?:^foo$)'", expr)
        self.assertNotIn("iphone", expr)


class Reserved(unittest.TestCase):
    """Named reservations in the iot device-class subnets."""
    VLANS = SITES["apartment"]["vlans"]

    def render(self, reservations, serve=("guest", "iot")):
        subnets = kea.kea_subnets(self.VLANS, list(serve), reservations, ["guest", "iot"])
        return {s["user-context"]["vlan"]: s for s in subnets}

    def res(self, address, host, mac="02:00:00:00:00:01"):
        return {"address": address, "mac": mac, "host": host}

    def test_hostname_is_the_first_label_lower_cased(self):
        self.assertEqual(kea.kea_reservation_hostname("Sonos-Kitchen.rtrox.io"), "sonos-kitchen")
        self.assertEqual(kea.kea_reservation_hostname("printer1"), "printer1")

    def test_invalid_names_give_no_hostname(self):
        for bad in ["", ".x", "sonos_kitchen", "has space", "-x", "x-", "a" * 64, None, "ü"]:
            self.assertIsNone(kea.kea_reservation_hostname(bad), bad)

    def test_a_reservation_in_a_device_subnet_gets_hostname_class_and_ddns(self):
        iot = self.render([self.res("172.22.13.5/16", "Sonos-Kitchen")])["iot"]
        r = iot["reservations"][0]
        self.assertEqual(r["hostname"], "sonos-kitchen")
        self.assertEqual(r["client-classes"], [kea.RESERVED_CLASS])
        self.assertEqual(r["ip-address"], "172.22.13.5")
        self.assertIs(iot["ddns-send-updates"], True)
        self.assertEqual(iot["ddns-qualifying-suffix"], "iot.apt.rtrox.io.")

    def test_a_vlan_with_a_reservation_subnet_sends_updates_whatever_the_reservations(self):
        # Only the VLANs (NetBox IPAM) decide, so the sync never has to change anything
        # but the reservation lists.
        for rs in ([], [self.res("172.22.250.9", "tv")], [self.res("172.22.13.5", "x")]):
            iot = self.render(rs)["iot"]
            self.assertIs(iot["ddns-send-updates"], True)
            self.assertTrue(iot["pools"][0]["ddns-send-updates"])

    def test_the_subnets_differ_only_in_their_reservations(self):
        bare = self.render([])
        full = self.render([self.res("172.22.13.5", "x"), self.res("172.23.250.9", "y", "02:00:00:00:00:02")])
        for vlan in bare:
            full[vlan].pop("reservations", None)
            self.assertEqual(bare[vlan], full[vlan], vlan)

    def test_an_invalid_name_leaves_the_hostname_and_class_out(self):
        r = self.render([self.res("172.22.13.5", "Sonos_Kitchen")])["iot"]["reservations"][0]
        self.assertNotIn("hostname", r)
        self.assertNotIn("client-classes", r)

    def test_two_reservations_with_one_name_fail(self):
        with self.assertRaisesRegex(kea.AnsibleFilterError, "both give the DNS name"):
            self.render([self.res("172.22.13.5", "tv.a"), self.res("172.22.13.6", "TV.b", "02:00:00:00:00:02")])

    def test_a_reservation_outside_pool_and_device_subnets_fails(self):
        with self.assertRaisesRegex(kea.AnsibleFilterError, "172.22.20.5"):
            self.render([self.res("172.22.20.5", "x")])
        with self.assertRaises(kea.AnsibleFilterError):
            self.render([self.res("172.22.1.5", "x")])

    def test_misplaced_filter(self):
        rs = [self.res("172.22.13.5", "a"), self.res("172.22.11.7", "b"), self.res("172.22.250.9", "c"),
              self.res("172.22.20.5", "d"), self.res("172.23.250.3", "e"), self.res("172.23.1.1", "f")]
        got = kea.kea_reservation_misplaced(rs, self.VLANS, ["iot", "guest"])
        self.assertEqual(sorted(h["address"] for h in got), ["172.22.20.5", "172.23.1.1"])
        # A VLAN that isn't served isn't checked.
        self.assertEqual(kea.kea_reservation_misplaced(rs, self.VLANS, ["iot"]), [got[0]])
        self.assertNotIn("mac", got[0])

    def test_other_vlans_are_unchanged(self):
        guest = self.render([self.res("172.22.13.5", "x")])["guest"]
        self.assertNotIn("reservations", guest)
        self.assertNotIn("ddns-send-updates", guest)


class Includes(unittest.TestCase):
    """The include files the template and the sync share."""
    VLANS = SITES["apartment"]["vlans"]

    def subnets(self, reservations=()):
        return kea.kea_subnets(self.VLANS, ["guest", "iot"], list(reservations), ["guest", "iot"])

    def test_every_served_vlan_gets_a_list(self):
        lists = kea.kea_reservation_lists(self.subnets([{"address": "172.22.13.5", "mac": "02:00:00:00:00:01", "host": "a"}]))
        self.assertEqual(sorted(lists), ["guest", "iot"])
        self.assertEqual(lists["guest"], [])
        self.assertEqual(lists["iot"][0]["ip-address"], "172.22.13.5")

    def test_json_is_canonical(self):
        a = kea.kea_reservations_json([{"ip-address": "1", "hw-address": "2"}])
        b = kea.kea_reservations_json([{"hw-address": "2", "ip-address": "1"}])
        self.assertEqual(a, b)
        self.assertTrue(a.endswith("\n"))
        self.assertEqual(kea.kea_reservations_json([]), "[]\n")

    def test_markers_become_include_directives(self):
        subs = kea.kea_subnets_with_includes(self.subnets(), "/etc/kea/reservations")
        text = kea.kea_include_directives(json.dumps({"Dhcp4": {"subnet4": subs}}, indent=2))
        self.assertIn('"reservations": <?include "/etc/kea/reservations/guest.json"?>', text)
        self.assertIn('<?include "/etc/kea/reservations/iot.json"?>', text)
        self.assertNotIn(kea.INCLUDE_MARK, text)
        self.assertEqual(sorted(kea.kea_include_paths(text)),
                         ["/etc/kea/reservations/guest.json", "/etc/kea/reservations/iot.json"])

    def test_paths_are_plain(self):
        with self.assertRaises(kea.AnsibleFilterError):
            kea.kea_reservation_path("/etc/kea", 'x"y')
        with self.assertRaises(kea.AnsibleFilterError):
            kea.kea_reservation_path("relative", "iot")


if __name__ == "__main__":
    unittest.main()
