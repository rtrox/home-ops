"""Runs the real ansible-core on made-up inventories (no network, no hosts):

- ansible/preflight.yaml executes under --limit (a localhost-only play would be
  skipped) and fails on a bad inventory or a limit that no play would touch;
- the snapshot keeps `{{ }}` from NetBox literal when Ansible loads it.

Needs ansible-core, so it is skipped by the stdlib-only run; `task
netbox:inventory-test` runs it.
"""

import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ANSIBLE_DIR = HERE.parents[1]
BIN = pathlib.Path(sys.executable).parent


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


try:
    import yaml  # noqa: F401

    snap_tests = load("test_inventory_snapshot", HERE / "test_inventory_snapshot.py")
    snap = snap_tests.snap
    HAVE = (BIN / "ansible-playbook").exists() and (BIN / "ansible").exists()
except Exception:  # pragma: no cover
    HAVE = False


def run(tool, *args, env=None):
    e = dict(os.environ, ANSIBLE_NOCOLOR="1", ANSIBLE_FORCE_COLOR="0")
    e.update(env or {})
    return subprocess.run(
        [str(BIN / tool), *args], cwd=ANSIBLE_DIR, env=e, capture_output=True, text=True, timeout=120
    )


@unittest.skipUnless(HAVE, "needs ansible-core on the interpreter's PATH")
class AnsibleChecksTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = pathlib.Path(self.tmp.name)

    def inventory(self, **tweaks):
        path = self.dir / ".netbox-snapshot.yaml"
        path.write_text(snap.build(snap_tests.listing(**tweaks)))
        return path

    def preflight(self, path, limit=None):
        args = ["-i", str(path), "preflight.yaml", "-e", json.dumps({"preflight_allowed_sources": [str(path)]})]
        if limit:
            args += ["--limit", limit]
        return run("ansible-playbook", *args)

    def test_runs_under_limit_and_passes(self):
        r = self.preflight(self.inventory(), limit="h-dns")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("no hosts matched", r.stdout + r.stderr)
        self.assertIn("h-dns", r.stdout)  # the play ran on the limited host
        self.assertIn("ok=", r.stdout)

    def test_fails_under_limit_on_a_bad_inventory(self):
        # The snapshot writer refuses these, so write the listing by hand.
        import yaml

        data = yaml.safe_load(snap_tests.listing())
        data["all"]["children"]["proxmox"]["hosts"] = {}
        path = self.dir / "bad.yaml"
        path.write_text(yaml.safe_dump(data))
        r = run(
            "ansible-playbook", "-i", str(path), "preflight.yaml", "--limit", "h-dns",
            "-e", json.dumps({"preflight_allowed_sources": [str(path)]}),
        )
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("Group proxmox is empty", r.stdout + r.stderr)

    def test_runs_under_tags_and_fails_on_a_bad_inventory(self):
        import yaml

        good = self.inventory()
        r = run(
            "ansible-playbook", "-i", str(good), "preflight.yaml", "--tags", "nothing-matches",
            "-e", json.dumps({"preflight_allowed_sources": [str(good)]}),
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("ok=", r.stdout)  # the always-tagged play still ran
        data = yaml.safe_load(snap_tests.listing())
        data["all"]["children"]["proxmox"]["hosts"] = {}
        bad = self.dir / "bad.yaml"
        bad.write_text(yaml.safe_dump(data))
        r = run(
            "ansible-playbook", "-i", str(bad), "preflight.yaml", "--tags", "nothing-matches",
            "-e", json.dumps({"preflight_allowed_sources": [str(bad)]}),
        )
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("Group proxmox is empty", r.stdout + r.stderr)

    def test_a_limit_on_an_offline_host_fails(self):
        r = self.preflight(self.inventory(), limit="h-off")
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("h-off", r.stdout + r.stderr)

    def test_a_wrong_inventory_source_fails(self):
        path = self.inventory()
        r = run("ansible-playbook", "-i", str(path), "preflight.yaml", "--limit", "h-dns")
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("never hosts.yaml", r.stdout + r.stderr)

    def test_snapshot_keeps_templates_literal(self):
        path = self.inventory()
        r = run("ansible", "-i", str(path), "h-dns", "-c", "local", "-m", "debug", "-a", "var=site")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("lookup('pipe', 'id')", r.stdout)
        # Control: without the tag Ansible would run it, so the test can fail.
        plain = self.dir / "plain.yaml"
        plain.write_text(path.read_text().replace("!unsafe ", ""))
        r = run("ansible", "-i", str(plain), "h-dns", "-c", "local", "-m", "debug", "-a", "var=site")
        self.assertNotIn("lookup('pipe', 'id')", r.stdout)


if __name__ == "__main__":
    unittest.main()
