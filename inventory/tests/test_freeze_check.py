"""Tests for freeze_check.py: the pure rule, then real git repos in a temp dir."""

import importlib.util
import os
import pathlib
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("freeze_check", HERE.parent / "freeze_check.py")
fc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fc)

H, S = "inventory/hosts.yaml", "inventory/sites.yaml"


F = fc.FROZEN


CLEAN_ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


class Rule(unittest.TestCase):
    def test_modify_refused(self):
        self.assertEqual(fc.violations({H: "M"}, True), [H])

    def test_add_refused(self):
        self.assertEqual(fc.violations({S: "A"}, True), [S])

    def test_unchanged_passes(self):
        self.assertEqual(fc.violations({}, True), [])

    def test_marker_edit_alone_passes(self):
        self.assertEqual(fc.violations({F: "M"}, True), [])

    def test_phase_e_passes(self):
        self.assertEqual(fc.violations({F: "D", H: "D", S: "D"}, True), [])

    def test_deleting_files_without_marker_refused(self):
        self.assertEqual(fc.violations({H: "D", S: "D"}, True), [H, S])

    def test_deleting_marker_alone_refused(self):
        self.assertEqual(fc.violations({F: "D"}, True), [H, S])

    def test_deleting_marker_and_editing_refused(self):
        self.assertEqual(fc.violations({F: "D", H: "M", S: "D"}, True), [H])

    def test_not_frozen_in_base_passes(self):
        self.assertEqual(fc.violations({H: "M", S: "M"}, False), [])


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
                    *args], cwd=cwd, check=True, capture_output=True, env=CLEAN_ENV)


class Git(unittest.TestCase):
    def setUp(self):
        # An inherited GIT_DIR (a hook, a worktree) would point git at the real repo.
        self._env = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith("GIT_")}
        self.tmp = tempfile.TemporaryDirectory()
        self.d = pathlib.Path(self.tmp.name)
        git(self.d, "init", "-q", "-b", "main")
        (self.d / "inventory").mkdir()
        for f in ("hosts.yaml", "sites.yaml", ".frozen"):
            (self.d / "inventory" / f).write_text("a: 1\n")
        git(self.d, "add", "-A")
        git(self.d, "commit", "-qm", "base")
        git(self.d, "switch", "-qc", "pr")
        self._cwd = os.getcwd()
        os.chdir(self.d)

    def tearDown(self):
        os.chdir(self._cwd)
        os.environ.update(self._env)
        self.tmp.cleanup()

    def commit(self):
        git(self.d, "add", "-A")
        git(self.d, "commit", "-qm", "change")

    def test_untouched_passes(self):
        self.assertEqual(fc.main(["--staged"]), 0)
        (self.d / "README").write_text("x\n")
        self.commit()
        self.assertEqual(fc.main(["--base", "main"]), 0)

    def test_edit_fails_staged_and_ci(self):
        (self.d / H).write_text("a: 2\n")
        git(self.d, "add", H)
        self.assertEqual(fc.main(["--staged"]), 1)
        self.commit()
        self.assertEqual(fc.main(["--base", "main"]), 1)

    def test_deleting_the_marker_does_not_allow_the_edit(self):
        (self.d / H).write_text("a: 2\n")
        (self.d / "inventory" / ".frozen").unlink()
        git(self.d, "add", "-A")
        self.assertEqual(fc.main(["--staged"]), 1)
        self.commit()
        self.assertEqual(fc.main(["--base", "main"]), 1)

    def test_deleting_the_marker_alone_fails(self):
        (self.d / "inventory" / ".frozen").unlink()
        self.commit()
        self.assertEqual(fc.main(["--base", "main"]), 1)

    def test_phase_e_passes(self):
        for f in ("hosts.yaml", "sites.yaml", ".frozen"):
            (self.d / "inventory" / f).unlink()
        self.commit()
        self.assertEqual(fc.main(["--base", "main"]), 0)

    def test_deleting_the_files_alone_fails(self):
        (self.d / H).unlink()
        (self.d / S).unlink()
        self.commit()
        self.assertEqual(fc.main(["--base", "main"]), 1)

    def test_base_without_marker_is_not_frozen(self):
        # This PR itself: adds the marker and edits the file; the base had none.
        git(self.d, "switch", "-q", "main")
        git(self.d, "rm", "-q", "inventory/.frozen")
        git(self.d, "commit", "-qm", "unfreeze")
        git(self.d, "switch", "-qc", "pr2")
        (self.d / "inventory" / ".frozen").write_text("x\n")
        (self.d / H).write_text("a: 9\n")
        self.commit()
        self.assertEqual(fc.main(["--base", "main"]), 0)

    def test_precommit_range_env(self):
        (self.d / S).write_text("a: 3\n")
        self.commit()
        os.environ["PRE_COMMIT_FROM_REF"], os.environ["PRE_COMMIT_TO_REF"] = "main", "HEAD"
        try:
            self.assertEqual(fc.main(["--pre-commit"]), 1)
        finally:
            del os.environ["PRE_COMMIT_FROM_REF"], os.environ["PRE_COMMIT_TO_REF"]
        self.assertEqual(fc.main(["--pre-commit"]), 0)  # no range, nothing staged


if __name__ == "__main__":
    unittest.main()
