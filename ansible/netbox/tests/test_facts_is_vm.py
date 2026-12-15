"""The fact play must treat any NetBox VM as a VM, not only group `vms`
(cluster pve): a cloud VM such as the ZTNet droplet would otherwise be looked up
as a device and skipped. Stdlib plus pyyaml: reads facts.yaml, no Ansible."""

import pathlib
import unittest

import yaml

FACTS = pathlib.Path(__file__).resolve().parents[1] / "facts.yaml"


class FactsIsVm(unittest.TestCase):
    def test_is_vm_uses_netbox_is_virtual_and_the_vms_group(self):
        play = yaml.safe_load(FACTS.read_text())[0]
        expr = play["vars"]["is_vm"]
        self.assertIn("netbox_is_virtual", expr)
        self.assertIn("groups['vms']", expr)

    def test_plugin_renames_is_virtual(self):
        cfg = (FACTS.parents[2] / "inventory" / "netbox.yaml").read_text()
        self.assertIn("is_virtual", cfg.split("rename_variables:")[1].split("\n\n")[0])


if __name__ == "__main__":
    unittest.main()
