"""Tests for routeros-guard.py. Run: python3 -m unittest discover -s .github/scripts -p 'test_*.py'

The plan fixtures are made up (`tofu show -json` shape, no real values)."""

import datetime as dt
import importlib.util
import io
import json
import os
import re
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

_spec = importlib.util.spec_from_file_location("routeros_guard", Path(__file__).with_name("routeros-guard.py"))
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)

ROS = "registry.opentofu.org/terraform-routeros/routeros"
RUN = "00000000deadbeef"
MINE = f"network stack apply guard: ... (run {RUN})"
THEIR_RUN = "0123456789abcdef"
THEIRS = f"network stack apply guard: ... (run {THEIR_RUN})"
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
                self.assertEqual(guard.main(["x", "needs-guard", p]), 10)
                self.assertEqual(guard.main(["x", "needs-guard", os.path.join(d, "missing.json")]), 0)

    def test_non_utf8_input_is_guarded(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "plan.json")
            Path(p).write_bytes(b'{"format_version": "1.2", "x": "\xff\xfe"}')
            with redirect_stdout(io.StringIO()):
                self.assertEqual(guard.main(["x", "needs-guard", p]), 0)

    def test_exception_in_is_router_change_is_guarded(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "plan.json")
            Path(p).write_text(plan(rc("netbox_ip_address", ["update"])))
            orig = guard.is_router_change
            guard.is_router_change = lambda rc: 1 / 0
            try:
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(guard.main(["x", "needs-guard", p]), 0)
            finally:
                guard.is_router_change = orig

    def test_import_failure_is_guarded(self):
        # needs-guard in a fresh interpreter whose `ssl` can't be imported (and
        # with python's isolated mode, as the callers run it): still guard or
        # no guard on the plan, never a bare exit 1.
        import subprocess, sys
        script = str(Path(__file__).with_name("routeros-guard.py"))
        with tempfile.TemporaryDirectory() as d:
            Path(d, "ssl.py").write_text("raise ImportError('broken')\n")
            p = os.path.join(d, "plan.json")
            Path(p).write_text(plan(rc("netbox_ip_address", ["update"])))
            env = {**os.environ, "PYTHONPATH": d}
            r = subprocess.run([sys.executable, script, "needs-guard", p], env=env, capture_output=True)
            self.assertEqual(r.returncode, 10, r.stderr)
            # a broken stdlib module the script needs at import time: rc != 10
            Path(d, "base64.py").write_text("raise ImportError('broken')\n")
            r = subprocess.run([sys.executable, script, "needs-guard", p], env=env, capture_output=True)
            self.assertNotEqual(r.returncode, 10)
            self.assertNotEqual(r.returncode, 2)


def with_config(change, key):
    """A plan whose configuration maps the change's address to provider key."""
    return json.loads(
        plan(
            change,
            configuration={"root_module": {"resources": [{"address": change["address"].split("[")[0], "provider_config_key": key}]}},
        )
    )


class Aliases(unittest.TestCase):
    def code(self, doc, sites=("apartment",)):
        return guard.classify(json.dumps(doc), set(sites))[0]

    def test_listed_alias_is_guarded(self):
        self.assertEqual(self.code(with_config(rc("routeros_ip_address", ["update"]), "routeros.apartment")), 0)

    def test_unlisted_alias_is_refused(self):
        self.assertEqual(self.code(with_config(rc("routeros_ip_address", ["update"]), "routeros.house")), 2)

    def test_default_provider_is_refused(self):
        self.assertEqual(self.code(with_config(rc("routeros_ip_address", ["update"]), "routeros")), 2)

    def test_unresolvable_provider_is_refused(self):
        self.assertEqual(self.code(json.loads(plan(rc("routeros_ip_address", ["update"])))), 2)

    def test_indexed_address_resolves(self):
        c = rc("routeros_ip_address", ["update"])
        c["address"] = "routeros_ip_address.x[0]"
        self.assertEqual(self.code(with_config(c, "routeros.apartment")), 0)

    def orphan(self, actions, reason=None, listed="apartment"):
        c = rc("routeros_ip_address", actions)
        if reason:
            c["action_reason"] = reason
        return {
            **json.loads(plan(c)),
            "configuration": {
                # As OpenTofu emits it: the implied unaliased provider (no
                # expressions) next to the configured alias.
                "provider_config": {
                    "routeros": {"name": "routeros", "full_name": ROS},
                    f"routeros.{listed}": {"name": "routeros", "alias": listed, "full_name": ROS, "expressions": {"hosturl": {}}},
                },
                "root_module": {"resources": []},
            },
        }

    def test_orphan_delete_and_forget_on_a_listed_provider_are_guarded(self):
        self.assertEqual(self.code(self.orphan(["delete"], "delete_because_no_resource_config")), 0)
        self.assertEqual(self.code(self.orphan(["forget"])), 0)

    def test_orphan_with_a_real_default_provider_is_refused(self):
        d = self.orphan(["delete"])
        d["configuration"]["provider_config"]["routeros"]["expressions"] = {"hosturl": {}}
        self.assertEqual(self.code(d), 2)

    def test_orphan_on_the_shape_of_a_real_plan(self):
        # Shape of real `tofu show -json` output (checked with a stand-in
        # provider): implied default entry first, then the alias, which has
        # no `expressions` in this fixture.
        d = self.orphan(["delete"], "delete_because_no_resource_config")
        d["configuration"]["provider_config"] = {
            "routeros": {"name": "routeros", "full_name": ROS},
            "routeros.apartment": {"name": "routeros", "full_name": ROS, "alias": "apartment"},
        }
        self.assertEqual(self.code(d), 0)

    def test_orphan_with_an_unlisted_provider_is_refused(self):
        self.assertEqual(self.code(self.orphan(["delete"], "delete_because_no_resource_config", listed="house")), 2)

    def test_orphan_with_no_provider_config_is_refused(self):
        d = self.orphan(["delete"])
        d["configuration"]["provider_config"] = {}
        self.assertEqual(self.code(d), 2)

    def test_noop_with_unlisted_alias_is_fine(self):
        self.assertEqual(self.code(with_config(rc("routeros_ip_address", ["no-op"]), "routeros.house")), 10)

    def test_cli_refuse_exit_code(self):
        with tempfile.TemporaryDirectory() as d:
            p, g = os.path.join(d, "plan.json"), os.path.join(d, "g.json")
            Path(p).write_text(json.dumps(with_config(rc("routeros_ip_address", ["update"]), "routeros.house")))
            Path(g).write_text(json.dumps({"sites": {"apartment": {}}}))
            with redirect_stdout(io.StringIO()):
                self.assertEqual(guard.main(["x", "needs-guard", p, g]), 2)
                self.assertEqual(guard.main(["x", "needs-guard", p, os.path.join(d, "missing")]), 0)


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
    def test_on_event_runs_the_restore_script(self):
        self.assertEqual(guard.revert_script(), "/system/script/run tf-guard-restore")

    def test_expected_sources(self):
        self.assertEqual(
            guard.SCRIPT_SOURCES["tf-guard-backup"],
            ':if ([:len [/system/scheduler/find where name="tf-guard-revert"]] > 0) do='
            '{:error "tf-guard-backup: refused, the guard is armed"}; '
            "/system/backup/save name=tf-guard dont-encrypt=yes",
        )
        self.assertEqual(
            guard.SCRIPT_SOURCES["tf-guard-restore"],
            ':if ([:len [/system/scheduler/find where name="tf-guard-revert" disabled=no]] = 0) do='
            '{:error "tf-guard-restore: refused, the guard is not armed"}; '
            ':log warning "tf-guard-revert: restoring the backup taken before the last apply"; '
            '/system/backup/load name=tf-guard password=""',
        )

    def test_readme_commands_unescape_to_the_sources(self):
        text = (Path(__file__).parents[2] / "terraform/stacks/network/README.md").read_text()
        for name, src in guard.SCRIPT_SOURCES.items():
            for verb in (f"add name={name}", f"set {name}"):
                m = re.search(rf'^/system/script/{verb} .*? source="(.*)"$', text, re.M)
                self.assertIsNotNone(m, verb)
                got = m.group(1).replace('\\"', '"')
                self.assertEqual(got, src, verb)
                pol = re.search(rf"^/system/script/{verb} .*? policy=(\S+) ", text, re.M).group(1)
                self.assertEqual(set(pol.split(",")), guard.SCRIPT_POLICY, verb)


def good_scripts():
    base = {
        "owner": "admin",
        "policy": "ftp,reboot,read,write,policy,test,sensitive",
        "dont-require-permissions": "true",
        "invalid": "false",
    }
    return [
        dict(base, **{".id": "*S1", "name": "tf-guard-backup", "source": guard.SCRIPT_SOURCES["tf-guard-backup"]}),
        dict(base, **{".id": "*S2", "name": "tf-guard-restore", "source": guard.SCRIPT_SOURCES["tf-guard-restore"]}),
    ]


class FakeRouter(guard.Router):
    """A router in memory: the scheduler and file menus, and the clock."""

    def __init__(self, entries=None, backup=None, scripts=None):
        self.scripts = good_scripts() if scripts is None else scripts
        self.others = []
        self.site = "apartment"
        self.redact = ["userpass"]
        self.sched = list(entries or [])
        self.file = backup
        self.calls = []
        self.fail_delete = 0
        self.ran = []
        self.on_event = None

    def call(self, method, path, body=None, query=None):
        self.calls.append((method, path))
        if method == "GET" and path == "/system/scheduler":
            return [{k: v for k, v in e.items() if k != "on-event"} for e in self.sched]
        if method == "GET" and path == "/file" and query.get(".proplist") == "name,type":
            return [{"name": n} for n in self.others + (["tf-guard.backup"] if self.file else [])]
        if method == "GET" and path == "/file":
            return [self.file] if self.file else []
        if method == "GET" and path == "/system/resource":
            self.up = getattr(self, "up", [1000])
            return {"uptime": f"{self.up.pop(0) if len(self.up) > 1 else self.up[0]}s"}
        if method == "GET" and path == "/system/clock":
            return {"date": "2026-12-17", "time": "23:55:00"}
        if method == "GET" and path == "/system/script":
            return [dict(x) for x in self.scripts if x["name"] == query["name"]]
        if method == "POST" and path == "/system/script/run":
            self.ran.append(body[".id"])
            if body[".id"] != "*S1":
                raise AssertionError("only the backup script may run during arm")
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
                    "comment": body["comment"],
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
        self.slept = []
        orig = guard.time.sleep
        guard.time.sleep = self.slept.append
        self.addCleanup(setattr, guard.time, "sleep", orig)

    def test_arm_then_disarm(self):
        r = FakeRouter(backup={".id": "*9", "name": "tf-guard.backup", "last-modified": "old"})
        out = io.StringIO()
        with redirect_stdout(out):
            guard.arm_one(r, RUN)
        e = r.sched[0]
        self.assertEqual(e["name"], "tf-guard-revert")
        self.assertEqual(e["next-run"], "2026-12-18 00:05:00")
        self.assertEqual(e["policy"], guard.POLICY)
        self.assertEqual(r.on_event, "/system/script/run tf-guard-restore")
        self.assertEqual(r.ran, ["*S1"])
        self.assertNotIn(("POST", "/system/backup/save"), r.calls)
        # Nothing printed carries a script's source.
        self.assertNotIn("backup/load", out.getvalue())
        with redirect_stdout(io.StringIO()):
            guard.disarm_one(r, RUN)
        self.assertEqual(r.sched, [])

    def test_arm_refuses_an_existing_entry(self):
        r = FakeRouter(entries=[{".id": "*1", "name": "tf-guard-revert", "run-count": "0", "comment": MINE}])
        with self.assertRaisesRegex(guard.GuardError, "already exists"):
            guard.arm_one(r, RUN)
        self.assertNotIn(("POST", "/system/script/run"), r.calls)

    def refused(self, scripts, pattern):
        r = FakeRouter(scripts=scripts, backup={".id": "*9", "name": "tf-guard.backup", "last-modified": "old"})
        with self.assertRaisesRegex(guard.GuardError, pattern) as cm:
            guard.arm_one(r, RUN)
        # Nothing saved, nothing scheduled, no source in the message.
        self.assertNotIn(("POST", "/system/script/run"), r.calls)
        self.assertNotIn(("PUT", "/system/scheduler"), r.calls)
        self.assertNotIn("/system/backup", str(cm.exception))

    def test_arm_refuses_a_missing_script(self):
        for i in (0, 1):
            sc = good_scripts()
            del sc[i]
            self.refused(sc, "exactly once, found 0")

    def test_arm_refuses_a_duplicate_script(self):
        sc = good_scripts()
        sc.append(dict(sc[0], **{".id": "*S3"}))
        self.refused(sc, "exactly once, found 2")

    def test_arm_refuses_a_changed_source(self):
        for i in (0, 1):
            sc = good_scripts()
            sc[i]["source"] += "; /user remove admin"
            self.refused(sc, "wrong: source")

    def test_arm_refuses_when_permissions_are_required(self):
        for i in (0, 1):
            sc = good_scripts()
            sc[i]["dont-require-permissions"] = "false"
            self.refused(sc, "wrong: dont-require-permissions")

    def test_arm_refuses_a_script_owned_by_the_write_user(self):
        sc = good_scripts()
        sc[1]["owner"] = "tf-apply"
        self.refused(sc, "wrong: owner")

    def test_arm_refuses_a_missing_policy(self):
        for missing in ("read", "write", "reboot", "sensitive", "policy"):
            sc = good_scripts()
            sc[0]["policy"] = ",".join(p for p in sc[0]["policy"].split(",") if p != missing)
            self.refused(sc, "wrong: policy")

    def test_arm_refuses_an_extra_policy(self):
        sc = good_scripts()
        sc[0]["policy"] += ",api"
        self.refused(sc, "wrong: policy")

    def test_policy_order_is_ignored(self):
        sc = good_scripts()
        sc[0]["policy"] = "sensitive,test,policy,write,read,reboot,ftp"
        r = FakeRouter(scripts=sc)
        with redirect_stdout(io.StringIO()):
            guard.arm_one(r, RUN)

    def test_policy_with_spaces_fails_closed(self):
        sc = good_scripts()
        sc[1]["policy"] = "ftp, reboot, read, write, policy, test, sensitive"
        self.refused(sc, "wrong: policy")

    def test_flag_forms_that_pass(self):
        for flag in ("yes", "true", True):
            sc = good_scripts()
            sc[0]["dont-require-permissions"] = flag
            sc[1]["dont-require-permissions"] = flag
            with redirect_stdout(io.StringIO()):
                guard.arm_one(FakeRouter(scripts=sc), RUN)

    def test_flag_forms_that_fail(self):
        for flag in ("no", "false", False, None, ""):
            sc = good_scripts()
            sc[0]["dont-require-permissions"] = flag
            self.refused(sc, "wrong: dont-require-permissions")

    def test_missing_invalid_key_fails_closed(self):
        sc = good_scripts()
        del sc[1]["invalid"]
        self.refused(sc, "wrong: invalid")

    def test_another_owner_passes_only_when_the_rest_is_right(self):
        sc = good_scripts()
        sc[0]["owner"] = sc[1]["owner"] = "someone-else"
        with redirect_stdout(io.StringIO()):
            guard.arm_one(FakeRouter(scripts=sc), RUN)
        sc = good_scripts()
        sc[0]["owner"] = "someone-else"
        sc[0]["dont-require-permissions"] = "false"
        self.refused(sc, "wrong: dont-require-permissions")

    def test_script_list_that_is_not_a_list(self):
        for bad in ({"message": "x"}, None, [1]):
            r = FakeRouter()
            orig = r.call

            def odd(method, path, body=None, query=None, _o=orig, _b=bad):
                if path == "/system/script":
                    return _b
                return _o(method, path, body, query)

            r.call = odd
            with self.assertRaisesRegex(guard.GuardError, "unexpected shape"):
                guard.arm_one(r, RUN)
            self.assertNotIn(("PUT", "/system/scheduler"), r.calls)

    def test_a_refused_backup_run_aborts_before_the_entry(self):
        r = FakeRouter(backup={".id": "*9", "name": "tf-guard.backup", "last-modified": "old"})
        orig = r.call

        def refuse(method, path, body=None, query=None):
            if path == "/system/script/run":
                raise guard.GuardError("apartment: POST /system/script/run failed: HTTP 400 refused")
            return orig(method, path, body, query)

        r.call = refuse
        with self.assertRaisesRegex(guard.GuardError, "HTTP 400"):
            guard.arm_one(r, RUN)
        self.assertNotIn(("PUT", "/system/scheduler"), r.calls)
        self.assertEqual(r.sched, [])

    def test_arm_refuses_other_backup_files(self):
        r = FakeRouter(backup={".id": "*9", "name": "tf-guard.backup", "last-modified": "old"})
        r.others = ["old-config.backup", "notes.txt"]
        with self.assertRaisesRegex(guard.GuardError, "1 other backup file") as cm:
            guard.arm_one(r, RUN)
        self.assertNotIn("old-config", str(cm.exception))
        self.assertNotIn(("POST", "/system/script/run"), r.calls)
        self.assertNotIn(("PUT", "/system/scheduler"), r.calls)

    def test_other_backups_are_counted_by_case_and_type(self):
        for name, typ in (("OLD.BACKUP", "backup"), ("auto-before-reset.backup", "backup"), ("renamed.bak", "backup")):
            r = FakeRouter(backup={".id": "*9", "name": "tf-guard.backup", "last-modified": "old"})
            orig = r.call

            def files(method, path, body=None, query=None, _o=orig, _n=name, _t=typ):
                if path == "/file" and query.get(".proplist") == "name,type":
                    return [{"name": "tf-guard.backup", "type": "backup"}, {"name": _n, "type": _t}]
                return _o(method, path, body, query)

            r.call = files
            with self.assertRaisesRegex(guard.GuardError, "1 other backup.*auto-before-reset"):
                guard.arm_one(r, RUN)
            self.assertNotIn(("POST", "/system/script/run"), r.calls)

    def test_after_record_without_timestamps_fails_closed(self):
        for before in (None, {".id": "*9", "name": "tf-guard.backup", "last-modified": "old"}):
            r = FakeRouter(backup=before)
            orig = r.call

            def save(method, path, body=None, query=None, _o=orig, _r=r):
                if path == "/system/script/run":
                    _r.file = {".id": "*9", "name": "tf-guard.backup"}
                    return []
                return _o(method, path, body, query)

            r.call = save
            with self.assertRaisesRegex(guard.GuardError, "no timestamp"):
                guard.arm_one(r, RUN)
            self.assertEqual(r.sched, [])

    def test_other_non_backup_files_are_fine(self):
        r = FakeRouter(backup={".id": "*9", "name": "tf-guard.backup", "last-modified": "old"})
        r.others = ["notes.txt", "x.rsc"]
        with redirect_stdout(io.StringIO()):
            guard.arm_one(r, RUN)

    def test_file_list_that_is_not_a_list(self):
        r = FakeRouter()
        orig = r.call

        def odd(method, path, body=None, query=None):
            if path == "/file" and query.get(".proplist") == "name,type":
                return {"x": 1}
            return orig(method, path, body, query)

        r.call = odd
        with self.assertRaisesRegex(guard.GuardError, "unexpected shape"):
            guard.arm_one(r, RUN)

    def test_a_before_record_without_timestamps_fails_closed(self):
        r = FakeRouter(backup={".id": "*9", "name": "tf-guard.backup"})
        with self.assertRaisesRegex(guard.GuardError, "did not change"):
            guard.arm_one(r, RUN)
        self.assertEqual(r.sched, [])

    def test_arm_refuses_an_invalid_script(self):
        sc = good_scripts()
        sc[1]["invalid"] = "true"
        self.refused(sc, "wrong: invalid")

    def test_arm_fails_when_the_backup_did_not_change(self):
        r = FakeRouter(backup={".id": "*9", "name": "tf-guard.backup", "last-modified": "same"})

        def save_noop(method, path, body=None, query=None, _orig=r.call):
            if path == "/system/script/run":
                return []
            return _orig(method, path, body, query)

        r.call = save_noop
        with self.assertRaisesRegex(guard.GuardError, "did not change"):
            guard.arm_one(r, RUN)
        self.assertEqual(r.sched, [])

    def test_disarm_when_entry_missing_fails(self):
        r = FakeRouter()
        with self.assertRaisesRegex(guard.GuardError, "not on the router"):
            guard.disarm_one(r, RUN)

    def test_disarm_when_already_fired_fails(self):
        r = FakeRouter(entries=[{".id": "*1", "name": "tf-guard-revert", "run-count": "1", "comment": MINE}])
        with self.assertRaisesRegex(guard.GuardError, "already run"):
            guard.disarm_one(r, RUN)
        self.assertNotIn("DELETE", [m for m, _ in r.calls])

    def test_disarm_survives_a_lost_delete_reply(self):
        r = FakeRouter(entries=[{".id": "*1", "name": "tf-guard-revert", "run-count": "0", "comment": MINE}])
        r.fail_delete = 1
        with redirect_stdout(io.StringIO()):
            guard.disarm_one(r, RUN)
        self.assertEqual(r.sched, [])

    def test_disarm_fails_loudly_when_the_router_rebooted(self):
        r = FakeRouter(entries=[{".id": "*1", "name": "tf-guard-revert", "run-count": "0", "comment": MINE}])
        r.up = [5000, 20]  # uptime at start, then after the revert's reboot
        with self.assertRaisesRegex(guard.GuardError, "THE REVERT FIRED"):
            guard.disarm_one(r, RUN)

    def test_disarm_near_the_fire_time_waits_and_rechecks(self):
        r = FakeRouter(entries=[{".id": "*1", "name": "tf-guard-revert", "run-count": "0", "comment": MINE, "next-run": "2026-12-17 23:55:30"}])
        r.up = [5000, 20]
        with self.assertRaisesRegex(guard.GuardError, "THE REVERT FIRED"):
            guard.disarm_one(r, RUN)
        self.assertTrue(self.slept and self.slept[-1] >= 90)

    def test_disarm_far_from_the_fire_time_does_not_wait(self):
        r = FakeRouter(entries=[{".id": "*1", "name": "tf-guard-revert", "run-count": "0", "comment": MINE, "next-run": "2026-12-18 00:05:00"}])
        with redirect_stdout(io.StringIO()):
            guard.disarm_one(r, RUN)
        self.assertEqual(self.slept, [])

    def test_disarm_near_fire_time_unreachable_says_may_have_fired(self):
        r = FakeRouter(entries=[{".id": "*1", "name": "tf-guard-revert", "run-count": "0", "comment": MINE, "next-run": "2026-12-17 23:55:10"}])
        orig = r.call
        state = {"up": 0}

        def down(method, path, body=None, query=None):
            if path == "/system/resource":
                state["up"] += 1
                if state["up"] > 1:
                    raise guard.GuardError("apartment: GET failed: timed out")
            return orig(method, path, body, query)

        r.call = down
        with self.assertRaisesRegex(guard.GuardError, "may have fired"):
            guard.disarm_one(r, RUN)

    def test_uptime_forms(self):
        self.assertEqual(guard.parse_uptime("1w2d3h4m5s"), 604800 + 2 * 86400 + 3 * 3600 + 245)
        self.assertEqual(guard.parse_uptime("45s"), 45)
        for bad in ("", "03:04:05", "5ms", None):
            with self.assertRaises(guard.GuardError):
                guard.parse_uptime(bad)

    def test_disarm_only_deletes_the_entry_by_name(self):
        r = FakeRouter(entries=[{".id": "*1", "name": "other", "run-count": "0"}, {".id": "*2", "name": "tf-guard-revert", "run-count": "0", "comment": MINE}])
        orig = r.call

        def listing(method, path, body=None, query=None):
            if method == "GET" and path == "/system/scheduler":
                return [{k: v for k, v in e.items() if k != "on-event"} for e in r.sched]
            return orig(method, path, body, query)

        r.call = listing
        with redirect_stdout(io.StringIO()):
            try:
                guard.disarm_one(r, RUN)
            except guard.GuardError:
                pass
        self.assertEqual([m for m in r.calls if m[0] == "DELETE"], [("DELETE", "/system/scheduler/*2")])

    def test_arm_failure_after_put_removes_the_entry(self):
        r = FakeRouter()
        orig = r.call
        state = {"n": 0}

        def flaky(method, path, body=None, query=None):
            if method == "GET" and path == "/system/scheduler":
                state["n"] += 1
                if state["n"] == 2:  # the post-PUT verification
                    raise guard.GuardError("apartment: GET failed: timed out")
            return orig(method, path, body, query)

        r.call = flaky
        with self.assertRaisesRegex(guard.GuardError, "timed out") as cm:
            guard.arm_one(r, RUN)
        self.assertNotIn("WILL FIRE", str(cm.exception))
        self.assertEqual(r.sched, [])

    def test_arm_failure_with_failed_cleanup_is_loud(self):
        r = FakeRouter()
        orig = r.call

        def broken(method, path, body=None, query=None):
            if method == "PUT":
                orig(method, path, body, query)
                raise guard.GuardError("apartment: PUT failed: timed out")
            if method == "DELETE":
                raise guard.GuardError("apartment: DELETE failed: timed out")
            return orig(method, path, body, query)

        r.call = broken
        with self.assertRaisesRegex(guard.GuardError, "THE REVERT WILL FIRE at 2026-12-18 00:05:00"):
            guard.arm_one(r, RUN)

    def racing(self, name_taken=True):
        """A router where another run's entry lands just before our PUT."""
        r = FakeRouter(backup={".id": "*9", "name": "tf-guard.backup", "last-modified": "old"})
        theirs = {
            ".id": "*W",
            "name": "tf-guard-revert",
            "next-run": "2026-12-18 00:05:00",
            "run-count": "0",
            "disabled": "false",
            "policy": guard.POLICY,
            "comment": THEIRS,
        }
        orig = r.call

        def call(method, path, body=None, query=None):
            if method == "PUT" and path == "/system/scheduler":
                r.sched.append(theirs)
                if name_taken:
                    raise guard.GuardError("apartment: PUT /system/scheduler failed: HTTP 400 already have such name")
            return orig(method, path, body, query)

        r.call = call
        return r, theirs

    def test_losing_a_race_keeps_the_winners_entry(self):
        r, theirs = self.racing()
        with self.assertRaisesRegex(guard.GuardError, "already have such name") as cm:
            guard.arm_one(r, RUN)
        self.assertEqual(r.sched, [theirs])
        self.assertNotIn("DELETE", [m for m, _ in r.calls])
        # Nothing tells the operator to remove the winner's entry.
        self.assertNotIn("remove", str(cm.exception).lower())
        # The winner can still disarm.
        with redirect_stdout(io.StringIO()):
            guard.disarm_one(r, THEIR_RUN)
        self.assertEqual(r.sched, [])

    def test_two_entries_remove_only_our_own(self):
        r, theirs = self.racing(name_taken=False)
        with self.assertRaisesRegex(guard.GuardError, "expected one .* found 2"):
            guard.arm_one(r, RUN)
        self.assertEqual(r.sched, [theirs])

    def test_a_put_that_leaves_only_another_runs_entry_is_refused(self):
        r, theirs = self.racing()
        inner = r.call

        def silent(method, path, body=None, query=None):
            try:
                return inner(method, path, body, query)
            except guard.GuardError:
                return None

        r.call = silent
        with self.assertRaisesRegex(guard.GuardError, "not this run's"):
            guard.arm_one(r, RUN)
        self.assertEqual(r.sched, [theirs])

    def test_the_entry_carries_the_run_id(self):
        r = FakeRouter(backup={".id": "*9", "name": "tf-guard.backup", "last-modified": "old"})
        out = io.StringIO()
        with redirect_stdout(out):
            guard.arm_one(r, RUN)
        self.assertTrue(r.sched[0]["comment"].endswith(f"(run {RUN})"))
        self.assertIn(f"(run {RUN})", out.getvalue())

    def test_a_lost_comment_is_refused_and_cleaned_up(self):
        for comment in (None, "network stack apply guard: cut sho"):
            r = FakeRouter(backup={".id": "*9", "name": "tf-guard.backup", "last-modified": "old"})
            orig = r.call

            def drop(method, path, body=None, query=None, _o=orig, _r=r, _c=comment):
                got = _o(method, path, body, query)
                if method == "PUT":
                    del _r.sched[0]["comment"]
                    if _c:
                        _r.sched[0]["comment"] = _c
                return got

            r.call = drop
            with self.assertRaisesRegex(guard.GuardError, "did not keep its comment"):
                guard.arm_one(r, RUN)
            self.assertEqual(r.sched, [])

    def test_an_unanswered_put_with_no_entry_warns_it_may_land(self):
        r = FakeRouter()
        orig = r.call

        def lost(method, path, body=None, query=None):
            if method == "PUT":
                raise guard.NoAnswer("apartment: PUT failed: timed out")
            return orig(method, path, body, query)

        r.call = lost
        with self.assertRaisesRegex(guard.GuardError, rf"may still land.*\(run {RUN}\)"):
            guard.arm_one(r, RUN)

    def disarm_race(self, lost_reply):
        """Another run arms right after our DELETE lands."""
        mine = {".id": "*1", "name": "tf-guard-revert", "run-count": "0", "comment": MINE, "next-run": "2026-12-18 00:05:00"}
        theirs = {**mine, ".id": "*W", "comment": THEIRS}
        r = FakeRouter(entries=[mine])
        r.fail_delete = 1 if lost_reply else 0
        orig = r.call

        def call(method, path, body=None, query=None):
            try:
                return orig(method, path, body, query)
            finally:
                if method == "DELETE" and theirs not in r.sched:
                    r.sched.append(theirs)

        r.call = call
        return r, theirs

    def test_disarm_never_removes_an_entry_armed_since(self):
        for lost_reply in (True, False):
            with self.subTest(lost_reply=lost_reply):
                r, theirs = self.disarm_race(lost_reply)
                with redirect_stdout(io.StringIO()):
                    guard.disarm_one(r, RUN)
                self.assertEqual(r.sched, [theirs])
                self.assertEqual([c for c in r.calls if c[0] == "DELETE"], [("DELETE", "/system/scheduler/*1")])

    def test_disarm_with_only_another_runs_entry_fails(self):
        theirs = {".id": "*W", "name": "tf-guard-revert", "run-count": "0", "comment": THEIRS}
        r = FakeRouter(entries=[theirs])
        with self.assertRaisesRegex(guard.GuardError, "not on the router"):
            guard.disarm_one(r, RUN)
        self.assertEqual(r.sched, [theirs])

    def test_arm_returns_a_deadline(self):
        r = FakeRouter()
        with redirect_stdout(io.StringIO()):
            d = guard.arm_one(r, RUN)
        self.assertGreater(d, __import__("time").time() + 590)

    def test_delete_non_2xx_is_an_error(self):
        class Resp:
            status = 302

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b""

        r = guard.Router.__new__(guard.Router)
        r.site, r.base, r.auth, r.redact, r.ctx = "apartment", "https://x/rest", "Basic x", [], None
        orig = guard.urllib.request.urlopen
        guard.urllib.request.urlopen = lambda *a, **k: Resp()
        try:
            with self.assertRaisesRegex(guard.GuardError, "HTTP 302"):
                r.call("DELETE", "/system/scheduler/*1")
        finally:
            guard.urllib.request.urlopen = orig

    def test_a_timeout_is_no_answer(self):
        r = guard.Router.__new__(guard.Router)
        r.site, r.base, r.auth, r.redact, r.ctx = "apartment", "https://x/rest", "Basic x", [], None

        def timeout(*a, **k):
            raise TimeoutError("timed out")

        orig = guard.urllib.request.urlopen
        guard.urllib.request.urlopen = timeout
        self.addCleanup(setattr, guard.urllib.request, "urlopen", orig)
        with self.assertRaises(guard.NoAnswer):
            r.call("PUT", "/system/scheduler", body={})

    def test_disarm_gives_up_when_the_entry_stays(self):
        r = FakeRouter(entries=[{".id": "*1", "name": "tf-guard-revert", "run-count": "0", "comment": MINE}])

        def stuck(method, path, body=None, query=None, _orig=r.call):
            if method == "DELETE":
                raise guard.GuardError("apartment: DELETE failed: HTTP 500 not enough permissions")
            return _orig(method, path, body, query)

        r.call = stuck
        with self.assertRaisesRegex(guard.GuardError, "not enough permissions"):
            guard.disarm_one(r, RUN)
        self.assertEqual(len(r.sched), 1)


class Sites(unittest.TestCase):
    def setUp(self):
        os.environ[guard.RUN_ENV] = RUN
        self.addCleanup(os.environ.pop, guard.RUN_ENV, None)

    def test_arm_and_disarm_need_a_run_id(self):
        for bad in (None, "", "short", "DEADBEEFDEADBEEF", RUN + "\n"):
            os.environ.pop(guard.RUN_ENV, None)
            if bad is not None:
                os.environ[guard.RUN_ENV] = bad
            for cmd in ("arm", "disarm"):
                err = io.StringIO()
                with redirect_stderr(err):
                    self.assertEqual(guard.main(["x", cmd, "/nonexistent"]), 2)
                self.assertIn(guard.RUN_ENV, err.getvalue())

    def test_a_later_sites_failure_names_only_the_armed_site(self):
        first = FakeRouter(backup={".id": "*9", "name": "tf-guard.backup", "last-modified": "old"})
        second = FakeRouter(entries=[{".id": "*1", "name": "tf-guard-revert", "run-count": "0", "comment": THEIRS}])
        second.site = "house"
        orig = guard.load_sites
        guard.load_sites = lambda _: [first, second]
        self.addCleanup(setattr, guard, "load_sites", orig)
        err = io.StringIO()
        with redirect_stderr(err), redirect_stdout(io.StringIO()):
            self.assertEqual(guard.main(["x", "arm", "d"]), 1)
        self.assertIn("apartment was armed before this", err.getvalue())
        self.assertIn(f"remove tf-guard-revert (run {RUN}) there", err.getvalue())
        self.assertNotIn("house was armed", err.getvalue())

    def test_new_run(self):
        seen = set()
        for _ in range(2):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(guard.main(["x", "new-run"]), 0)
            seen.add(out.getvalue().strip())
        self.assertEqual(len(seen), 2)
        for run in seen:
            self.assertRegex(run, r"^[0-9a-f]{16}$")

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
