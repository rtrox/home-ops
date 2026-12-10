"""Tests for netbox_facts.py with made-up facts (locally administered MACs,
fake serials). No host or NetBox is touched."""

import importlib.util
import pathlib
import unittest

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("netbox_facts", HERE.parent / "netbox_facts.py")
nf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(nf)

MAC = "02:00:00:00:00:0a"

DEBIAN = {
    "distribution": "Debian", "distribution_version": "13.2", "distribution_major_version": "13",
    "distribution_release": "trixie", "kernel": "6.12.1", "architecture": "x86_64",
    "processor": ["0", "GenuineIntel", "Intel(R) N100", "1", "GenuineIntel", "Intel(R) N100"],
    "memtotal_mb": 7900, "processor_vcpus": 4,
    "system_vendor": "Acme", "product_name": "Box 9", "product_serial": "SN-FAKE-1",
    "interfaces": ["lo", "br-lan"],
    "lo": {"ipv4": {"address": "127.0.0.1"}},
    "br_lan": {"ipv4": {"address": "10.0.0.5"}, "macaddress": MAC,
               "ipv4_secondaries": [{"address": "10.0.0.6"}]},
}
PI = {
    "distribution": "Debian", "distribution_version": "13.1", "distribution_major_version": "13",
    "distribution_release": "trixie", "kernel": "6.12.0-rpi", "architecture": "aarch64",
    "processor": ["0", "Cortex-A72", "1", "Cortex-A72"], "memtotal_mb": 3800,
    "system_vendor": "NA", "product_name": "NA", "product_serial": "NA",
}
PI_PROBE = {"model": "Raspberry Pi 4 Model B Rev 1.4", "serial": "10000000fake0001", "variant": "raspios"}


def device(**kw):
    d = {"serial": "", "platform": None, "device_type": {"slug": "generic"},
         "custom_fields": {k: None for k in
                           ("os_version", "kernel", "cpu_model", "memory_mb", "facts_updated")}}
    d.update(kw)
    return d


class Observed(unittest.TestCase):
    def test_x86_dmi(self):
        o = nf.observed(DEBIAN, {})
        self.assertEqual(o["platform"]["slug"], "debian-13")
        self.assertEqual(o["cpu_model"], "Intel(R) N100")
        self.assertEqual(o["os_version"], "Debian 13.2 (trixie)")
        self.assertEqual(o["device_type"]["slug"], "acme-box-9")
        self.assertEqual(o["device_type"]["manufacturer"]["slug"], "acme")
        self.assertEqual(o["serial"], "SN-FAKE-1")

    def test_pi(self):
        o = nf.observed(PI, PI_PROBE)
        self.assertEqual(o["platform"]["slug"], "raspios-trixie")
        self.assertEqual(o["device_type"]["slug"], "raspberry-pi-4-model-b")
        self.assertEqual(o["device_type"]["manufacturer"]["name"], "Raspberry Pi")
        self.assertEqual(o["serial"], "10000000fake0001")
        self.assertEqual(o["cpu_model"], "Cortex-A72")

    def test_junk_dmi_is_ignored(self):
        o = nf.observed(dict(PI, product_serial="To Be Filled By O.E.M."), {})
        self.assertIsNone(o["serial"])
        self.assertIsNone(o["device_type"])

    def test_model_starting_with_vendor_is_not_doubled(self):
        o = nf.observed(dict(DEBIAN, system_vendor="Acme", product_name="Acme Z"), {})
        self.assertEqual(o["device_type"]["slug"], "acme-z")


TRUENAS = dict(DEBIAN, distribution_version="12.9", distribution_major_version="12",
               distribution_release="bookworm", system_vendor="Acme", product_name="Nas 15")


class TrueNas(unittest.TestCase):
    def test_platform_and_os_version_are_truenas_not_debian(self):
        o = nf.observed(TRUENAS, {"variant": "truenas", "version": "25.04.2.1"})
        self.assertEqual(o["platform"], {"name": "TrueNAS SCALE 25.04", "slug": "truenas-scale-25-04"})
        self.assertEqual(o["os_version"], "TrueNAS SCALE 25.04.2.1")
        self.assertEqual(o["device_type"]["slug"], "acme-nas-15")

    def test_old_version_string(self):
        o = nf.observed(TRUENAS, {"variant": "truenas", "version": "TrueNAS-SCALE-22.12.3"})
        self.assertEqual(o["platform"]["slug"], "truenas-scale-22-12")
        self.assertEqual(o["os_version"], "TrueNAS SCALE 22.12.3")

    def test_unreadable_version_falls_back_to_debian(self):
        o = nf.observed(TRUENAS, {"variant": "truenas", "version": ""})
        self.assertEqual(o["platform"]["slug"], "debian-12")

    def test_other_hosts_unchanged_by_the_new_probe_field(self):
        self.assertEqual(nf.observed(DEBIAN, {"version": "25.04.2.1"})["platform"]["slug"], "debian-13")


class Placeholders(unittest.TestCase):
    def test_placeholder_serials_and_hypervisors(self):
        for junk in ("0123456789", "123456789", "1234567890", "Default string", "System Serial Number", "Not Specified"):
            self.assertIsNone(nf.observed(dict(DEBIAN, product_serial=junk), {})["serial"], junk)
        for vendor in ("QEMU", "innotek GmbH", "VMware, Inc.", "Microsoft Corporation"):
            self.assertIsNone(nf.observed(dict(DEBIAN, system_vendor=vendor), {})["device_type"], vendor)


class IfaceByIp(unittest.TestCase):
    def test_reports_the_interface_type(self):
        f = dict(DEBIAN, br_lan=dict(DEBIAN["br_lan"], type="bridge"))
        self.assertEqual(nf.iface_by_ip(f, "10.0.0.5")["type"], "bridge")
        self.assertEqual(nf.iface_by_ip(DEBIAN, "10.0.0.5")["type"], "ether")

    def test_matches_by_address_not_name(self):
        self.assertEqual(nf.iface_by_ip(DEBIAN, "10.0.0.5"), {"name": "br-lan", "mac": MAC.upper(), "type": "ether"})
        self.assertEqual(nf.iface_by_ip(DEBIAN, "10.0.0.6")["name"], "br-lan")
        self.assertIsNone(nf.iface_by_ip(DEBIAN, "10.9.9.9"))


class MacDecision(unittest.TestCase):
    def test_decisions(self):
        self.assertEqual(nf.mac_decision({"primary_mac_address": None}, MAC), "set")
        self.assertEqual(nf.mac_decision({"primary_mac_address": {"mac_address": MAC.upper()}}, MAC), "same")
        self.assertEqual(nf.mac_decision({"primary_mac_address": {"mac_address": "02:00:00:00:00:0b"}}, MAC), "differs")
        self.assertEqual(nf.mac_decision({"primary_mac_address": None}, None), "host-has-none")


class DevicePatch(unittest.TestCase):
    def setUp(self):
        self.obs = nf.observed(DEBIAN, {})

    def test_first_run_writes_everything_owned(self):
        p = nf.device_patch(device(), self.obs, 7, 9, "NOW")
        self.assertEqual(set(p["body"]), {"serial", "platform", "device_type", "custom_fields"})
        self.assertEqual(p["body"]["custom_fields"]["facts_updated"], "NOW")
        self.assertIn("serial", p["fields"])

    def test_second_run_is_empty(self):
        cur = device(serial="SN-FAKE-1", platform={"id": 7}, device_type={"slug": "acme-box-9"})
        cur["custom_fields"].update(os_version=self.obs["os_version"], kernel=self.obs["kernel"],
                                    cpu_model=self.obs["cpu_model"], memory_mb=self.obs["memory_mb"],
                                    facts_updated="OLD")
        p = nf.device_patch(cur, self.obs, 7, None, "NOW")
        self.assertEqual(p["body"], {})
        self.assertEqual(p["fields"], [])

    def test_never_changes_a_real_device_type(self):
        cur = device(device_type={"slug": "something-real"})
        p = nf.device_patch(cur, self.obs, None, 9, "NOW")
        self.assertNotIn("device_type", p["body"])

    def test_one_changed_fact_updates_only_it_and_the_stamp(self):
        cur = device(serial="SN-FAKE-1", platform={"id": 7}, device_type={"slug": "x"})
        cur["custom_fields"].update(os_version=self.obs["os_version"], kernel="old",
                                    cpu_model=self.obs["cpu_model"], memory_mb=self.obs["memory_mb"])
        p = nf.device_patch(cur, self.obs, 7, None, "NOW")
        self.assertEqual(p["body"], {"custom_fields": {"kernel": self.obs["kernel"], "facts_updated": "NOW"}})

    def test_missing_custom_field_is_skipped_and_reported(self):
        cur = device()
        del cur["custom_fields"]["cpu_model"]
        p = nf.device_patch(cur, self.obs, None, None, "NOW")
        self.assertIn("cpu_model", p["skipped"])
        self.assertNotIn("cpu_model", p["body"]["custom_fields"])


class VmPatch(unittest.TestCase):
    def test_only_os_fields(self):
        obs = nf.observed(DEBIAN, {})
        vm = {"custom_fields": {"os_version": None, "kernel": None, "facts_updated": None}}
        p = nf.vm_patch(vm, obs, "NOW")
        self.assertEqual(set(p["body"]["custom_fields"]), {"os_version", "kernel", "facts_updated"})

    def test_facts_updated_missing_on_vms_is_skipped(self):
        obs = nf.observed(DEBIAN, {})
        p = nf.vm_patch({"custom_fields": {"os_version": None, "kernel": None}}, obs, "NOW")
        self.assertNotIn("facts_updated", p["body"]["custom_fields"])
        self.assertIn("facts_updated", p["skipped"])

    def test_differences(self):
        obs = nf.observed(DEBIAN, {})
        self.assertEqual(nf.vm_differences({"vcpus": "4.00", "memory": 8192}, obs), [])
        self.assertEqual(nf.vm_differences({"vcpus": "2.00", "memory": 16384}, obs), ["vcpus", "memory"])




class BoardMakerTests(unittest.TestCase):
    def test_known_board_lines_map_to_their_maker(self):
        cases = {
            "Orange Pi 5 Pro": "Orange Pi",
            "Raspberry Pi 4 Model B Rev 1.5": "Raspberry Pi",
            "Radxa ROCK 5B": "Radxa",
            "Unknown Board X": "Unknown",
        }
        for model, maker in cases.items():
            got = nf._device_type({}, {"model": model})
            self.assertEqual(got[0], maker, model)
        self.assertEqual(nf._device_type({}, {"model": "Raspberry Pi 4 Model B Rev 1.5"})[1], "Raspberry Pi 4 Model B")


if __name__ == "__main__":
    unittest.main()
