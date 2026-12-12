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


def device(i, name, tags=(), cf=True, role="discovered", status="planned"):
    return {"id": i, "name": name, "tags": [{"slug": t} for t in tags], "role": {"slug": role},
            "status": {"value": status},
            "custom_fields": {d.CF: None} if cf else {}}


def mac_obj(mac, dev=None, vm=None, iface=50, oid=60):
    ao = {"id": iface, "device": {"id": dev}} if dev else {"id": iface, "virtual_machine": {"id": vm}}
    return {"id": oid, "mac_address": mac.lower(), "assigned_object": ao}


def prefix(cidr, site, vlan=None, vrf=None):
    """A prefix as NetBox 4.7 returns it: scope_type/scope_id (no `_site`), a nested vlan."""
    return {"prefix": cidr, "scope_type": "dcim.site", "scope_id": site,
            "vlan": {"id": 1, "name": vlan} if vlan else None, "vrf": vrf}


def ip_obj(addr, dev=None, iface=50):
    o = {"address": addr, "assigned_object_type": "dcim.interface", "assigned_object_id": iface}
    o["assigned_object"] = {"id": iface, "device": {"id": dev}} if dev else None
    return o


class Stub:
    def __init__(self, devices=(), vms=(), macs=(), ips=(), prefixes=(), ifaces=()):
        self.data = {
            "dcim/devices/": list(devices), "virtualization/virtual-machines/": list(vms),
            "dcim/mac-addresses/": list(macs), "ipam/ip-addresses/": [ip_obj(a) if isinstance(a, str) else a for a in ips],
            "dcim/interfaces/": list(ifaces),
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
    return go_ex(nb, rows, None, check)


def go_ex(nb, rows, exclude, check=False, drafts_only=False):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = d.run([Src(rows)], nb, check, NOW, exclude, drafts_only)
    return rc, out.getvalue()


# The live shape: a container (no VLAN) over a VLAN /16 with role /24s inside, and a guest /16.
P = [prefix("172.16.0.0/14", 4), prefix("172.20.0.0/14", 2), prefix("172.20.0.0/16", 2, "trusted"),
     prefix("172.20.1.0/24", 2, "trusted"), prefix("172.23.0.0/16", 2, "guest")]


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
        self.assertEqual(paths, ["dcim/devices/", "dcim/interfaces/", "dcim/mac-addresses/",
                                 "dcim/interfaces/102/", "ipam/ip-addresses/"])
        self.assertEqual(nb.writes[4][2]["address"], "172.20.1.5/16")  # the VLAN /16, not the role /24
        self.assertEqual(nb.writes[3][2], {"primary_mac_address": 103})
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
        self.assertEqual(ip["address"], "172.20.1.5/16")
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

    def test_drafts_only_stamps_a_draft(self):
        nb = Stub(devices=[device(1, "draft")], macs=[mac_obj(M[0], dev=1)], prefixes=P)
        rc, out = go_ex(nb, [sight(M[0], "172.20.1.5")], None, drafts_only=True)
        self.assertEqual(nb.writes, [("PATCH", "dcim/devices/1/", {"custom_fields": {d.CF: NOW}})])
        self.assertIn("update-last-seen=1", out)

    def test_drafts_only_skips_promoted_without_writing(self):
        # Active with the draft role still set, and an active server: both are promoted.
        nb = Stub(devices=[device(1, "a", status="active"), device(2, "b", role="server", status="active")],
                  macs=[mac_obj(M[0], dev=1, oid=60), mac_obj(M[1], dev=2, oid=61)], prefixes=P)
        rc, out = go_ex(nb, [sight(M[0], "172.20.1.5"), sight(M[1], "172.20.1.6")], None, drafts_only=True)
        self.assertEqual(nb.writes, [])
        self.assertIn("skip-promoted=2", out)
        self.assertIn("update-last-seen=0", out)
        self.assertIn("skip-promoted: a, b", out)

    def test_drafts_only_still_creates_drafts(self):
        nb = Stub(devices=[device(9, "other")], prefixes=P)
        go_ex(nb, [sight(M[0], "172.20.1.5", "new")], None, drafts_only=True)
        self.assertTrue([w for w in nb.writes if w[1] == "dcim/devices/" and w[0] == "POST"])

    def test_full_mode_still_stamps_promoted(self):
        nb = Stub(devices=[device(1, "real", role="server", status="active")], macs=[mac_obj(M[0], dev=1)], prefixes=P)
        rc, out = go(nb, [sight(M[0], "172.20.1.5")])
        self.assertEqual([w[1] for w in nb.writes], ["dcim/devices/1/"])
        self.assertIn("skip-promoted=0", out)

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
        nb = Stub(ips=["172.20.1.5/16"], prefixes=P)
        rc, out = go(nb, [sight(M[0], "172.20.1.5")])
        self.assertEqual(nb.writes, [])
        self.assertIn("skip-ip-known=1", out)

    def test_container_only_is_unknown(self):
        nb = Stub(prefixes=P)
        rc, out = go(nb, [sight(M[0], "172.21.9.9"), sight(M[1], "172.16.3.3")])
        self.assertEqual(nb.writes, [])
        self.assertIn("skip-unknown-prefix=2", out)

    def test_guest_vlan_excluded_by_default(self):
        nb = Stub(devices=[device(1, "o")], prefixes=P)
        rc, out = go(nb, [sight(M[0], "172.23.4.4", "phone")])
        self.assertEqual(nb.writes, [])
        self.assertIn("skip-excluded-vlan=1", out)
        rc, out = go_ex(nb, [sight(M[0], "172.23.4.4", "phone")], set())
        self.assertEqual(nb.writes[0][2]["name"], "phone")

    def test_locally_administered_mac_kept(self):
        nb = Stub(prefixes=P)
        go(nb, [sight("0A:00:00:00:00:01", "172.20.1.5", "phone")])
        self.assertEqual(nb.writes[0][2]["name"], "phone")

    def test_resume_orphan_draft(self):
        orphan = device(5, "printer", tags=["discovered"])
        nb = Stub(devices=[orphan], prefixes=P, ifaces=[{"id": 70, "device": {"id": 5}}])
        go(nb, [sight(M[0], "172.20.1.5", "printer")])
        paths = [w[1] for w in nb.writes]
        self.assertNotIn("dcim/devices/", paths)  # not duplicated
        self.assertNotIn("dcim/interfaces/", paths)  # existing interface reused
        self.assertEqual(nb.writes[0][1], "dcim/mac-addresses/")
        self.assertEqual(nb.writes[0][2]["assigned_object_id"], 70)
        self.assertEqual(nb.writes[-1][1], "dcim/devices/5/")

    def test_resume_draft_with_mac_but_no_ip(self):
        draft = device(5, "disc-x", tags=["discovered"])
        nb = Stub(devices=[draft], macs=[mac_obj(M[0], dev=5, iface=70, oid=61)], prefixes=P,
                  ifaces=[{"id": 70, "device": {"id": 5}, "primary_mac_address": None}])
        go(nb, [sight(M[0], "172.20.1.5")])
        w = [(x[0], x[1]) for x in nb.writes]
        self.assertIn(("PATCH", "dcim/interfaces/70/"), w)
        self.assertEqual([x[2] for x in nb.writes if x[1] == "dcim/interfaces/70/"], [{"primary_mac_address": 61}])
        self.assertEqual([x[2]["assigned_object_id"] for x in nb.writes if x[1] == "ipam/ip-addresses/"], [70])
        self.assertNotIn("dcim/mac-addresses/", [x[1] for x in nb.writes])

    def test_resume_skips_promoted_partial(self):
        half = device(5, "kept-tag", tags=["discovered"], role="server")
        nb = Stub(devices=[half], macs=[mac_obj(M[0], dev=5, iface=70, oid=61)], prefixes=P,
                  ifaces=[{"id": 70, "device": {"id": 5}, "primary_mac_address": None}])
        rc, out = go(nb, [sight(M[0], "172.20.1.5")])
        self.assertIn("skip-promoted-partial=1", out)
        self.assertIn("skip-promoted-partial: kept-tag", out)
        self.assertEqual([w[1] for w in nb.writes], ["dcim/devices/5/"])  # only last-seen

    def test_drafts_only_does_not_complete_an_active_device_with_the_draft_role(self):
        # Promoted to active but still role discovered and tagged discovered: the
        # cluster token can't write it, so nothing is completed or reused.
        half = device(5, "kept-role", tags=["discovered"], status="active")
        nb = Stub(devices=[half], macs=[mac_obj(M[0], dev=5, iface=70, oid=61)], prefixes=P,
                  ifaces=[{"id": 70, "device": {"id": 5}, "primary_mac_address": None}])
        rc, out = go_ex(nb, [sight(M[0], "172.20.1.5")], None, drafts_only=True)
        self.assertIn("skip-promoted-partial=1", out)
        self.assertEqual(nb.writes, [])
        # Control: the full mode still completes it.
        nb = Stub(devices=[half], macs=[mac_obj(M[0], dev=5, iface=70, oid=61)], prefixes=P,
                  ifaces=[{"id": 70, "device": {"id": 5}, "primary_mac_address": None}])
        go(nb, [sight(M[0], "172.20.1.5")])
        self.assertTrue(nb.writes)

    def test_drafts_only_does_not_reuse_an_active_orphan(self):
        orphan = device(7, "host", tags=["discovered"], status="active")
        nb = Stub(devices=[orphan], prefixes=P)
        go_ex(nb, [sight(M[0], "172.20.1.5", "host")], None, drafts_only=True)
        self.assertNotIn("dcim/devices/7/", [w[1] for w in nb.writes])
        self.assertTrue([w for w in nb.writes if w[0] == "POST" and w[1] == "dcim/devices/"])

    def test_orphan_with_other_role_not_reused(self):
        orphan = device(5, "printer", tags=["discovered"], role="server")
        nb = Stub(devices=[orphan], prefixes=P)
        go(nb, [sight(M[0], "172.20.1.5", "printer")])
        self.assertEqual(nb.writes[0][2]["name"], "printer-disc-5")

    def test_orphan_matches_collision_name(self):
        real = device(1, "printer")
        orphan = device(5, "printer-disc-5", tags=["discovered"])
        nb = Stub(devices=[real, orphan], prefixes=P, ifaces=[{"id": 70, "device": {"id": 5}}])
        go(nb, [sight(M[0], "172.20.1.5", "printer")])
        paths = [w[1] for w in nb.writes]
        self.assertNotIn("dcim/devices/", paths)
        self.assertEqual(nb.writes[0][2]["assigned_object_id"], 70)

    def test_stale_draft_ip_reported_not_changed(self):
        draft = device(5, "old", tags=["discovered"])
        nb = Stub(devices=[draft], ips=[ip_obj("172.20.1.5/16", dev=5)], prefixes=P)
        rc, out = go(nb, [sight(M[0], "172.20.1.5", "new")])
        self.assertEqual(nb.writes, [])
        self.assertIn("stale-draft-ip=1", out)
        self.assertIn("stale-draft-ip: old", out)

    def test_ip_on_real_device_is_just_known(self):
        real = device(5, "real")
        nb = Stub(devices=[real], ips=[ip_obj("172.20.1.5/16", dev=5)], prefixes=P)
        rc, out = go(nb, [sight(M[0], "172.20.1.5")])
        self.assertIn("skip-ip-known=1", out)

    def test_check_looks_up_ids(self):
        nb = Stub(prefixes=P)
        nb.data["extras/tags/"] = []
        with self.assertRaises(SystemExit):
            go(nb, [sight(M[0], "172.20.1.5")], check=True)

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
