"""Unit tests for inventory_snapshot.py (made-up hosts, fake serials)."""

import importlib.util
import os
import pathlib
import stat
import tempfile
import unittest

import yaml

HERE = pathlib.Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("inventory_snapshot", HERE.parent / "inventory_snapshot.py")
snap = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(snap)

LISTING = """
all:
  children:
    dns:
      hosts:
        a.example:
          ansible_host: 10.0.0.1
          netbox_serial: FAKE123
          netbox_asset_tag: TAG1
          netbox_status: active
    ungrouped: {}
"""


class SnapshotTest(unittest.TestCase):
    def test_strips_serial_and_asset_tag(self):
        out = yaml.safe_load(snap.build(LISTING))
        host = out["all"]["children"]["dns"]["hosts"]["a.example"]
        self.assertEqual(host, {"ansible_host": "10.0.0.1", "netbox_status": "active"})

    def test_empty_inventory_is_refused(self):
        with self.assertRaises(SystemExit):
            snap.build("all:\n  children:\n    ungrouped: {}\n")

    def test_not_an_inventory_is_refused(self):
        with self.assertRaises(SystemExit):
            snap.build("- a\n- b\n")

    def test_write_is_0600_and_replaces(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, ".netbox-snapshot.yaml")
            snap.write(path, "one\n")
            snap.write(path, "two\n")
            self.assertEqual(pathlib.Path(path).read_text(), "two\n")
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            self.assertEqual(os.listdir(d), [".netbox-snapshot.yaml"])


if __name__ == "__main__":
    unittest.main()
