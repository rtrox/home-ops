"""Jinja filters for sync.yaml, thin wrappers over netbox_keys."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import netbox_keys  # noqa: E402


def _found(results):
    return [{"kind": r["item"]["kind"], "objects": r["json"]["results"]} for r in results]


def nb_missing(want, results):
    """Desired objects NetBox lacks, per kind. `results` is the registered GET loop."""
    return netbox_keys.missing(want, _found(results))


def nb_report(want, results, sync_tag):
    """Warning lines (names and field names only)."""
    return netbox_keys.report(want, _found(results), sync_tag)


class FilterModule:
    def filters(self):
        return {"nb_missing": nb_missing, "nb_report": nb_report}
