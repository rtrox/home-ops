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
        "kea_dhcp4_bin": "/bin/true", "kea_user": pwd.getpwuid(os.getuid()).pw_name, "reload_delay": 0, "ha_wait": 0,
        "filter_plugin": str(ROLE / "filter_plugins" / "kea.py"), "trigger_file": os.path.join(tmp, "trigger"),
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


class HA(unittest.TestCase):
    def test_ok_to_reload(self):
        self.assertTrue(sync.ok_to_reload("hot-standby", "hot-standby"))
        self.assertTrue(sync.ok_to_reload("partner-down", "unavailable"))
        self.assertTrue(sync.ok_to_reload(None, None))
        for local, remote in [("hot-standby", "syncing"), ("waiting", "hot-standby"), ("syncing", "ready")]:
            self.assertFalse(sync.ok_to_reload(local, remote))

    def status(self, local, remote):
        return {"high-availability": [{"ha-servers": {"local": {"state": local}, "remote": {"last-state": remote}}}]}

    def test_waits_for_the_partner(self):
        states = iter([("hot-standby", "syncing"), ("hot-standby", "hot-standby")])
        orig = sync.kea_command
        sync.kea_command = lambda sock, cmd, timeout=15: self.status(*next(states))
        clock = iter(range(0, 1000, 5))
        try:
            sync.wait_for_ha("/s", 0, 60, sleep=lambda s: None, now=lambda: next(clock))
        finally:
            sync.kea_command = orig

    def test_gives_up(self):
        orig = sync.kea_command
        sync.kea_command = lambda sock, cmd, timeout=15: self.status("waiting", "hot-standby")
        clock = iter(range(0, 1000, 30))
        try:
            with self.assertRaisesRegex(sync.SyncError, "HA isn't settled"):
                sync.wait_for_ha("/s", 0, 60, sleep=lambda s: None, now=lambda: next(clock))
        finally:
            sync.kea_command = orig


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
    """sync_once with NetBox, Kea's socket and kea-dhcp4 -t faked."""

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
        self.reload_ok = True
        self.args = types.SimpleNamespace(dry_run=False, show_check_output=False)

    def tearDown(self):
        sync.fetch, sync.kea_command = self.orig
        self.tmp.cleanup()

    def fake_kea(self, sock, cmd, timeout=15):
        self.commands.append(cmd)
        if cmd == "config-get":
            return self.kea_running
        if cmd == "status-get":
            return {}
        if cmd == "config-reload":
            if not self.reload_ok:
                raise sync.SyncError("Kea refused config-reload (result 1)")
            self.kea_running = running(self.subnets)
            return {}
        raise AssertionError(cmd)

    def ok_runner(self, argv, **kw):
        # The candidate exists while -t runs and points at the staged files.
        text = pathlib.Path(argv[2]).read_text()
        self.assertNotIn(self.inp["reservations_dir"], text)
        return subprocess.CompletedProcess(argv, 0, "", "")

    def paths(self):
        return {v: kea.kea_reservation_path(self.inp["reservations_dir"], v) for v in self.inp["serve"]}

    def test_a_change_is_written_and_reloaded(self):
        r = sync.sync_once(kea, self.inp, "t", self.args, runner=self.ok_runner)
        self.assertEqual(r, {"reservations": 1, "drift": 1, "changed": True})
        self.assertEqual(self.commands, ["config-get", "status-get", "config-reload", "config-get"])
        self.assertEqual(pathlib.Path(self.paths()["iot"]).read_text(), self.files["iot"])
        self.assertEqual(os.listdir(self.inp["runtime_dir"]), [])  # the stage is gone

    def test_no_change_does_nothing(self):
        for v, p in self.paths().items():
            pathlib.Path(p).write_text(self.files[v])
        self.kea_running = running(self.subnets)
        r = sync.sync_once(kea, self.inp, "t", self.args, runner=self.ok_runner)
        self.assertEqual(r["changed"], False)
        self.assertEqual(self.commands, ["config-get"])

    def test_drift_alone_reloads_without_writing(self):
        for v, p in self.paths().items():
            pathlib.Path(p).write_text(self.files[v])
        r = sync.sync_once(kea, self.inp, "t", self.args, runner=self.ok_runner)
        self.assertTrue(r["changed"])
        self.assertIn("config-reload", self.commands)

    def test_a_rejected_candidate_changes_nothing(self):
        def bad(argv, **kw):
            return subprocess.CompletedProcess(argv, 1, "invalid host identifier value '02:00:00:00:00:01'", "")
        with self.assertRaisesRegex(sync.SyncError, "rejected") as cm:
            sync.sync_once(kea, self.inp, "t", self.args, runner=bad)
        self.assertNotIn("02:00", str(cm.exception))
        self.assertFalse(os.path.exists(self.paths()["iot"]))
        self.assertNotIn("config-reload", self.commands)

    def test_a_refused_reload_puts_the_old_files_back(self):
        pathlib.Path(self.paths()["iot"]).write_text("[]\n")
        self.reload_ok = False
        with self.assertRaisesRegex(sync.SyncError, "previous include files are back"):
            sync.sync_once(kea, self.inp, "t", self.args, runner=self.ok_runner)
        self.assertEqual(pathlib.Path(self.paths()["iot"]).read_text(), "[]\n")
        self.assertFalse(os.path.exists(self.paths()["guest"]))

    def test_dry_run_changes_nothing(self):
        self.args.dry_run = True
        r = sync.sync_once(kea, self.inp, "t", self.args, runner=self.ok_runner)
        self.assertFalse(r["changed"])
        self.assertEqual(self.commands, ["config-get"])
        self.assertFalse(os.path.exists(self.paths()["iot"]))

    def test_netbox_failure_changes_nothing(self):
        def down(nb, tag):
            raise sync.SyncError("NetBox unreachable (/api/ipam/ip-addresses/): ConnectionRefusedError")
        sync.fetch = down
        with self.assertRaises(sync.SyncError):
            sync.sync_once(kea, self.inp, "t", self.args, runner=self.ok_runner)
        self.assertEqual(self.commands, [])

    def test_main_writes_the_metrics(self):
        inp_file = os.path.join(self.tmp.name, "inputs.json")
        pathlib.Path(inp_file).write_text(json.dumps(self.inp))
        token = os.path.join(self.tmp.name, "token")
        pathlib.Path(token).write_text("nbt_x.y\n")
        orig_run = sync.subprocess.run
        sync.subprocess.run = self.ok_runner
        try:
            rc = sync.main(["x", "--inputs", inp_file, "--token-file", token])
        finally:
            sync.subprocess.run = orig_run
        self.assertEqual(rc, 0)
        prev = sync.read_previous(os.path.join(self.inp["metrics_dir"], sync.METRICS_NAME))
        self.assertEqual(prev["kea_reservation_sync_success"], 1)
        self.assertEqual(prev["kea_reservation_sync_reservations"], 1)
        self.assertEqual(prev["kea_reservation_sync_changed_total"], 1)
        self.assertGreater(prev["kea_reservation_sync_last_success_timestamp_seconds"], 0)
        # A failing run keeps the last success and counts what is in place.
        self.rows = netbox(("172.22.20.5/16", "x", "02:00:00:00:00:09"))
        rc = sync.main(["x", "--inputs", inp_file, "--token-file", token])
        self.assertEqual(rc, 1)
        now = sync.read_previous(os.path.join(self.inp["metrics_dir"], sync.METRICS_NAME))
        self.assertEqual(now["kea_reservation_sync_success"], 0)
        self.assertEqual(now["kea_reservation_sync_last_success_timestamp_seconds"],
                         prev["kea_reservation_sync_last_success_timestamp_seconds"])
        self.assertEqual(now["kea_reservation_sync_reservations"], 1)

    def test_main_does_nothing_when_off(self):
        inp_file = os.path.join(self.tmp.name, "inputs.json")
        pathlib.Path(inp_file).write_text(json.dumps(dict(self.inp, enabled=False)))
        self.assertEqual(sync.main(["x", "--inputs", inp_file]), 0)
        prev = sync.read_previous(os.path.join(self.inp["metrics_dir"], sync.METRICS_NAME))
        self.assertEqual(prev["kea_reservation_sync_enabled"], 0)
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

    def test_chunked_is_refused(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("POST", "/", body=iter([b"{}"]), headers={"X-Hook-Signature": self.sign(b"{}")},
                     encode_chunked=True)
        self.assertEqual(conn.getresponse().status, 411)
        conn.close()
        self.assertFalse(os.path.exists(self.trigger))


if __name__ == "__main__":
    unittest.main()
