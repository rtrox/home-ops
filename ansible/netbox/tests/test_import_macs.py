"""Tests for import_macs.py with fake leases (locally administered MACs) and a
stub NetBox. No real lease file or NetBox is touched."""

import contextlib
import importlib.util
import io
import os
import pathlib
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("import_macs", HERE.parent / "import_macs.py")
im = importlib.util.module_from_spec(spec)
spec.loader.exec_module(im)

M1, M2, M3 = "02:00:00:00:00:01", "02:00:00:00:00:02", "02:00:00:00:00:03"


class StubNetBox:
    """ips: address -> (otype, oid); ifaces: oid -> dict; macs: list of MAC objects."""

    def __init__(self, url, token, ips=None, ifaces=None, macs=None):
        self.ips = ips or {}
        self.ifaces = ifaces or {}
        self.macs = macs or []
        self.posts, self.patches = [], []

    def list(self, path, **params):
        if path == "dcim/mac-addresses/":
            return self.macs
        if path == "extras/tags/":
            return [{"slug": im.TAG}]
        if path == "ipam/ip-addresses/":
            a = self.ips.get(params["address"])
            return [] if a is None else [{"assigned_object_type": a[0], "assigned_object_id": a[1]}]
        raise AssertionError(path)

    def get(self, path, **params):
        oid = int(path.rstrip("/").split("/")[-1])
        return self.ifaces[oid]

    def post(self, path, body):
        self.posts.append((path, body))
        return {"id": 100 + len(self.posts)}

    def patch(self, path, body):
        self.patches.append((path, body))
        return {}


def run(text, nb, apply=False):
    with tempfile.NamedTemporaryFile("w", suffix=".rsc", delete=False) as f:
        f.write(text)
    out, err = io.StringIO(), io.StringIO()
    orig = im.NetBox
    im.NetBox = lambda url, token: nb
    os.environ["NETBOX_WRITE_TOKEN"] = "fake"
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = im.main([f.name] + (["--apply"] if apply else []))
    finally:
        im.NetBox = orig
        os.unlink(f.name)
    return rc, out.getvalue() + err.getvalue()


def iface(name, primary=None):
    return {"name": name, "device": {"name": "h1"}, "primary_mac_address": primary}


class ParseTests(unittest.TestCase):
    def test_continuation_lines_are_joined(self):
        text = f'/ip dhcp-server lease\nadd address=10.0.0.1 comment="a b" \\\n    mac-address={M1} server=x\n'
        leases, disabled, unparsed = im.parse(text)
        self.assertEqual([l["address"] for l in leases], ["10.0.0.1"])
        self.assertEqual((disabled, unparsed), (0, 0))

    def test_disabled_skipped(self):
        leases, disabled, _ = im.parse(f"add address=10.0.0.1 disabled=yes mac-address={M1}\n")
        self.assertEqual((leases, disabled), ([], 1))

    def test_unparsed_counted(self):
        _, _, unparsed = im.parse("add address=10.0.0.1 mac-address=nope\n")
        self.assertEqual(unparsed, 1)


class MainTests(unittest.TestCase):
    def test_comment_mac_is_masked(self):
        nb = StubNetBox(None, None)
        rc, out = run(f'add address=10.0.0.9 comment="old nic {M3}" mac-address={M1}\n', nb)
        self.assertEqual(rc, 0)
        self.assertNotIn(M3, out)
        self.assertNotIn(M1, out)
        self.assertIn("<mac>", out)

    def test_refuses_unparsed_lines(self):
        rc, _ = run("add address=10.0.0.1 mac-address=bad\n", StubNetBox(None, None))
        self.assertEqual(rc, 1)

    def test_sets_only_empty(self):
        nb = StubNetBox(
            None, None,
            ips={"10.0.0.1": ("dcim.interface", 1), "10.0.0.2": ("dcim.interface", 2)},
            ifaces={1: iface("eth0"), 2: iface("eth1", primary={"id": 9})},
        )
        rc, out = run(f"add address=10.0.0.1 mac-address={M1}\nadd address=10.0.0.2 mac-address={M2}\n", nb, apply=True)
        self.assertEqual(rc, 0)
        self.assertEqual(len(nb.posts), 1)
        self.assertEqual(nb.patches, [("dcim/interfaces/1/", {"primary_mac_address": 101})])
        self.assertNotIn(M1, out)

    def test_same_mac_two_interfaces_is_conflict(self):
        nb = StubNetBox(
            None, None,
            ips={"10.0.0.1": ("dcim.interface", 1), "10.0.0.2": ("dcim.interface", 2)},
            ifaces={1: iface("eth0"), 2: iface("eth0.20")},
        )
        rc, out = run(f"add address=10.0.0.1 mac-address={M1}\nadd address=10.0.0.2 mac-address={M1}\n", nb, apply=True)
        self.assertEqual((rc, nb.posts, nb.patches), (0, [], []))
        self.assertIn("conflict 2", out)

    def test_existing_mac_on_same_interface_made_primary(self):
        nb = StubNetBox(
            None, None,
            ips={"10.0.0.1": ("dcim.interface", 1)},
            ifaces={1: iface("eth0")},
            macs=[{"mac_address": M1, "assigned_object_type": "dcim.interface", "assigned_object_id": 1, "id": 7}],
        )
        rc, out = run(f"add address=10.0.0.1 mac-address={M1}\n", nb, apply=True)
        self.assertEqual((rc, nb.posts), (0, []))
        self.assertEqual(nb.patches, [("dcim/interfaces/1/", {"primary_mac_address": 7})])

    def test_existing_mac_elsewhere_not_moved(self):
        nb = StubNetBox(
            None, None,
            ips={"10.0.0.1": ("dcim.interface", 1)},
            ifaces={1: iface("eth0")},
            macs=[{"mac_address": M1, "assigned_object_type": "dcim.interface", "assigned_object_id": 5, "id": 7}],
        )
        rc, out = run(f"add address=10.0.0.1 mac-address={M1}\n", nb, apply=True)
        self.assertEqual((rc, nb.posts, nb.patches), (0, [], []))
        self.assertIn("mac-exists 1", out)


if __name__ == "__main__":
    unittest.main()
