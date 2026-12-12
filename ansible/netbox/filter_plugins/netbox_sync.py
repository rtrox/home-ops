"""Jinja filters for sync.yaml, thin wrappers over netbox_keys."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import netbox_keys  # noqa: E402


def _found(results):
    return [
        {
            "kind": r["item"]["kind"],
            "objects": netbox_keys.check_page(r["item"]["kind"], r["json"]),
        }
        for r in results
    ]


def nb_missing(want, results):
    """Desired objects NetBox lacks, per kind. `results` is the registered GET loop."""
    return netbox_keys.missing(want, _found(results))


def nb_report(want, results, sync_tag):
    """Warning lines (names and field names only)."""
    return netbox_keys.report(want, _found(results), sync_tag)


def nb_names(missing_by_kind, want):
    """Names only: one '<kind> <key>' per object that would be created."""
    return netbox_keys.names(want, missing_by_kind)


class FilterModule:
    def filters(self):
        return {"nb_missing": nb_missing, "nb_report": nb_report, "nb_names": nb_names}
