"""Turns `ansible-inventory --list --yaml --export` (stdin) into the offline
inventory snapshot, and writes it only if it is a good one.

    python3 inventory_snapshot.py <output path>

- Group `vars:` are dropped (group_vars load from inventory/ anyway, and copies
  go stale).
- Host vars are an allowlist (what the plays read); everything else, serials,
  custom fields and config contexts included, is dropped.
- Every host-var string is written with the `!unsafe` tag. `--export` drops
  Ansible's unsafe marking, so without the tag a `{{ }}` that came from NetBox
  would be templated (and run) when the snapshot is loaded.
- A dict key in a host var that isn't a plain string, or holds `{{`, `{%` or `{#`
  (keys can't be tagged `!unsafe`), refuses the write, naming the host.
- It checks what ansible/preflight.yaml checks, from the same file
  (ansible/preflight_groups.yaml): required groups non-empty, no host in both
  `offline` and a role group, every role-group host has `ansible_host`. On a
  failure it names groups or hosts, keeps the old file and exits non-zero.
- The file is 0600 and replaced atomically.
"""

import os
import pathlib
import sys
import tempfile

import yaml

HERE = pathlib.Path(__file__).resolve().parent
GROUPS_FILE = HERE.parent / "preflight_groups.yaml"
TMP_PREFIX = ".netbox-snapshot.yaml.tmp-"

# Host vars the plays and the pre-flight read (inventory/netbox.yaml's compose,
# plus ansible_host and dns_name from the plugin).
ALLOW = frozenset(
    {
        "ansible_host",
        "address",
        "app_address",
        "site",
        "dns_name",
        "vlan",
        "subnet",
        "vlan_interfaces",
        "keepalived_state",
        "proxmox_ssh_github_username",
        "ansible_user",
        "oob_address",
        "netbox_ansible_managed",
        "netbox_active",
        "netbox_discovered",
        # The NetBox role slug (a role name, no personal data): the proxmox
        # role's firewall finds the devvm by it, the kea guard reads it too.
        "netbox_role",
    }
)
HEADER = (
    "# Offline copy of the NetBox inventory (task netbox:inventory-snapshot).\n"
    "# Generated, mode 0600, never committed. Host vars only; group_vars load from inventory/.\n"
)


class Unsafe(str):
    """A string that must load as unsafe (never templated)."""


class Dumper(yaml.SafeDumper):
    def ignore_aliases(self, data):
        return True


Dumper.add_representer(Unsafe, lambda dumper, value: dumper.represent_scalar("!unsafe", str(value)))


def mark(value):
    if isinstance(value, str):
        return Unsafe(value)
    if isinstance(value, dict):
        return {k: mark(v) for k, v in value.items()}
    if isinstance(value, list):
        return [mark(v) for v in value]
    return value


def check_keys(host, value, found):
    """Dict keys in host vars must be plain strings with no template syntax."""
    if isinstance(value, dict):
        for key, sub in value.items():
            if not isinstance(key, str) or any(t in key for t in ("{{", "{%", "{#")):
                found.append(host)
            check_keys(host, sub, found)
    elif isinstance(value, list):
        for sub in value:
            check_keys(host, sub, found)


def reduce_node(node, found):
    """Drop group vars, filter host vars, mark strings unsafe (in place)."""
    node.pop("vars", None)
    for name, host in list((node.get("hosts") or {}).items()):
        host = host if isinstance(host, dict) else {}
        node["hosts"][name] = {k: mark(v) for k, v in host.items() if k in ALLOW}
        check_keys(name, node["hosts"][name], found)
    for child in (node.get("children") or {}).values():
        if isinstance(child, dict):
            reduce_node(child, found)


def load_groups(path=GROUPS_FILE):
    cfg = yaml.safe_load(pathlib.Path(path).read_text())
    return list(cfg["preflight_required_groups"]), set(cfg["preflight_structural_groups"])


def collect(data):
    """Return (direct hosts per group, children per group, vars per host), by name."""
    direct, kids, hostvars = {}, {}, {}

    def walk(name, node):
        direct.setdefault(name, set())
        kids.setdefault(name, set())
        for host, hv in (node.get("hosts") or {}).items():
            direct[name].add(host)
            hostvars.setdefault(host, {}).update(hv or {})
        for child, sub in (node.get("children") or {}).items():
            kids[name].add(child)
            walk(child, sub if isinstance(sub, dict) else {})

    walk("all", data["all"])
    return direct, kids, hostvars


def members(group, direct, kids, seen=None):
    seen = seen if seen is not None else set()
    if group in seen:
        return set()
    seen.add(group)
    out = set(direct.get(group, ()))
    for child in kids.get(group, ()):
        out |= members(child, direct, kids, seen)
    return out


def problems(data, required, structural):
    direct, kids, hostvars = collect(data)
    found = []
    for group in required:
        if not members(group, direct, kids):
            found.append(f"group {group} is empty or missing")
    role_hosts = set()
    for group in set(direct) | set(kids):
        if group not in structural:
            role_hosts |= members(group, direct, kids)
    both = sorted(role_hosts & members("offline", direct, kids))
    if both:
        found.append("in both offline and a role group: " + ", ".join(both))
    no_addr = sorted(h for h in role_hosts if not hostvars.get(h, {}).get("ansible_host"))
    if no_addr:
        found.append("in a role group without ansible_host: " + ", ".join(no_addr))
    return found


def build(text, groups_file=GROUPS_FILE):
    data = yaml.safe_load(text)
    if not isinstance(data, dict) or not isinstance(data.get("all"), dict):
        raise SystemExit("snapshot: not an inventory listing")
    bad_keys = []
    reduce_node(data["all"], bad_keys)
    if bad_keys:
        raise SystemExit(
            "snapshot not written (the old file is kept): a host var has a dict key that is not a plain string "
            "or holds template syntax, on: " + ", ".join(sorted(set(bad_keys)))
        )
    required, structural = load_groups(groups_file)
    found = problems(data, required, structural)
    if found:
        raise SystemExit("snapshot not written (the old file is kept): " + "; ".join(found))
    return HEADER + yaml.dump(data, Dumper=Dumper, default_flow_style=False, sort_keys=True)


def write(path, content):
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=TMP_PREFIX)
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
