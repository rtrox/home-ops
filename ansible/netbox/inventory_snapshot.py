"""Turns `ansible-inventory --list --yaml --export` (stdin) into the offline
inventory snapshot: drops the plugin's serial and asset tag vars, refuses an
empty inventory, and writes the file with mode 0600 (atomically).

    python3 inventory_snapshot.py <output path>
"""

import os
import sys
import tempfile

import yaml

STRIP = ("netbox_serial", "netbox_asset_tag")
HEADER = (
    "# Offline copy of the NetBox inventory (task netbox:inventory-snapshot).\n"
    "# Generated, mode 0600, never committed.\n"
)


def strip(node):
    """Remove the STRIP vars from every host in the tree; return how many hosts there are."""
    hosts = 0
    if not isinstance(node, dict):
        return hosts
    for name, host in (node.get("hosts") or {}).items():
        hosts += 1
        if isinstance(host, dict):
            for key in STRIP:
                host.pop(key, None)
    for child in (node.get("children") or {}).values():
        hosts += strip(child)
    return hosts


def build(text):
    data = yaml.safe_load(text)
    if not isinstance(data, dict) or not isinstance(data.get("all"), dict):
        raise SystemExit("snapshot: not an inventory listing")
    hosts = strip(data["all"])
    if hosts == 0:
        raise SystemExit("snapshot: the inventory has no hosts, nothing written")
    return HEADER + yaml.safe_dump(data, default_flow_style=False, sort_keys=True)


def write(path, content):
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".netbox-snapshot.")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(content)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def main(argv):
    if len(argv) != 2:
        raise SystemExit(__doc__)
    write(argv[1], build(sys.stdin.read()))


if __name__ == "__main__":
    main(sys.argv)
