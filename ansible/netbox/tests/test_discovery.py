"""Tests for discovery.py with fake RouterOS rows (locally administered MACs)
and a stub NetBox. No network."""

import contextlib
import importlib.util
import io
import pathlib
import sys
import unittest

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("discovery", HERE.parent / "discovery.py")
d = importlib.util.module_from_spec(spec)
sys.modules["discovery"] = d
spec.loader.exec_module(d)

M = [f"02:00:00:00:00:{i:02x}".upper() for i in range(1, 12)]
NOW = "2026-12-12T00:00:00Z"


def device(i, name, tags=(), cf=True):
    return {"id": i, "name": name, "tags": [{"slug": t} for t in tags],
            "custom_fields": {d.CF: None} if cf else {}}


def mac_obj(mac, dev=None, vm=None):
    ao = {"device": {"id": dev}} if dev else {"virtual_machine": {"id": vm}}
    return {"mac_address": mac.lower(), "assigned_object": ao}


def prefix(cidr, site, vrf=None):
    return {"prefix": cidr, "_site": {"id": site}, "vrf": vrf}


class Stub:
    def __init__(self, devices=(), vms=(), macs=(), ips=(), prefixes=()):
        self.data = {
            "dcim/devices/": list(devices), "virtualization/virtual-machines/": list(vms),
            "dcim/mac-addresses/": list(macs), "ipam/ip-addresses/": [{"address": a} for a in ips],
            "ipam/prefixes/": list(prefixes),
            "dcim/device-roles/": [{"id": 7}], "dcim/device-types/": [{"id": 8}], "extras/tags/": [{"id": 9}],
        }
        self.writes = []
        self.n = 100

    def list(self, path, **params):
        return self.data[path]

    def post(self, path, body):
        self.writes.append(("POST", path, body))
        self.n += 1
        return {"id": self.n}

    def patch(self, path, body):
        self.writes.append(("PATCH", path, body))
        return {}


class Src(d.Source):
    name = "fake"

    def __init__(self, rows):
        self.rows = rows

    def sightings(self):
        return self.rows


def sight(mac, ip, host=""):
    return d.Sighting(d.norm_mac(mac), ip, host, "fake")


def go(nb, rows, check=False):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = d.run([Src(rows)], nb, check, NOW)
    return rc, out.getvalue()


P = [prefix("172.20.0.0/14", 1), prefix("172.20.1.0/24", 2)]


class Discovery(unittest.TestCase):
    def test_new_device_created(self):
        nb = Stub(devices=[device(1, "other")], prefixes=P)
        rc, out = go(nb, [sight(M[0], "172.20.1.5", "My Laptop_01")])
        self.assertEqual(rc, 0)
        dev = nb.writes[0]
        self.assertEqual(dev[1], "dcim/devices/")
        self.assertEqual(dev[2]["name"], "My-Laptop_01")
        self.assertEqual(dev[2]["status"], "planned")
        self.assertEqual(dev[2]["site"], 2)  # most specific prefix
        self.assertEqual((dev[2]["role"], dev[2]["device_type"]), (7, 8))
        self.assertEqual(dev[2]["tags"], [{"slug": "discovered"}])
        self.assertEqual(dev[2]["custom_fields"], {d.CF: NOW})
        paths = [w[1] for w in nb.writes]
        self.assertEqual(paths, ["dcim/devices/", "dcim/interfaces/", "ipam/ip-addresses/",
                                 "dcim/mac-addresses/", "dcim/interfaces/102/"])
        self.assertEqual(nb.writes[2][2]["address"], "172.20.1.5/24")
        self.assertEqual(nb.writes[4][2], {"primary_mac_address": 104})
        self.assertIn("create=1", out)
        self.assertIn("My-Laptop_01", out)

    def test_no_hostname_name(self):
        nb = Stub(prefixes=P)
        go(nb, [sight(M[0], "172.20.1.5")])
        self.assertEqual(nb.writes[0][2]["name"], "disc-172-20-1-5")

    def test_hostname_with_mac_dropped(self):
        nb = Stub(prefixes=P)
        go(nb, [sight(M[0], "172.20.1.5", "esp-" + M[0].replace(":", ""))])
        self.assertEqual(nb.writes[0][2]["name"], "disc-172-20-1-5")

    def test_name_collision(self):
        nb = Stub(devices=[device(1, "printer")], prefixes=P)
        go(nb, [sight(M[0], "172.20.1.5", "Printer"), sight(M[1], "172.20.1.6", "Printer")])
        names = [w[2]["name"] for w in nb.writes if w[1] == "dcim/devices/"]
        self.assertEqual(names, ["Printer-disc-5", "Printer-disc-6"])

    def test_known_mac_last_seen_only(self):
        nb = Stub(devices=[device(1, "nas")], macs=[mac_obj(M[0], dev=1)], prefixes=P)
        rc, out = go(nb, [sight(M[0].lower(), "172.20.1.5", "other-name")])
        self.assertEqual(nb.writes, [("PATCH", "dcim/devices/1/", {"custom_fields": {d.CF: NOW}})])
        self.assertIn("update-last-seen=1", out)

    def test_known_mac_on_vm_skipped(self):
        nb = Stub(vms=[device(3, "vm1")], macs=[mac_obj(M[0], vm=3)], prefixes=P)
        rc, out = go(nb, [sight(M[0], "172.20.1.5")])
        self.assertEqual(nb.writes, [])
        self.assertIn("skip-vm=1", out)

    def test_never_sets_primary_ip_and_ip_is_assigned_on_create(self):
        nb = Stub(devices=[device(1, "other")], prefixes=P)
        go(nb, [sight(M[0], "172.20.1.5")])
        ip = [w for w in nb.writes if w[1] == "ipam/ip-addresses/"][0][2]
        self.assertEqual((ip["assigned_object_type"], ip["assigned_object_id"]), ("dcim.interface", 102))
        for w in nb.writes:
            self.assertNotIn("primary_ip4", w[2])
            self.assertNotIn("primary_ip", w[2])
        self.assertFalse([w for w in nb.writes if w[0] == "PATCH" and "devices" in w[1]])

    def test_promoted_device_untouched_except_last_seen(self):
        promoted = device(1, "real-name", tags=["ansible-managed"])
        nb = Stub(devices=[promoted], macs=[mac_obj(M[0], dev=1)], prefixes=P)
        go(nb, [sight(M[0], "172.20.1.5", "dhcp-name")])
        self.assertEqual([w[1] for w in nb.writes], ["dcim/devices/1/"])
        self.assertEqual(list(nb.writes[0][2]), ["custom_fields"])

    def test_missing_custom_field_skipped(self):
        nb = Stub(devices=[device(1, "x", cf=False)], macs=[mac_obj(M[0], dev=1)], prefixes=P)
        go(nb, [sight(M[0], "172.20.1.5")])
        self.assertEqual(nb.writes, [])

    def test_ignored_skipped_not_recreated(self):
        nb = Stub(devices=[device(1, "junk", tags=["discovery-ignore"])], macs=[mac_obj(M[0], dev=1)], prefixes=P)
        rc, out = go(nb, [sight(M[0], "172.20.1.5")])
        self.assertEqual(nb.writes, [])
        self.assertIn("skip-ignored=1", out)

    def test_unknown_prefix_skipped(self):
        nb = Stub(prefixes=P)
        rc, out = go(nb, [sight(M[0], "10.9.9.9")])
        self.assertEqual(nb.writes, [])
        self.assertIn("skip-unknown-prefix=1", out)

    def test_known_ip_skipped(self):
        nb = Stub(ips=["172.20.1.5/24"], prefixes=P)
        rc, out = go(nb, [sight(M[0], "172.20.1.5")])
        self.assertEqual(nb.writes, [])
        self.assertIn("skip-ip-known=1", out)

    def test_check_writes_nothing(self):
        nb = Stub(devices=[device(1, "nas")], macs=[mac_obj(M[0], dev=1)], prefixes=P)
        rc, out = go(nb, [sight(M[0], "172.20.1.5"), sight(M[1], "172.20.1.6", "new")], check=True)
        self.assertEqual(nb.writes, [])
        self.assertIn("planned: create=1, update-last-seen=1", out)
        self.assertIn("create: new", out)

    def test_output_has_no_mac_or_ip(self):
        nb = Stub(prefixes=P)
        rc, out = go(nb, [sight(M[0], "172.20.1.5", "host")], check=True)
        self.assertNotIn(M[0], out.upper())
        self.assertNotIn("172.20.1.5", out)

    def test_merge_prefers_hostname(self):
        rows = [sight(M[0], "172.20.1.5"), sight(M[0], "172.20.1.5", "named")]
        self.assertEqual([s.hostname for s in d.merge(rows)], ["named"])


class RouterOSParsing(unittest.TestCase):
    def test_leases(self):
        rows = [
            {"address": "172.20.1.5", "mac-address": M[0], "status": "bound", "host-name": "a"},
            {"address": "172.20.1.6", "mac-address": M[1], "status": "waiting"},
            {"address": "172.20.1.7", "mac-address": M[2], "status": "bound", "disabled": "true"},
            {"address": "172.20.1.8", "status": "bound"},
        ]
        got = d.parse_leases(rows, "r")
        self.assertEqual([(s.ip, s.hostname) for s in got], [("172.20.1.5", "a")])

    def test_arp_ignores_incomplete(self):
        rows = [
            {"address": "172.20.1.5", "mac-address": M[0], "status": "reachable"},
            {"address": "172.20.1.6", "mac-address": M[1], "status": "incomplete"},
            {"address": "172.20.1.7", "mac-address": M[2], "complete": "false"},
            {"address": "172.20.1.8"},
            {"address": "169.254.1.1", "mac-address": M[3], "status": "reachable"},
        ]
        self.assertEqual([s.ip for s in d.parse_arp(rows, "r")], ["172.20.1.5"])

    def test_fingerprint(self):
        self.assertEqual(d.norm_fingerprint("AB:" * 31 + "AB"), "ab" * 32)
        with self.assertRaises(SystemExit):
            d.norm_fingerprint("abcd")


if __name__ == "__main__":
    unittest.main()
