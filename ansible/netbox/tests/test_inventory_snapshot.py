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

REQUIRED, STRUCTURAL = snap.load_groups()
ROLE_GROUPS = [g for g in REQUIRED if g not in STRUCTURAL]


def listing(**tweaks):
    """A made-up listing with every required group holding one host (h-<group>)."""
    children = {}
    for g in ROLE_GROUPS:
        children[g] = {
            "hosts": {
                f"h-{g}": {
                    "ansible_host": "10.0.0.1",
                    "address": "10.0.0.1",
                    "netbox_serial": "FAKE123",
                    "netbox_custom_fields": {"x": "y"},
                    "netbox_config_context": {"secret": "s"},
                    "netbox_active": True,
                    "netbox_role": g,
                    "site": "{{ lookup('pipe', 'id') }}",
                    "vlan_interfaces": [{"interface": "{{ 1 + 1 }}", "vlan_id": 5}],
                }
            },
            "vars": {"from_group": "stale"},
        }
    children["vms"] = {"children": {"runners": {}}}
    children["pis"] = {"children": {"dns": {}}}
    children["offline"] = {"hosts": {"h-off": {"netbox_active": False}}}
    data = {"all": {"children": children, "vars": {"top": 1}}}
    for fn in tweaks.values():
        fn(data)
    return yaml.safe_dump(data)


class SnapshotTest(unittest.TestCase):
    def out(self, **tweaks):
        return yaml.load(snap.build(listing(**tweaks)), Loader=yaml.BaseLoader)

    def test_allowlist_and_group_vars(self):
        raw = snap.build(listing())
        self.assertNotIn("FAKE123", raw)
        self.assertNotIn("netbox_custom_fields", raw)
        self.assertNotIn("netbox_config_context", raw)
        self.assertNotIn("from_group", raw)
        self.assertNotIn("top:", raw)
        self.assertIn("ansible_host", raw)
        # The role slug stays (the proxmox firewall finds the devvm by it).
        self.assertIn("netbox_role", raw)

    def test_strings_are_tagged_unsafe(self):
        raw = snap.build(listing())
        self.assertIn("!unsafe", raw)
        self.assertIn("!unsafe '{{ lookup(", raw)
        # the nested list value too
        self.assertIn("!unsafe '{{ 1 + 1 }}'", raw)
        # the tag round-trips as a tagged scalar, never a plain string
        class L(yaml.SafeLoader):
            pass

        L.add_constructor("!unsafe", lambda loader, node: ("UNSAFE", loader.construct_scalar(node)))
        data = yaml.load(raw, Loader=L)
        host = data["all"]["children"]["dns"]["hosts"]["h-dns"]
        self.assertEqual(host["site"], ("UNSAFE", "{{ lookup('pipe', 'id') }}"))
        self.assertIs(host["netbox_active"], True)

    def test_host_level_ansible_user_survives_as_unsafe(self):
        def nas(d):
            hosts = d["all"]["children"]["dns"]["hosts"]
            hosts["h-dns"]["ansible_user"] = "nasadmin"

        raw = snap.build(listing(nas=nas))

        class L(yaml.SafeLoader):
            pass

        L.add_constructor("!unsafe", lambda loader, node: ("UNSAFE", loader.construct_scalar(node)))
        data = yaml.load(raw, Loader=L)
        hosts = data["all"]["children"]
        self.assertEqual(hosts["dns"]["hosts"]["h-dns"]["ansible_user"], ("UNSAFE", "nasadmin"))
        for g in ROLE_GROUPS:
            if g != "dns":
                self.assertNotIn("ansible_user", hosts[g]["hosts"][f"h-{g}"], g)

    def test_empty_inventory_is_refused(self):
        with self.assertRaises(SystemExit):
            snap.build("all:\n  children:\n    ungrouped: {}\n")

    def test_not_an_inventory_is_refused(self):
        with self.assertRaises(SystemExit):
            snap.build("- a\n- b\n")

    def test_empty_required_group_is_refused(self):
        def drop(d):
            d["all"]["children"]["proxmox"]["hosts"] = {}

        with self.assertRaisesRegex(SystemExit, "group proxmox is empty"):
            snap.build(listing(x=drop))

    def test_offline_and_role_group_is_refused(self):
        def both(d):
            d["all"]["children"]["offline"]["hosts"]["h-dns"] = {}

        with self.assertRaisesRegex(SystemExit, "both offline and a role group: h-dns"):
            snap.build(listing(x=both))

    def test_missing_ansible_host_is_refused(self):
        def nohost(d):
            del d["all"]["children"]["runners"]["hosts"]["h-runners"]["ansible_host"]

        with self.assertRaisesRegex(SystemExit, "without ansible_host: h-runners"):
            snap.build(listing(x=nohost))

    def test_template_or_nonstring_dict_keys_are_refused(self):
        for key in ("{{ 1 }}", "a{%b", "{#c", 5):

            def bad(d, key=key):
                d["all"]["children"]["dns"]["hosts"]["h-dns"]["vlan_interfaces"] = [{key: 1}]

            with self.assertRaisesRegex(SystemExit, "h-dns"):
                snap.build(listing(x=bad))

    def test_messages_hold_no_host_vars(self):
        def nohost(d):
            del d["all"]["children"]["runners"]["hosts"]["h-runners"]["ansible_host"]

        try:
            snap.build(listing(x=nohost))
        except SystemExit as e:
            self.assertNotIn("FAKE123", str(e))

    def test_write_is_0600_replaces_and_leaves_no_temp_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, ".netbox-snapshot.yaml")
            snap.write(path, "one\n")
            snap.write(path, "two\n")
            self.assertEqual(pathlib.Path(path).read_text(), "two\n")
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            self.assertEqual(os.listdir(d), [".netbox-snapshot.yaml"])


if __name__ == "__main__":
    unittest.main()
