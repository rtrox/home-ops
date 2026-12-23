"""Tests for reserve.py with a stub NetBox and locally administered MACs. No network."""

import importlib.util
import ipaddress
import pathlib
import sys
import unittest

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("reserve", HERE.parent / "reserve.py")
r = importlib.util.module_from_spec(spec)
sys.modules["reserve"] = r
spec.loader.exec_module(r)

NET = ipaddress.ip_network("172.22.13.0/24")


def pfx(prefix, vlan=None, name=None, flag=False):
    return {"prefix": prefix, "vlan": {"id": vlan} if vlan else None,
            "custom_fields": {"subnet_name": name, "kea_reservations": flag}}


# What NetBox holds: the VLAN's /16, the flagged class subnets, an unflagged one,
# and a flagged-looking name that only partly matches (a loose cf filter would hit it).
SITES = [
    pfx("172.22.0.0/16", 7),
    pfx("172.22.13.0/24", 7, "streaming", True),
    pfx("172.22.10.0/23", 7, "home-automation", True),
    pfx("172.22.99.0/24", 7, "other", False),
    pfx("172.29.0.0/16", 3),
    pfx("172.29.13.0/24", 3, "streaming-old", False),
]
ROLES, HOSTS = {"dns", "proxmox"}, {"nas.rtrox.io"}
MAC = "02:00:00:00:00:01"


def dev(status="active", tags=(), role="unmanaged", name="roku"):
    return {"id": 1, "name": name, "status": {"value": status}, "role": {"slug": role},
            "tags": [{"slug": t} for t in tags], "primary_ip4": None}


def iface(name="eth0", mac=MAC, i=5):
    return {"id": i, "name": name, "device": {"id": 1, "name": "roku"},
            "primary_mac_address": {"mac_address": mac} if mac else None}


def ip(addr, status="active", tags=()):
    return {"id": 9, "address": addr, "status": {"value": status}, "tags": [{"slug": t} for t in tags]}


def plan(device=None, interface=None, device_ips=(), network_ips=(), explicit=None, replace=False):
    return r.plan(device or dev(), interface or iface(), list(device_ips), list(network_ips),
                  NET, 16, explicit, replace, ROLES, HOSTS)


class Pick(unittest.TestCase):
    def test_lowest_from_eleven(self):
        self.assertEqual(str(r.pick_address(NET, [])), "172.22.13.11")

    def test_skips_taken(self):
        taken = {ipaddress.ip_address("172.22.13.11"), ipaddress.ip_address("172.22.13.13")}
        self.assertEqual(str(r.pick_address(NET, taken)), "172.22.13.12")

    def test_low_addresses_stay_free(self):
        self.assertNotIn(str(r.pick_address(NET, [])), [f"172.22.13.{i}" for i in range(1, 11)])

    def test_wide_subnet(self):
        self.assertEqual(str(r.pick_address(ipaddress.ip_network("172.22.10.0/23"), [])), "172.22.10.11")

    def test_full(self):
        with self.assertRaises(r.Refuse):
            r.pick_address(NET, set(NET.hosts()))


class Classes(unittest.TestCase):
    def test_only_flagged(self):
        c = r.reservation_classes(SITES)
        self.assertEqual(sorted(c), ["home-automation", "streaming"])
        self.assertEqual(c["streaming"][1], 16)

    def test_unknown(self):
        with self.assertRaises(r.Refuse):
            r.check_class(r.reservation_classes(SITES), "other")

    def test_name_matches_exactly(self):
        # "streaming" must not pick up the unflagged streaming-old prefix.
        c = r.reservation_classes(SITES)
        self.assertEqual(str(c["streaming"][0]), "172.22.13.0/24")
        self.assertNotIn("streaming-old", c)

    def test_flag_without_name_refused(self):
        with self.assertRaises(r.Refuse):
            r.reservation_classes([pfx("172.22.0.0/16", 7), pfx("172.22.50.0/24", 7, None, True)])

    def test_duplicate_class_refused(self):
        with self.assertRaises(r.Refuse):
            r.reservation_classes(SITES + [pfx("172.29.14.0/24", 3, "streaming", True)])

    def test_no_vlan_prefix_refused(self):
        with self.assertRaises(r.Refuse):
            r.reservation_classes([pfx("172.22.13.0/24", 7, "streaming", True)])

    def test_explicit_ip(self):
        self.assertEqual(str(r.check_explicit_ip("172.22.13.40", NET)), "172.22.13.40")
        self.assertEqual(str(r.check_explicit_ip("172.22.13.40/16", NET)), "172.22.13.40")
        for bad in ("172.22.13.0", "172.22.13.255", "172.22.14.5", "nope"):
            with self.assertRaises(r.Refuse, msg=bad):
                r.check_explicit_ip(bad, NET)


class Plan(unittest.TestCase):
    def test_happy_path(self):
        p = plan(device_ips=[ip("172.22.250.5/16", "dhcp"), ip("172.22.251.6/16", "dhcp")],
                 network_ips=[ip("172.22.13.11/16")])
        self.assertEqual(p["new"]["address"], "172.22.13.12/16")
        self.assertEqual(p["new"]["assigned_object_id"], 5)
        self.assertEqual([i["address"] for i in p["stale"]], ["172.22.250.5/16", "172.22.251.6/16"])
        self.assertEqual(p["retire"], [])

    def test_explicit(self):
        self.assertEqual(plan(explicit="172.22.13.77")["new"]["address"], "172.22.13.77/16")

    def test_taken_at_other_prefix_length(self):
        with self.assertRaises(r.Refuse):
            plan(explicit="172.22.13.20", network_ips=[ip("172.22.13.20/24")])

    def test_refusals(self):
        cases = [
            dict(device=dev("planned")),
            dict(device=dev(tags=["ansible-managed"])),
            dict(device=dev(role="dns")),
            dict(device=dev(role="switch")),
            dict(device=dev(name="nas.rtrox.io")),
            dict(interface=iface(mac=None)),
            dict(interface=iface(mac="not-a-mac")),
            dict(device_ips=[ip("172.22.13.30/16", tags=["dhcp-reservation"])]),
            dict(explicit="172.22.13.255"),
        ]
        for kw in cases:
            with self.assertRaises(r.Refuse, msg=str(kw)):
                plan(**kw)

    def test_replace_retires_old(self):
        old = ip("172.22.13.30/16", tags=["dhcp-reservation"])
        p = plan(device_ips=[old], network_ips=[old], replace=True)
        self.assertEqual([i["address"] for i in p["retire"]], ["172.22.13.30/16"])
        self.assertEqual(p["new"]["address"], "172.22.13.11/16")

    def test_describe_has_no_mac(self):
        d = dev()
        out = "\n".join(r.describe(d, plan(device=d), False))
        self.assertNotIn(MAC, out)
        self.assertIn("would add 172.22.13.11/16", out)


class Interfaces(unittest.TestCase):
    def test_one(self):
        self.assertEqual(r.pick_interface([iface("a"), iface("b", mac=None)], None)["name"], "a")

    def test_several_needs_name(self):
        both = [iface("a"), iface("b", i=6)]
        with self.assertRaises(r.Refuse):
            r.pick_interface(both, None)
        self.assertEqual(r.pick_interface(both, "b")["id"], 6)

    def test_named_without_mac(self):
        with self.assertRaises(r.Refuse):
            r.pick_interface([iface("a", mac=None)], "a")


class Stub:
    def __init__(self, devices, vms=(), device_ips=()):
        self.devices, self.vms, self.device_ips, self.writes = list(devices), list(vms), list(device_ips), []

    def list(self, path, **p):
        if path == "dcim/devices/":
            return [d for d in self.devices if d["name"] == p["name"]]
        if path == "virtualization/virtual-machines/":
            return [v for v in self.vms if v["name"] == p["name"]]
        if path == "dcim/interfaces/":
            return [iface()]
        if path == "ipam/ip-addresses/":
            return self.device_ips if "device_id" in p else []
        raise AssertionError(path)

    fail = ()
    http = True
    primary = None

    def _req(self, *a, **k):
        self.writes.append(a)
        if a[0] == "GET":
            return {"primary_ip4": {"id": self.primary} if self.primary else None}
        if a[0] in self.fail:
            raise r.NetBoxError(f"NetBox {a[0]}: failed", self.http)
        return {"id": 1}


def args(device, apply=False):
    return type("A", (), dict(device=device, klass="streaming", ip=None, interface=None, replace=False, apply=apply))


class Run(unittest.TestCase):
    defaults = {"kea_guard_roles": list(ROLES), "kea_guard_hosts": list(HOSTS)}

    def test_already_reserved_refuses_without_writing(self):
        nb = Stub([dev()], device_ips=[ip("172.22.13.30/16", tags=["dhcp-reservation"])])
        lines = []
        self.assertEqual(r.run(args("roku"), nb, SITES, self.defaults, lines.append), 1)
        self.assertIn("already reserved", lines[0])
        self.assertEqual(nb.writes, [])

    def test_vm_refused(self):
        lines = []
        self.assertEqual(r.run(args("vm1"), Stub([], vms=[{"name": "vm1"}]), SITES, self.defaults, lines.append), 1)
        self.assertIn("VM", lines[0])

    def test_preview_writes_nothing(self):
        nb = Stub([dev()])
        self.assertEqual(r.run(args("roku"), nb, SITES, self.defaults, lambda s: None), 0)
        self.assertEqual(nb.writes, [])

    def test_apply_writes_in_order(self):
        nb = Stub([dev()], device_ips=[ip("172.22.250.5/16", "dhcp")])
        self.assertEqual(r.run(args("roku", True), nb, SITES, self.defaults, lambda s: None), 0)
        self.assertEqual([w[0] for w in nb.writes], ["POST", "PATCH", "DELETE"])

    def test_patch_failure_rolls_back_the_new_ip(self):
        nb = Stub([dev()], device_ips=[ip("172.22.250.5/16", "dhcp")])
        nb.fail = ("PATCH",)
        lines = []
        self.assertEqual(r.run(args("roku", True), nb, SITES, self.defaults, lines.append), 1)
        self.assertEqual([w[0] for w in nb.writes], ["POST", "PATCH", "DELETE"])
        self.assertEqual(nb.writes[2][1], "ipam/ip-addresses/1/")
        self.assertTrue(any("rolled back" in line for line in lines))

    def test_network_failure_but_primary_is_new_keeps_it(self):
        nb = Stub([dev()], device_ips=[ip("172.22.250.5/16", "dhcp")])
        nb.fail, nb.http, nb.primary = ("PATCH",), False, 1
        lines = []
        self.assertEqual(r.run(args("roku", True), nb, SITES, self.defaults, lines.append), 0)
        self.assertEqual([w[0] for w in nb.writes], ["POST", "PATCH", "GET"])
        self.assertTrue(any("warning" in line for line in lines))

    def test_network_failure_primary_not_new_rolls_back(self):
        nb = Stub([dev()], device_ips=[ip("172.22.250.5/16", "dhcp")])
        nb.fail, nb.http = ("PATCH",), False
        lines = []
        self.assertEqual(r.run(args("roku", True), nb, SITES, self.defaults, lines.append), 1)
        self.assertEqual([w[0] for w in nb.writes], ["POST", "PATCH", "GET", "DELETE"])
        self.assertTrue(any("check roku's primary IPv4" in line for line in lines))

    def test_delete_failure_says_what_was_written(self):
        nb = Stub([dev()], device_ips=[ip("172.22.250.5/16", "dhcp")])
        nb.fail = ("DELETE",)
        lines = []
        self.assertEqual(r.run(args("roku", True), nb, SITES, self.defaults, lines.append), 1)
        text = "\n".join(lines)
        self.assertIn("added 172.22.13.11/16", text)
        self.assertIn("to recover: delete 172.22.250.5/16", text)

    def test_duplicate_names_refused(self):
        lines = []
        self.assertEqual(r.run(args("roku"), Stub([dev(), dev()]), SITES, self.defaults, lines.append), 1)
        self.assertIn("more than one", lines[0])


class Static(unittest.TestCase):
    def test_static_ip_refused(self):
        for addr in ("172.21.31.1/16", "172.22.99.5/16"):
            with self.assertRaises(r.Refuse, msg=addr):
                plan(device_ips=[ip(addr)])

    def test_reservation_outside_subnets_refused(self):
        with self.assertRaises(r.Refuse, msg="old reservation") as c:
            plan(device_ips=[ip("172.22.99.5/16", tags=["dhcp-reservation"])])
        self.assertIn("old reservation outside the reservation subnets", str(c.exception))
        with self.assertRaises(r.Refuse):
            plan(device_ips=[ip("172.22.99.5/16", tags=["dhcp-reservation"])], replace=True)

    def test_dhcp_and_reservation_ok(self):
        p = plan(device_ips=[ip("172.22.250.5/16", "dhcp"), ip("172.22.13.30/16", tags=["dhcp-reservation"])], replace=True)
        self.assertEqual(len(p["retire"]) + len(p["stale"]), 2)


if __name__ == "__main__":
    unittest.main()
