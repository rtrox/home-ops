#!/usr/bin/env python3
"""Refuse edits to inventory/hosts.yaml and inventory/sites.yaml while the
inventory is frozen (#2920, phase C).

The YAML is frozen while the BASE tree (what the change starts from: HEAD for a
commit, the target branch for a PR) has inventory/.frozen: NetBox is the source,
and `task inventory:parity` shows any drift. Taking "frozen" from the base means
a change can't lift the freeze by deleting the marker. While the base has it, a
change passes only if

  (a) hosts.yaml and sites.yaml are both unchanged, or
  (b) the marker AND both files are deleted (phase E).

Deleting the marker alone, or with an edit to either file, fails. A base
without the marker is not frozen. inventory/group_vars/ is not covered (A2).

Modes (standard library plus git; the git diff is the change set):
  --staged         the index against HEAD (the pre-commit hook, a local commit)
  --base REF       REF...HEAD (CI: `--base origin/main`)
  --pre-commit     the pre-commit run's PRE_COMMIT_FROM_REF/TO_REF range when
                   set (the CI pre-commit job), else --staged

Exit 1 with the file names on a violation, 0 otherwise. Prints no values.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys

FROZEN = "inventory/.frozen"
PROTECTED = ("inventory/hosts.yaml", "inventory/sites.yaml")


def violations(changes: dict[str, str], frozen_in_base: bool) -> list[str]:
    """changes: {path: git status letter (A, M, D, T, ...)} for the marker and the
    two files, from a diff without rename detection."""
    if not frozen_in_base:
        return []
    if changes.get(FROZEN) == "D":
        # Phase E: only if both files go too.
        return [p for p in PROTECTED if changes.get(p) != "D"]
    return [p for p in PROTECTED if p in changes]


def _git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=check)


def parse_name_status(out: str) -> dict[str, str]:
    changes: dict[str, str] = {}
    for line in out.splitlines():
        status, _, path = line.partition("\t")
        if path:
            changes[path] = status[0]
    return changes


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--staged", action="store_true")
    g.add_argument("--base", metavar="REF")
    g.add_argument("--pre-commit", action="store_true", dest="pre_commit")
    a = ap.parse_args(argv)

    base = a.base
    to = "HEAD"
    if a.pre_commit and os.environ.get("PRE_COMMIT_FROM_REF"):
        base, to = os.environ["PRE_COMMIT_FROM_REF"], os.environ.get("PRE_COMMIT_TO_REF") or "HEAD"
    if base:
        diff = _git("diff", "--name-status", "--no-renames", f"{base}...{to}", "--", *PROTECTED, FROZEN)
        frozen = _git("cat-file", "-e", f"{base}:{FROZEN}", check=False).returncode == 0
    else:
        diff = _git("diff", "--cached", "--name-status", "--no-renames", "--", *PROTECTED, FROZEN)
        frozen = _git("cat-file", "-e", f"HEAD:{FROZEN}", check=False).returncode == 0
    bad = violations(parse_name_status(diff.stdout), frozen)
    if bad:
        print(f"refused: {FROZEN} exists, so the YAML is frozen (#2920): {', '.join(bad)} must not change.", file=sys.stderr)
        print("Edit NetBox instead; `task inventory:parity` shows any drift. Only phase E's PR, which deletes "
              f"{FROZEN} and both files together, may touch them.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
