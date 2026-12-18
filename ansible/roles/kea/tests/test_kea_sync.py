"""Unit tests for the reservation sync and its webhook listener (files/).

Run: python -m unittest discover -s ansible/roles/kea/tests (pre-commit runs it).
MACs here are made up and locally administered (02:...).
"""

import hashlib
import hmac
import http.client
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import pwd
import subprocess
import sys
import tempfile
import threading
import types
import unittest

ROLE = pathlib.Path(__file__).resolve().parents[1]
# No __pycache__ next to the files the role deploys.
sys.dont_write_bytecode = True


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


sync = load("kea_reservation_sync", ROLE / "files" / "kea-reservation-sync")
hook = load("kea_sync_webhook", ROLE / "files" / "kea-sync-webhook")
kea = sync.load_filters(ROLE / "filter_plugins" / "kea.py")

ACTIVE = {"value": "active"}
VLANS = {
    "iot": {"id": 200, "cidr": "172.22.0.0/16", "router": "172.22.254.1",
            "dhcp": {"start": "172.22.250.2", "end": "172.22.251.254"},
            "dns_servers": ["172.21.99.10"], "lease_time": 86400,
            "subnets": {"streaming": {"cidr": "172.22.13.0/24", "kea_reservations": True},
                        "other": {"cidr": "172.22.20.0/24"}}},
    "guest": {"id": 300, "cidr": "172.23.0.0/16", "router": "172.23.254.1",
              "dhcp": {"start": "172.23.250.2", "end": "172.23.252.254"},
              "dns_servers": ["172.23.254.1"], "lease_time": 3600},
}


def inputs(tmp, **over):
    d = {
        "enabled": True, "netbox_url": "https://netbox.example", "netbox_address": "", "netbox_tag": "dhcp-reservation",
        "guard_vm_cluster": "pve", "site_vlans": VLANS, "serve": ["guest", "iot"],
        "keep_hostnames": ["guest", "iot"], "suffix": "apt.rtrox.io.", "prefix": "dhcp",
        "generic_names": [], "guard": {"addresses": [{"address": "172.22.13.99", "host": "core1"}],
                                       "networks": [{"cidr": "172.22.31.0/24", "label": "mini-nodes"}]},
        "reservations_dir": os.path.join(tmp, "res"), "conf_file": os.path.join(tmp, "kea-dhcp4.conf"),
        "control_socket": "/nonexistent", "runtime_dir": os.path.join(tmp, "run"), "metrics_dir": os.path.join(tmp, "prom"),
        "kea_dhcp4_bin": "/bin/true", "kea_user": pwd.getpwuid(os.getuid()).pw_name, "restart_delay": 0, "ha_wait": 0,
        "filter_plugin": str(ROLE / "filter_plugins" / "kea.py"), "trigger_file": os.path.join(tmp, "trigger"),
        "kea_service": "isc-kea-dhcp4-server", "kea_up_wait": 6, "ha_heartbeat_delay": 5000, "debounce": 10,
        "guard_roles": ["dns_apartment_pis"], "guard_hosts": ["nas.rtrox.io"],
    }
    d.update(over)
    os.makedirs(d["reservations_dir"], exist_ok=True)
    os.makedirs(d["runtime_dir"], exist_ok=True)
    return d


def netbox(*hosts):
    """Fetched NetBox rows: one reservation per (address, name, mac)."""
    ips, ifaces, devices = [], [], []
    for n, (address, name, mac) in enumerate(hosts, start=1):
        ips.append({"address": address, "status": ACTIVE, "assigned_object_type": "dcim.interface", "assigned_object_id": n})
        ifaces.append({"id": n, "name": "eth0", "device": {"id": n, "name": name}, "primary_mac_address": {"mac_address": mac}})
        devices.append({"id": n, "status": ACTIVE})
    return ips, ifaces, [], devices, []


def live_conf(inp):
    subs = kea.kea_subnets_with_includes(
        kea.kea_subnets(VLANS, inp["serve"], [], inp["keep_hostnames"]), inp["reservations_dir"])
    return kea.kea_include_directives(json.dumps({"Dhcp4": {"subnet4": subs}}, indent=2))


def running(subnets):
    """Kea's config-get view: defaults added to each reservation."""
    out = []
    for s in subnets:
        s = dict(s)
        s["reservations"] = [dict(r, **{"next-server": "0.0.0.0", "option-data": [], "boot-file-name": ""})
                             | {"hostname": r.get("hostname", ""), "client-classes": r.get("client-classes", [])}
                             for r in s.get("reservations") or []]
        out.append(s)
    return {"Dhcp4": {"subnet4": out}}


class Desired(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.inp = inputs(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_renders_one_file_per_served_vlan(self):
        subnets, files = sync.desired(kea, self.inp, netbox(("172.22.13.5/16", "Sonos-Kitchen", "02:00:00:00:00:01")))
        self.assertEqual(sorted(files), ["guest", "iot"])
        self.assertEqual(files["guest"], "[]\n")
        self.assertEqual(json.loads(files["iot"])[0]["hostname"], "sonos-kitchen")
        # The same text the apply writes.
        self.assertEqual(files["iot"], kea.kea_reservations_json(kea.kea_reservation_lists(subnets)["iot"]))

    def test_netbox_problems_fail_without_a_mac(self):
        rows = netbox(("172.22.13.5/16", "a", "02:00:00:00:00:01"))
        rows[1][0]["primary_mac_address"] = None
        with self.assertRaisesRegex(sync.SyncError, "172.22.13.5") as cm:
            sync.desired(kea, self.inp, rows)
        self.assertNotIn("02:00", str(cm.exception))

    def test_the_guard_fails(self):
        with self.assertRaisesRegex(sync.SyncError, "core static.*172.22.13.99"):
            sync.desired(kea, self.inp, netbox(("172.22.13.99/16", "x", "02:00:00:00:00:01")))

    def test_misplaced_fails(self):
        with self.assertRaisesRegex(sync.SyncError, "outside the DHCP pool.*172.22.20.5"):
            sync.desired(kea, self.inp, netbox(("172.22.20.5/16", "x", "02:00:00:00:00:01")))

    def test_duplicate_names_fail(self):
        with self.assertRaisesRegex(sync.SyncError, "both give the DNS name"):
            sync.desired(kea, self.inp, netbox(("172.22.13.5/16", "tv.a", "02:00:00:00:00:01"),
                                               ("172.22.13.6/16", "tv.b", "02:00:00:00:00:02")))


class Compare(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.inp = inputs(self.tmp.name)
        self.subnets, self.files = sync.desired(kea, self.inp, netbox(("172.22.13.5/16", "a", "02:00:00:00:00:01")))

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_drift_when_kea_runs_the_same(self):
        self.assertEqual(sync.drift(self.subnets, running(self.subnets)["Dhcp4"]), 0)

    def test_drift_counts_both_directions(self):
        other, _ = sync.desired(kea, self.inp, netbox(("172.22.13.6/16", "b", "02:00:00:00:00:02")))
        self.assertEqual(sync.drift(self.subnets, running(other)["Dhcp4"]), 2)
        empty, _ = sync.desired(kea, self.inp, netbox())
        self.assertEqual(sync.drift(self.subnets, running(empty)["Dhcp4"]), 1)

    def test_a_missing_subnet_needs_the_apply(self):
        with self.assertRaisesRegex(sync.SyncError, "run the Kea apply"):
            sync.drift(self.subnets, {"subnet4": []})

    def test_changed_files(self):
        paths = {v: kea.kea_reservation_path(self.inp["reservations_dir"], v) for v in self.files}
        self.assertEqual(sync.changed_files(self.files, paths), ["guest", "iot"])
        for v, t in self.files.items():
            pathlib.Path(paths[v]).write_text(t)
        self.assertEqual(sync.changed_files(self.files, paths), [])
        pathlib.Path(paths["guest"]).write_text("[]")  # no newline: a different text
        self.assertEqual(sync.changed_files(self.files, paths), ["guest"])

    def test_candidate_points_at_the_staged_files(self):
        paths = {v: kea.kea_reservation_path(self.inp["reservations_dir"], v) for v in self.files}
        stage = {v: f"/run/x/{v}.json" for v in self.files}
        text = sync.candidate_config(live_conf(self.inp), paths, stage)
        self.assertIn('<?include "/run/x/iot.json"?>', text)
        self.assertNotIn(self.inp["reservations_dir"], text)

    def test_candidate_refuses_a_config_without_the_includes(self):
        paths = {v: kea.kea_reservation_path(self.inp["reservations_dir"], v) for v in self.files}
        with self.assertRaisesRegex(sync.SyncError, "run the Kea apply"):
            sync.candidate_config('{"Dhcp4": {}}', paths, paths)
        only_iot = live_conf(dict(self.inp, serve=["iot"]))
        with self.assertRaises(sync.SyncError):
            sync.candidate_config(only_iot, paths, paths)


def ha_status(local="hot-standby", remote="hot-standby", in_touch=True, interrupted=False, age=1):
    return {"high-availability": [{"ha-servers": {
        "local": {"state": local},
        "remote": {"last-state": remote, "in-touch": in_touch, "communication-interrupted": interrupted, "age": age},
    }}]}


class HA(unittest.TestCase):
    def test_ok_to_restart_only_with_a_live_partner(self):
        self.assertTrue(sync.ok_to_restart(ha_status(), 5000))
        self.assertTrue(sync.ok_to_restart({}, 5000))  # no HA at all
        for bad in [ha_status(local="partner-down", remote="unavailable"), ha_status(remote="syncing"),
                    ha_status(local="waiting"), ha_status(in_touch=False), ha_status(interrupted=True),
                    ha_status(age=10), ha_status(age=None)]:
            self.assertFalse(sync.ok_to_restart(bad, 5000), bad)
        self.assertTrue(sync.ok_to_restart(ha_status(age=9), 5000))

    def test_waits_for_the_partner(self):
        states = iter([ha_status(remote="syncing"), ha_status(in_touch=False), ha_status()])
        orig = sync.kea_command
        sync.kea_command = lambda sock, cmd, timeout=15: next(states)
        clock = iter(range(0, 1000, 5))
        try:
            sync.wait_for_ha("/s", 0, 60, 5000, sleep=lambda s: None, now=lambda: next(clock))
        finally:
            sync.kea_command = orig

    def test_gives_up(self):
        orig = sync.kea_command
        sync.kea_command = lambda sock, cmd, timeout=15: ha_status(local="partner-down")
        clock = iter(range(0, 1000, 30))
        try:
            with self.assertRaisesRegex(sync.SyncError, "HA isn't settled"):
                sync.wait_for_ha("/s", 0, 60, 5000, sleep=lambda s: None, now=lambda: next(clock))
        finally:
            sync.kea_command = orig

    def test_check_failure_messages(self):
        self.assertIn("rejected the new reservations (rc 1", sync.check_failure(1))
        self.assertIn("crashed (rc 134)", sync.check_failure(134))
        self.assertIn("crashed (rc -11)", sync.check_failure(-11))


class Trigger(unittest.TestCase):
    def test_rerun_only_when_touched_during_the_run(self):
        self.assertFalse(sync.should_rerun(5, 5))
        self.assertTrue(sync.should_rerun(5, 6))
        self.assertFalse(sync.should_rerun(0, 0))

    def test_mtime_of_a_missing_file_is_zero(self):
        self.assertEqual(sync.trigger_mtime("/nonexistent/x"), 0)
        self.assertEqual(sync.trigger_mtime(None), 0)


class Misc(unittest.TestCase):
    def test_redact(self):
        for mac in ["02:00:00:00:00:01", "02-00-00-AB-00-01", "0200.0000.0001", "020000ab0001"]:
            self.assertEqual(sync.redact(f"x {mac} y"), "x <mac> y")
        self.assertEqual(sync.redact("172.22.13.5 (sonos)"), "172.22.13.5 (sonos)")

    def test_metrics_round_trip(self):
        with tempfile.TemporaryDirectory() as d:
            sync.write_metrics(d, {"kea_reservation_sync_success": 1, "kea_reservation_sync_changed_total": 3,
                                   "kea_reservation_sync_drift": -1})
            text = pathlib.Path(d, sync.METRICS_NAME).read_text()
            self.assertIn("# TYPE kea_reservation_sync_changed_total counter", text)
            self.assertIn("kea_reservation_sync_drift -1", text)
            prev = sync.read_previous(os.path.join(d, sync.METRICS_NAME))
            self.assertEqual(prev["kea_reservation_sync_changed_total"], 3)

    def test_install_and_restore(self):
        with tempfile.TemporaryDirectory() as d:
            paths = {"a": os.path.join(d, "a.json"), "b": os.path.join(d, "b.json")}
            pathlib.Path(paths["a"]).write_text("old\n")
            prev = sync.install({"a": "new\n", "b": "[]\n"}, paths, ["a", "b"], -1, -1)
            self.assertEqual(pathlib.Path(paths["a"]).read_text(), "new\n")
            self.assertEqual(oct(os.stat(paths["b"]).st_mode & 0o777), "0o640")
            sync.restore(prev, paths, -1, -1)
            self.assertEqual(pathlib.Path(paths["a"]).read_text(), "old\n")
            self.assertFalse(os.path.exists(paths["b"]))
            self.assertEqual(sorted(os.listdir(d)), ["a.json"])  # no temp file left


class SyncOnce(unittest.TestCase):
    """sync_once and main with NetBox, Kea's socket, systemctl and kea-dhcp4 -t faked."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.inp = inputs(self.tmp.name)
        pathlib.Path(self.inp["conf_file"]).write_text(live_conf(self.inp))
        self.rows = netbox(("172.22.13.5/16", "a", "02:00:00:00:00:01"))
        self.subnets, self.files = sync.desired(kea, self.inp, self.rows)
        self.kea_running = running(kea.kea_subnets(VLANS, self.inp["serve"], [], self.inp["keep_hostnames"]))
        self.commands = []
        self.orig = (sync.fetch, sync.kea_command)
        sync.fetch = lambda nb, tag: self.rows
        sync.kea_command = self.fake_kea
        self.restart_rcs = []  # systemctl restart exit codes, in order (default 0)
        self.kea_up = True
        self.applies_files = True  # a restart makes Kea run the files in place
        self.state = {}
        self.args = types.SimpleNamespace(dry_run=False, show_check_output=False, no_debounce=True)
        self.clock = iter(range(0, 100000))

    def tearDown(self):
        sync.fetch, sync.kea_command = self.orig
        self.tmp.cleanup()

    def fake_kea(self, sock, cmd, timeout=15):
        self.commands.append(cmd)
        if cmd == "config-get":
            return self.kea_running
        if cmd == "status-get":
            if not self.kea_up:
                raise sync.SyncError("Kea's control socket: status-get failed (ConnectionRefusedError)")
            return ha_status()
        raise AssertionError(cmd)

    def runner(self, argv, **kw):
        if argv[0] == "systemctl":
            self.commands.append("restart")
            rc = self.restart_rcs.pop(0) if self.restart_rcs else 0
            if rc == 0 and self.applies_files:
                lists = {v: json.loads(pathlib.Path(p).read_text()) for v, p in self.paths().items()
                         if os.path.exists(p)}
                subs = kea.kea_subnets(VLANS, self.inp["serve"], [], self.inp["keep_hostnames"])
                for s in subs:
                    s["reservations"] = lists.get(s["user-context"]["vlan"], [])
                self.kea_running = running(subs)
            return subprocess.CompletedProcess(argv, rc, "", "")
        # kea-dhcp4 -t: the candidate exists and points at the staged files.
        text = pathlib.Path(argv[2]).read_text()
        self.assertNotIn(self.inp["reservations_dir"], text)
        return subprocess.CompletedProcess(argv, 0, "", "")

    def once(self, runner=None):
        return sync.sync_once(kea, self.inp, "t", self.args, self.state, runner=runner or self.runner,
                              sleep=lambda s: None, now=lambda: next(self.clock))

    def paths(self):
        return {v: kea.kea_reservation_path(self.inp["reservations_dir"], v) for v in self.inp["serve"]}

    def place(self, files=None):
        for v, p in self.paths().items():
            pathlib.Path(p).write_text((files or self.files)[v])

    def test_a_change_is_written_and_kea_restarted(self):
        r = self.once()
        self.assertTrue(r["changed"])
        self.assertEqual(r["drift"], 1)
        self.assertEqual(self.commands, ["config-get", "status-get", "restart", "status-get", "config-get"])
        self.assertEqual(pathlib.Path(self.paths()["iot"]).read_text(), self.files["iot"])
        self.assertEqual(self.state["restarted_for"], sync.content_hash(self.files))
        self.assertEqual(os.listdir(self.inp["runtime_dir"]), [])  # the stage is gone

    def test_no_change_does_nothing(self):
        self.place()
        self.kea_running = running(self.subnets)
        r = self.once()
        self.assertFalse(r["changed"])
        self.assertEqual(self.commands, ["config-get"])

    def test_only_bytes_differ_writes_without_a_restart(self):
        other = dict(self.files, guest="[]")  # same reservations, no newline
        self.place(other)
        self.kea_running = running(self.subnets)
        r = self.once()
        self.assertEqual(r["wrote"], ["guest"])
        self.assertFalse(r["changed"])
        self.assertNotIn("restart", self.commands)
        self.assertEqual(pathlib.Path(self.paths()["guest"]).read_text(), "[]\n")

    def test_drift_alone_restarts_once_then_never_again_for_the_same_files(self):
        self.place()
        r = self.once()  # Kea runs no reservation: restart
        self.assertTrue(r["changed"])
        # Kea somehow still runs something else after that restart.
        self.kea_running = running(kea.kea_subnets(VLANS, self.inp["serve"], [], self.inp["keep_hostnames"]))
        self.commands.clear()
        with self.assertRaisesRegex(sync.SyncError, "not restarting again"):
            self.once()
        self.assertTrue(self.state["drift_stuck"])
        self.assertNotIn("restart", self.commands)

    def test_drift_left_after_the_restart_fails_and_is_not_retried_by_restart(self):
        self.applies_files = False
        with self.assertRaisesRegex(sync.SyncError, "still differ"):
            self.once()
        self.commands.clear()
        with self.assertRaisesRegex(sync.SyncError, "not restarting again"):
            self.once()
        self.assertNotIn("restart", self.commands)

    def test_a_rejected_candidate_changes_nothing(self):
        def bad(argv, **kw):
            return subprocess.CompletedProcess(argv, 1, "invalid host identifier value '02:00:00:00:00:01'", "")
        with self.assertRaisesRegex(sync.SyncError, r"rejected .*rc 1") as cm:
            self.once(bad)
        self.assertNotIn("02:00", str(cm.exception))
        self.assertFalse(os.path.exists(self.paths()["iot"]))
        self.assertNotIn("restart", self.commands)

    def test_a_crashed_check_says_so(self):
        with self.assertRaisesRegex(sync.SyncError, r"crashed \(rc 134\)"):
            self.once(lambda argv, **kw: subprocess.CompletedProcess(argv, 134, "", ""))

    def test_a_failed_restart_puts_the_old_files_back_and_restarts_again(self):
        pathlib.Path(self.paths()["iot"]).write_text("[]\n")
        self.restart_rcs = [1, 0]
        with self.assertRaisesRegex(sync.SyncError, "previous include files are back.*again and answers"):
            self.once()
        self.assertEqual(pathlib.Path(self.paths()["iot"]).read_text(), "[]\n")
        self.assertFalse(os.path.exists(self.paths()["guest"]))
        self.assertEqual(self.commands.count("restart"), 2)
        self.assertEqual(self.state["restart_failed_for"], sync.content_hash(self.files))

    def test_kea_not_coming_back_rolls_back(self):
        pathlib.Path(self.paths()["iot"]).write_text("[]\n")
        orig = self.runner

        def runner(argv, **kw):
            res = orig(argv, **kw)
            if argv[0] == "systemctl":
                self.kea_up = False  # never answers again
            return res
        with self.assertRaisesRegex(sync.SyncError, "STILL doesn't answer"):
            self.once(runner)
        self.assertEqual(pathlib.Path(self.paths()["iot"]).read_text(), "[]\n")
        self.assertEqual(self.state["restart_failed_for"], sync.content_hash(self.files))

    def test_dry_run_changes_nothing(self):
        self.args.dry_run = True
        r = self.once()
        self.assertFalse(r["changed"])
        self.assertEqual(self.commands, ["config-get"])
        self.assertFalse(os.path.exists(self.paths()["iot"]))

    def test_netbox_failure_changes_nothing(self):
        def down(nb, tag):
            raise sync.SyncError("NetBox unreachable (/api/ipam/ip-addresses/): ConnectionRefusedError")
        sync.fetch = down
        with self.assertRaises(sync.SyncError):
            self.once()
        self.assertEqual(self.commands, [])

    def test_an_empty_guard_fails_closed(self):
        for guard in ({"addresses": [], "networks": [{"cidr": "10.0.0.0/8", "label": "x"}]},
                      {"addresses": [{"address": "10.0.0.1", "host": "x"}], "networks": []}, {}):
            with self.assertRaisesRegex(sync.SyncError, "no guarded addresses or networks"):
                sync.desired(kea, dict(self.inp, guard=guard), self.rows)

    def test_a_guarded_role_in_netbox_fails(self):
        rows = netbox(("172.22.13.5/16", "a", "02:00:00:00:00:01"))
        rows[3][0]["role"] = {"slug": "dns-apartment-pis"}
        with self.assertRaisesRegex(sync.SyncError, "role dns_apartment_pis is guarded"):
            sync.desired(kea, self.inp, rows)

    def write_inputs(self, **over):
        inp_file = os.path.join(self.tmp.name, "inputs.json")
        pathlib.Path(inp_file).write_text(json.dumps(dict(self.inp, **over)))
        token = os.path.join(self.tmp.name, "token")
        pathlib.Path(token).write_text("nbt_x.y\n")
        return ["x", "--inputs", inp_file, "--token-file", token]

    def main(self, argv, sleeps=None):
        return sync.main(argv, sleep=(sleeps.append if sleeps is not None else (lambda s: None)), runner=self.runner)

    def prom(self):
        return sync.read_previous(os.path.join(self.inp["metrics_dir"], sync.METRICS_NAME))

    def test_main_debounces_then_writes_the_metrics(self):
        sleeps = []
        self.inp["kea_up_wait"] = 0
        rc = self.main(self.write_inputs(), sleeps)
        self.assertEqual(rc, 0)
        self.assertEqual(sleeps[0], 10)  # the debounce comes first
        prev = self.prom()
        self.assertEqual(prev["kea_reservation_sync_success"], 1)
        self.assertEqual(prev["kea_reservation_sync_reservations"], 1)
        self.assertEqual(prev["kea_reservation_sync_changed_total"], 1)
        self.assertEqual(prev["kea_reservation_sync_restart_failed"], 0)
        self.assertGreater(prev["kea_reservation_sync_last_success_timestamp_seconds"], 0)
        # A failing run keeps the last success and counts what is in place.
        self.rows = netbox(("172.22.20.5/16", "x", "02:00:00:00:00:09"))
        self.assertEqual(self.main(self.write_inputs()), 1)
        now = self.prom()
        self.assertEqual(now["kea_reservation_sync_success"], 0)
        self.assertEqual(now["kea_reservation_sync_last_success_timestamp_seconds"],
                         prev["kea_reservation_sync_last_success_timestamp_seconds"])
        self.assertEqual(now["kea_reservation_sync_reservations"], 1)

    def test_retries_stop_after_three_failures_in_a_row(self):
        self.rows = netbox(("172.22.20.5/16", "x", "02:00:00:00:00:09"))
        argv = self.write_inputs()
        self.assertEqual([self.main(argv) for _ in range(4)], [1, 1, sync.EXIT_NO_RETRY, sync.EXIT_NO_RETRY])
        self.rows = netbox(("172.22.13.5/16", "a", "02:00:00:00:00:01"))
        self.assertEqual(self.main(argv), 0)  # a success resets the count
        self.rows = netbox(("172.22.20.5/16", "x", "02:00:00:00:00:09"))
        self.assertEqual(self.main(argv), 1)

    def test_restart_failed_metric(self):
        pathlib.Path(self.paths()["iot"]).write_text("[]\n")
        self.restart_rcs = [1, 0]
        self.assertEqual(self.main(self.write_inputs()), 1)
        self.assertEqual(self.prom()["kea_reservation_sync_restart_failed"], 1)

    def test_a_failed_restart_is_not_repeated_for_the_same_content(self):
        pathlib.Path(self.paths()["iot"]).write_text("[]\n")
        self.restart_rcs = [1, 0]
        argv = self.write_inputs()
        self.assertEqual(self.main(argv), 1)
        self.assertEqual(self.commands.count("restart"), 2)
        calls = []
        orig = self.runner

        def runner(a, **kw):
            calls.append(a[0])
            return orig(a, **kw)
        # Same NetBox data: no restart, not even an attempt; the metric stays set.
        for _ in range(3):
            self.commands.clear()
            calls.clear()
            rc = sync.main(argv, sleep=lambda s: None, runner=runner)
            self.assertNotEqual(rc, 0)
            self.assertNotIn("systemctl", calls)
            self.assertNotIn("restart", self.commands)
            self.assertEqual(self.prom()["kea_reservation_sync_restart_failed"], 1)
        # New content in NetBox: it restarts again, and a success clears it.
        self.rows = netbox(("172.22.13.6/16", "b", "02:00:00:00:00:02"))
        self.assertEqual(sync.main(argv, sleep=lambda s: None, runner=runner), 0)
        self.assertIn("systemctl", calls)
        self.assertEqual(self.prom()["kea_reservation_sync_restart_failed"], 0)

    def test_a_killed_run_still_counts_as_a_failure(self):
        argv = self.write_inputs()

        def killed(nb, tag):
            raise KeyboardInterrupt  # stands in for systemd's SIGKILL: nothing after this runs
        sync.fetch = killed
        for _ in range(2):
            with self.assertRaises(KeyboardInterrupt):
                self.main(argv)
        state = sync.read_state(os.path.join(self.inp["runtime_dir"], "state.json"))
        self.assertEqual(state["failures"], 2)
        # The third failure in a row (a normal one) hits the cap.
        self.rows = netbox(("172.22.20.5/16", "x", "02:00:00:00:00:09"))
        sync.fetch = lambda nb, tag: self.rows
        self.assertEqual(self.main(argv), sync.EXIT_NO_RETRY)

    def test_reruns_stop_at_the_deadline(self):
        argv = self.write_inputs(run_deadline=100)
        clock = iter([0, 50, 200, 300, 400, 500, 600])
        orig_mono = sync.monotonic
        sync.monotonic = lambda: next(clock)
        runs = []
        orig_once = sync.sync_once

        def once(*a, **kw):
            runs.append(1)
            pathlib.Path(self.inp["trigger_file"]).write_text(str(len(runs)))  # a webhook during every run
            os.utime(self.inp["trigger_file"], ns=(len(runs) * 10**9 * 1000, len(runs) * 10**9 * 1000))
            return {"reservations": 0, "drift": 0, "changed": False, "wrote": []}
        sync.sync_once = once
        try:
            self.assertEqual(self.main(argv), 0)
        finally:
            sync.monotonic, sync.sync_once = orig_mono, orig_once
        self.assertEqual(len(runs), 2)  # the start (0), one re-run (50), then past 100

    def test_kea_is_up(self):
        for local, up in [("hot-standby", True), ("partner-down", True), ("waiting", True), ("syncing", True),
                          ("terminated", False)]:
            sync.kea_command = lambda sock, cmd, timeout=15, l=local: ha_status(local=l)
            self.assertEqual(sync.kea_is_up("/s"), up, local)
        sync.kea_command = lambda sock, cmd, timeout=15: {}  # no HA section
        self.assertFalse(sync.kea_is_up("/s"))

    def test_main_does_nothing_when_off(self):
        self.assertEqual(self.main(self.write_inputs(enabled=False)), 0)
        self.assertEqual(self.prom()["kea_reservation_sync_enabled"], 0)
        self.assertEqual(self.commands, [])


class Webhook(unittest.TestCase):
    SECRET = b"s" * 40

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.trigger = os.path.join(self.tmp.name, "trigger")
        self.server = hook.serve("127.0.0.1", 0, self.trigger, self.SECRET)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def post(self, body, signature=None, method="POST", headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = dict(headers or {})
        if signature is not None:
            h["X-Hook-Signature"] = signature
        conn.request(method, "/", body=body, headers=h)
        status = conn.getresponse().status
        conn.close()
        return status

    def sign(self, body):
        return hmac.new(self.SECRET, body, hashlib.sha512).hexdigest()

    def test_signature(self):
        body = b'{"event": "updated"}'
        self.assertTrue(hook.valid_signature(self.SECRET, body, self.sign(body)))
        self.assertTrue(hook.valid_signature(self.SECRET, body, " " + self.sign(body).upper() + "\n"))
        self.assertFalse(hook.valid_signature(self.SECRET, body, self.sign(body + b" ")))
        self.assertFalse(hook.valid_signature(self.SECRET, body, None))
        self.assertFalse(hook.valid_signature(self.SECRET, body, ""))
        self.assertFalse(hook.valid_signature(b"", body, self.sign(body)))

    def test_a_valid_hook_touches_the_trigger(self):
        body = b'{"model": "ipaddress"}'
        self.assertEqual(self.post(body, self.sign(body)), 202)
        self.assertTrue(os.path.exists(self.trigger))

    def test_a_bad_signature_is_refused(self):
        body = b"{}"
        self.assertEqual(self.post(body, self.sign(b"other")), 403)
        self.assertFalse(os.path.exists(self.trigger))

    def test_a_missing_signature_is_refused(self):
        self.assertEqual(self.post(b"{}"), 403)
        self.assertFalse(os.path.exists(self.trigger))

    def test_an_oversized_body_is_refused_unread(self):
        body = b"x" * (hook.MAX_BODY + 1)
        self.assertEqual(self.post(body, self.sign(body)), 413)
        self.assertFalse(os.path.exists(self.trigger))

    def test_only_post(self):
        self.assertEqual(self.post(None, method="GET"), 405)
        self.assertEqual(self.post(b"{}", self.sign(b"{}"), method="PUT"), 405)
        self.assertFalse(os.path.exists(self.trigger))

    def test_a_slow_drip_client_is_cut_at_the_deadline(self):
        import socket
        import time
        orig = hook.DEADLINE
        hook.DEADLINE = 1
        try:
            s = socket.create_connection(("127.0.0.1", self.port), timeout=10)
            start = time.monotonic()
            closed = False
            # One header byte every 0.3 s: each read is within the 5 s timeout.
            for ch in b"POST / HTTP/1.1\r\nX-Slow: " + b"a" * 40:
                try:
                    s.sendall(bytes([ch]))
                except OSError:
                    closed = True
                    break
                s.settimeout(0.3)
                try:
                    if s.recv(1) == b"":
                        closed = True
                        break
                except socket.timeout:
                    pass
            s.close()
            self.assertTrue(closed)
            self.assertLess(time.monotonic() - start, 4)
            # The slot is free again: a real hook still works.
            body = b"{}"
            self.assertEqual(self.post(body, self.sign(body)), 202)
        finally:
            hook.DEADLINE = orig

    def test_connections_over_the_cap_are_closed(self):
        import socket
        self.server.slots = threading.BoundedSemaphore(1)
        held = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        try:
            import time
            time.sleep(0.2)  # the server has accepted it and holds the slot
            with self.assertRaises((http.client.HTTPException, OSError)):
                self.post(b"{}", self.sign(b"{}"))
        finally:
            held.close()
        import time
        time.sleep(0.3)
        self.assertEqual(self.post(b"{}", self.sign(b"{}")), 202)

    def test_chunked_is_refused(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("POST", "/", body=iter([b"{}"]), headers={"X-Hook-Signature": self.sign(b"{}")},
                     encode_chunked=True)
        self.assertEqual(conn.getresponse().status, 411)
        conn.close()
        self.assertFalse(os.path.exists(self.trigger))


if __name__ == "__main__":
    unittest.main()
