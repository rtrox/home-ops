"""Tests for routeros-guard.py. Run: python3 -m unittest discover -s .github/scripts -p 'test_*.py'

The plan fixtures are made up (`tofu show -json` shape, no real values)."""

import datetime as dt
import importlib.util
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

_spec = importlib.util.spec_from_file_location("routeros_guard", Path(__file__).with_name("routeros-guard.py"))
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)

ROS = "registry.opentofu.org/terraform-routeros/routeros"
NB = "registry.opentofu.org/e-breuninger/netbox"
DO = "registry.opentofu.org/digitalocean/digitalocean"


def rc(rtype, actions, provider=None, importing=False):
    change = {"actions": actions, "before": {}, "after": {}}
    if importing:
        change["importing"] = {"id": "*1"}
    if provider is None:
        provider = ROS if rtype.startswith("routeros_") else NB
    return {
        "address": f"{rtype}.x",
        "mode": "managed",
        "type": rtype,
        "name": "x",
        "provider_name": provider,
        "change": change,
    }


def plan(*changes, **extra):
    doc = {"format_version": "1.2", "terraform_version": "1.13.12", "resource_changes": list(changes)}
    doc.update(extra)
    return json.dumps(doc)


class NeedsGuard(unittest.TestCase):
    def check(self, text, want):
        got, reason = guard.needs_guard(text)
        self.assertEqual(got, want, reason)

    def test_router_update_is_guarded(self):
        self.check(plan(rc("routeros_ip_firewall_filter", ["update"])), True)

    def test_router_create_delete_replace_forget_are_guarded(self):
        for actions in (["create"], ["delete"], ["delete", "create"], ["create", "delete"], ["forget"]):
            self.check(plan(rc("routeros_ip_address", actions)), True)

    def test_router_imports_only_are_not_guarded(self):
        self.check(plan(rc("routeros_ip_address", ["no-op"], importing=True), rc("routeros_ip_pool", ["no-op"], importing=True)), False)

    def test_import_with_update_is_guarded(self):
        self.check(plan(rc("routeros_ip_address", ["update"], importing=True)), True)

    def test_no_changes(self):
        self.check(plan(), False)
        self.check(json.dumps({"format_version": "1.2"}), False)
        self.check(json.dumps({"format_version": "1.2", "resource_changes": None}), False)

    def test_router_noop_and_read(self):
        self.check(plan(rc("routeros_ip_address", ["no-op"]), rc("routeros_system_resource", ["read"])), False)

    def test_netbox_and_digitalocean_only(self):
        self.check(
            plan(
                rc("netbox_virtual_machine", ["update"]),
                rc("netbox_ip_address", ["create"]),
                rc("digitalocean_firewall", ["delete", "create"], provider=DO),
            ),
            False,
        )

    def test_mixed_is_guarded(self):
        self.check(plan(rc("netbox_virtual_machine", ["update"]), rc("routeros_interface_vlan", ["update"])), True)

    def test_router_provider_with_other_type_prefix_is_guarded(self):
        self.check(plan(rc("something_else", ["update"], provider=ROS)), True)

    def test_deferred_changes_are_guarded(self):
        self.check(plan(deferred_changes=[{"reason": "x"}]), True)

    def test_fails_closed(self):
        for text in (
            "",
            "not json",
            "[]",
            json.dumps({"resource_changes": []}),  # no format_version
            json.dumps({"format_version": "1.2", "resource_changes": "x"}),
            json.dumps({"format_version": "1.2", "resource_changes": ["x"]}),
            json.dumps({"format_version": "1.2", "resource_changes": [{"type": "routeros_ip_address"}]}),
            plan({**rc("routeros_ip_address", ["update"]), "change": {}}),
            plan(rc("routeros_ip_address", [])),
            plan(rc("routeros_ip_address", ["Update"])),
            plan(rc("routeros_ip_address", ["explode"])),
            plan(deferred_changes="x"),
        ):
            with self.subTest(text=text[:60]):
                self.check(text, True)

    def test_unknown_action_on_other_provider_is_ignored(self):
        # Only router resources decide; tf-ci.sh's gate covers the rest.
        self.check(plan(rc("netbox_ip_address", ["explode"])), False)

    def test_cli_exit_codes(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "plan.json")
            Path(p).write_text(plan(rc("routeros_ip_address", ["update"])))
            with redirect_stdout(io.StringIO()):
                self.assertEqual(guard.main(["x", "needs-guard", p]), 0)
            Path(p).write_text(plan(rc("netbox_ip_address", ["update"])))
            with redirect_stdout(io.StringIO()):
                self.assertEqual(guard.main(["x", "needs-guard", p]), 1)
                self.assertEqual(guard.main(["x", "needs-guard", os.path.join(d, "missing.json")]), 0)


class Clock(unittest.TestCase):
    def test_iso(self):
        self.assertEqual(guard.parse_clock("2026-12-17", "14:05:09"), dt.datetime(2026, 12, 17, 14, 5, 9))

    def test_old_format(self):
        self.assertEqual(guard.parse_clock("dec/17/2026", "14:05:09"), dt.datetime(2026, 12, 17, 14, 5, 9))

    def test_bad(self):
        for d, t in (("", "14:00:00"), ("2026-13-01", "14:00:00"), ("2026-12-17", "25:00:00"), (None, "1")):
            with self.assertRaises(guard.GuardError):
                guard.parse_clock(d, t)

    def test_fire_at_rolls_over_midnight_and_year(self):
        self.assertEqual(guard.fire_at(dt.datetime(2026, 12, 31, 23, 55, 30)), ("2027-01-01", "00:05:30"))
        self.assertEqual(guard.fire_at(dt.datetime(2026, 12, 17, 14, 0, 0)), ("2026-12-17", "14:10:00"))


class Script(unittest.TestCase):
    def test_password_is_alphanumeric_and_fresh(self):
        a, b = guard.backup_password(), guard.backup_password()
        self.assertNotEqual(a, b)
        self.assertEqual(len(a), 40)
        self.assertTrue(a.isalnum())

    def test_script_loads_the_backup(self):
        s = guard.revert_script("abc123")
        self.assertIn('/system/backup/load name=tf-guard password="abc123"', s)


class FakeRouter(guard.Router):
    """A router in memory: the scheduler and file menus, and the clock."""

    def __init__(self, entries=None, backup=None):
        self.site = "apartment"
        self.redact = ["userpass"]
        self.sched = list(entries or [])
        self.file = backup
        self.calls = []
        self.fail_delete = 0
        self.saved_password = None
        self.on_event = None

    def call(self, method, path, body=None, query=None):
        self.calls.append((method, path))
        if method == "GET" and path == "/system/scheduler":
            return [{k: v for k, v in e.items() if k != "on-event"} for e in self.sched]
        if method == "GET" and path == "/file":
            return [self.file] if self.file else []
        if method == "GET" and path == "/system/clock":
            return {"date": "2026-12-17", "time": "23:55:00"}
        if method == "POST" and path == "/system/backup/save":
            self.saved_password = body["password"]
            self.file = {".id": "*9", "name": "tf-guard.backup", "last-modified": f"t{len(self.calls)}"}
            return []
        if method == "PUT" and path == "/system/scheduler":
            self.on_event = body["on-event"]
            self.sched.append(
                {
                    ".id": "*A",
                    "name": body["name"],
                    "next-run": f"{body['start-date']} {body['start-time']}",
                    "run-count": "0",
                    "disabled": "false",
                    "policy": body["policy"],
                    "on-event": body["on-event"],
                }
            )
            return {".id": "*A"}
        if method == "DELETE" and path.startswith("/system/scheduler/"):
            rid = path.rsplit("/", 1)[1]
            self.sched = [e for e in self.sched if e[".id"] != rid]
            if self.fail_delete:
                self.fail_delete -= 1
                raise guard.GuardError("apartment: DELETE failed: timed out")
            return None
        raise AssertionError(f"unexpected call {method} {path}")


class ArmDisarm(unittest.TestCase):
    def setUp(self):
        guard.DISARM_PAUSE = 0

    def test_arm_then_disarm(self):
        r = FakeRouter(backup={".id": "*9", "name": "tf-guard.backup", "last-modified": "old"})
        out = io.StringIO()
        with redirect_stdout(out):
            guard.arm_one(r)
        e = r.sched[0]
        self.assertEqual(e["name"], "tf-guard-revert")
        self.assertEqual(e["next-run"], "2026-12-18 00:05:00")
        self.assertEqual(e["policy"], guard.POLICY)
        self.assertIn(r.saved_password, r.on_event)
        # Nothing printed carries the backup password or the script.
        self.assertNotIn(r.saved_password, out.getvalue())
        self.assertNotIn("backup/load", out.getvalue())
        with redirect_stdout(io.StringIO()):
            guard.disarm_one(r)
        self.assertEqual(r.sched, [])

    def test_arm_refuses_an_existing_entry(self):
        r = FakeRouter(entries=[{".id": "*1", "name": "tf-guard-revert", "run-count": "0"}])
        with self.assertRaisesRegex(guard.GuardError, "already exists"):
            guard.arm_one(r)
        self.assertNotIn(("POST", "/system/backup/save"), r.calls)

    def test_arm_fails_when_the_backup_did_not_change(self):
        r = FakeRouter(backup={".id": "*9", "name": "tf-guard.backup", "last-modified": "same"})

        def save_noop(method, path, body=None, query=None, _orig=r.call):
            if path == "/system/backup/save":
                return []
            return _orig(method, path, body, query)

        r.call = save_noop
        with self.assertRaisesRegex(guard.GuardError, "did not change"):
            guard.arm_one(r)
        self.assertEqual(r.sched, [])

    def test_disarm_when_entry_missing_fails(self):
        r = FakeRouter()
        with self.assertRaisesRegex(guard.GuardError, "not on the router"):
            guard.disarm_one(r)

    def test_disarm_when_already_fired_fails(self):
        r = FakeRouter(entries=[{".id": "*1", "name": "tf-guard-revert", "run-count": "1"}])
        with self.assertRaisesRegex(guard.GuardError, "already run"):
            guard.disarm_one(r)
        self.assertNotIn("DELETE", [m for m, _ in r.calls])

    def test_disarm_survives_a_lost_delete_reply(self):
        r = FakeRouter(entries=[{".id": "*1", "name": "tf-guard-revert", "run-count": "0"}])
        r.fail_delete = 1
        with redirect_stdout(io.StringIO()):
            guard.disarm_one(r)
        self.assertEqual(r.sched, [])

    def test_disarm_gives_up_when_the_entry_stays(self):
        r = FakeRouter(entries=[{".id": "*1", "name": "tf-guard-revert", "run-count": "0"}])

        def stuck(method, path, body=None, query=None, _orig=r.call):
            if method == "DELETE":
                raise guard.GuardError("apartment: DELETE failed: HTTP 500 not enough permissions")
            return _orig(method, path, body, query)

        r.call = stuck
        with self.assertRaisesRegex(guard.GuardError, "not enough permissions"):
            guard.disarm_one(r)
        self.assertEqual(len(r.sched), 1)


class Sites(unittest.TestCase):
    def write(self, d, conf):
        Path(d, "_routeros_guard.json").write_text(json.dumps(conf))

    def test_missing_password_fails_without_printing_values(self):
        with tempfile.TemporaryDirectory() as d:
            self.write(d, {"sites": {"apartment": {"url": "https://172.20.0.1", "ca": "ca.pem", "user": "tf-apply", "password_env": "GUARD_TEST_PW"}}})
            os.environ["GUARD_TEST_PW"] = json.dumps({"house": "fakepassword"})
            try:
                err = io.StringIO()
                with redirect_stderr(err):
                    self.assertEqual(guard.main(["x", "arm", d]), 2)
                self.assertNotIn("fakepassword", err.getvalue())
            finally:
                del os.environ["GUARD_TEST_PW"]

    def test_missing_file(self):
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()):
            self.assertEqual(guard.main(["x", "disarm", d]), 2)


if __name__ == "__main__":
    unittest.main()
