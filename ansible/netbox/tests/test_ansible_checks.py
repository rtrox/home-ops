"""Runs the real ansible-core on made-up inventories (no network, no hosts):

- ansible/preflight.yaml executes under --limit (a localhost-only play would be
  skipped) and fails on a bad inventory or a limit that no play would touch;
- the snapshot keeps `{{ }}` from NetBox literal when Ansible loads it;
- the netbox_ipam lookup reads the IPAM snapshot offline and fails closed.

Needs ansible-core, so it is skipped by the stdlib-only run; `task
netbox:inventory-test` runs it.
"""

import http.server
import importlib.util
import json
import threading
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
    ipam_tests = load("test_netbox_ipam", HERE / "test_netbox_ipam.py")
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

    def names_server(self, devices, vms):
        """A fake NetBox that returns only names, for the duplicate-hostname check."""
        bodies = {"/api/dcim/devices/": devices, "/api/virtualization/virtual-machines/": vms}

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                names = bodies.get(self.path.split("?", 1)[0])
                code, body = (200, {"count": len(names), "next": None, "results": [{"name": n} for n in names]}) \
                    if names is not None else (404, {})
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{srv.server_port}"

    def names_preflight(self, devices, vms):
        path = self.inventory()
        url = self.names_server(devices, vms)
        return run(
            "ansible-playbook", "-i", str(path), "preflight.yaml", "--limit", "h-dns",
            "-e", json.dumps({"preflight_allowed_sources": [str(path)], "preflight_check_names": True,
                              "preflight_netbox_url": url}),
            env={"NETBOX_INVENTORY_TOKEN": "nbt_fakekey.fakesecret"},
        )

    def test_a_draft_in_the_inventory_fails(self):
        # If the query filter were dropped, a draft would arrive with
        # netbox_discovered set: the pre-flight stops the run, under --limit.
        def draft(data):
            data["all"]["children"]["dns"]["hosts"]["h-dns"]["netbox_discovered"] = True

        r = self.preflight(self.inventory(draft=draft), limit="h-dns")
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("Draft devices", r.stdout + r.stderr)
        self.assertIn("h-dns", r.stdout + r.stderr)

    def test_unique_hostnames_pass(self):
        r = self.names_preflight(["ns1", "ns3"], ["runner"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_duplicate_hostname_fails_and_is_named(self):
        # A draft or a VM that reuses a real host's name would overwrite its vars.
        r = self.names_preflight(["ns1", "ns3"], ["ns3"])
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("share a hostname", r.stdout + r.stderr)
        self.assertIn("ns3", r.stdout + r.stderr)
        self.assertNotIn("nbt_fakekey", r.stdout + r.stderr)

    def test_no_names_returned_fails(self):
        r = self.names_preflight([], [])
        self.assertNotEqual(r.returncode, 0, r.stdout)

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

    # --- the netbox_ipam lookup (ansible/lookup_plugins), offline side ---
    def ipam_debug(self, path, expr):
        return run("ansible", "-i", str(path), "h-dns", "-c", "local", "-m", "debug", "-a",
                   json.dumps({"msg": "{{ " + expr + " | to_json }}"}))

    def test_ipam_lookup_reads_the_snapshot_offline(self):
        path = self.inventory()
        ipam_tests.ipam.write_snapshot(path.parent / ipam_tests.ipam.IPAM_SNAPSHOT_NAME, ipam_tests.data(),
                                       "https://netbox.example")
        r = self.ipam_debug(path, "lookup('netbox_ipam', 'reserved', site='apartment', name='loki-lan')")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('172.19.32.200', r.stdout)
        r = self.ipam_debug(path, "lookup('netbox_ipam', 'vlans', site='apartment') | map(attribute='cidr')")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('172.20.0.0/16', r.stdout)
        self.assertLess(r.stdout.index("172.20.0.0/16"), r.stdout.index("172.21.0.0/16"))
        r = self.ipam_debug(path, "lookup('netbox_ipam', 'vlan', site='apartment', name='management').router")
        self.assertIn('172.20.254.1', r.stdout)
        # The kea and knot roles' shapes (C3): a mapping by VLAN name, and every site.
        r = self.ipam_debug(path, "lookup('netbox_ipam', 'site_vlans', site='apartment').management.lease_time")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('86400', r.stdout)
        r = self.ipam_debug(path, "lookup('netbox_ipam', 'sites').apartment.loadbalancer_pools.mini.moves_to")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('172.30.32.0/24', r.stdout)

    def test_ipam_lookup_refuses_an_old_schema_snapshot(self):
        path = self.inventory()
        ipam_file = path.parent / ipam_tests.ipam.IPAM_SNAPSHOT_NAME
        ipam_tests.ipam.write_snapshot(ipam_file, ipam_tests.data(), "https://netbox.example")
        body = json.loads(ipam_file.read_text())
        body.pop("schema")
        ipam_file.write_text(json.dumps(body))
        r = self.ipam_debug(path, "lookup('netbox_ipam', 'site_vlans', site='apartment')")
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("rerun task netbox:inventory-snapshot", r.stdout + r.stderr)

    def test_ipam_lookup_fails_closed(self):
        path = self.inventory()
        # No IPAM snapshot next to the inventory snapshot: a clear failure, no
        # NetBox call and no YAML.
        r = self.ipam_debug(path, "lookup('netbox_ipam', 'reserved', site='apartment', name='loki-lan')")
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("OFFLINE: no NetBox IPAM snapshot", r.stdout + r.stderr)
        # | default() doesn't swallow it (knot_reverse_zones uses one).
        r = self.ipam_debug(path, "lookup('netbox_ipam', 'vlans', site='apartment') | default([])")
        self.assertNotEqual(r.returncode, 0, r.stdout)
        # A missing object names itself.
        ipam_tests.ipam.write_snapshot(path.parent / ipam_tests.ipam.IPAM_SNAPSHOT_NAME, ipam_tests.data(),
                                       "https://netbox.example")
        r = self.ipam_debug(path, "lookup('netbox_ipam', 'reserved', site='apartment', name='loki')")
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("reserved address 'loki' of site 'apartment': not found", r.stdout + r.stderr)
        # An IPAM snapshot from an earlier run than the inventory snapshot.
        ipam_file = path.parent / ipam_tests.ipam.IPAM_SNAPSHOT_NAME
        old = path.stat().st_mtime - ipam_tests.ipam.MAX_IPAM_SNAPSHOT_LAG_SECONDS - 60
        os.utime(ipam_file, (old, old))
        r = self.ipam_debug(path, "lookup('netbox_ipam', 'reserved', site='apartment', name='loki-lan')")
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("older than the inventory snapshot", r.stdout + r.stderr)
        # Any other inventory (hosts.yaml, say) is refused.
        other = self.dir / "hosts.yaml"
        other.write_text(path.read_text())
        r = self.ipam_debug(other, "lookup('netbox_ipam', 'vlans', site='apartment')")
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("neither inventory/netbox.yaml nor the offline snapshot", r.stdout + r.stderr)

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
