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


class Rule(unittest.TestCase):
    def test_modify_refused(self):
        self.assertEqual(fc.violations({H: "M"}, True), [H])

    def test_add_refused(self):
        self.assertEqual(fc.violations({S: "A"}, True), [S])

    def test_delete_only_passes(self):
        self.assertEqual(fc.violations({H: "D", S: "D"}, True), [])

    def test_delete_one_edit_other_refused(self):
        self.assertEqual(fc.violations({H: "D", S: "M"}, True), [S])

    def test_unrelated_passes(self):
        self.assertEqual(fc.violations({}, True), [])

    def test_not_frozen_passes(self):
        self.assertEqual(fc.violations({H: "M", S: "M"}, False), [])


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
                    *args], cwd=cwd, check=True, capture_output=True)


class Git(unittest.TestCase):
    def setUp(self):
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

    def test_deleting_the_marker_allows_the_edit(self):
        (self.d / H).write_text("a: 2\n")
        (self.d / "inventory" / ".frozen").unlink()
        git(self.d, "add", "-A")
        self.assertEqual(fc.main(["--staged"]), 0)
        self.commit()
        self.assertEqual(fc.main(["--base", "main"]), 0)

    def test_deleting_the_files_passes(self):
        (self.d / H).unlink()
        (self.d / S).unlink()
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
