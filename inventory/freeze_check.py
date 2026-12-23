#!/usr/bin/env python3
"""Refuse edits to inventory/hosts.yaml and inventory/sites.yaml while the
inventory is frozen (#2920, phase C).

The YAML is frozen once inventory/.frozen exists: NetBox is the source, and
`task inventory:parity` shows any drift between it and the YAML. A change that
adds or modifies either file fails. Passes when:

  - inventory/.frozen is absent in the new tree (so the same change that deletes
    it, phase E's, may also delete or edit the files), or
  - the change only deletes the files (phase E), or
  - neither file changed.

inventory/group_vars/ is not covered (phase A2 handles it).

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


def violations(changes: dict[str, str], frozen_in_new_tree: bool) -> list[str]:
    """changes: {path: git status letter (A, M, D, T, ...)} from a diff without
    rename detection. A protected file that is added or modified (any status but
    D) while the freeze marker stands is a violation."""
    if not frozen_in_new_tree:
        return []
    return [p for p in PROTECTED if changes.get(p, "D") != "D"]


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
        diff = _git("diff", "--name-status", "--no-renames", f"{base}...{to}", "--", *PROTECTED)
        frozen = _git("cat-file", "-e", f"{to}:{FROZEN}", check=False).returncode == 0
    else:
        diff = _git("diff", "--cached", "--name-status", "--no-renames", "--", *PROTECTED)
        frozen = _git("cat-file", "-e", f":{FROZEN}", check=False).returncode == 0
    bad = violations(parse_name_status(diff.stdout), frozen)
    if bad:
        print(f"refused: {FROZEN} exists, so the YAML is frozen (#2920): {', '.join(bad)} must not change.", file=sys.stderr)
        print("Edit NetBox instead; `task inventory:parity` shows any drift. Only phase E's PR, which deletes "
              f"{FROZEN} (and the files), may touch them.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
