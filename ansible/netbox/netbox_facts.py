"""Logic of the NetBox fact play (facts.yaml): what a host observes about itself,
and the smallest PATCH that records it. Pure functions, no network, so the unit
tests need no NetBox. Output never carries a serial or MAC except in the request
bodies the play sends (which are no_log); field names are what gets reported."""

import re

PLACEHOLDER_DEVICE_TYPE = "generic"
MAC_TAG = "ansible-managed"
X86 = {"x86_64", "i386", "i686", "amd64"}
# DMI strings vendors leave unfilled; never worth recording.
JUNK = {
    "", "na", "n/a", "none", "unknown", "not specified", "not applicable",
    "default string", "system manufacturer", "system product name",
    "system serial number", "to be filled by o.e.m.", "o.e.m.", "oem",
    "not available", "empty", "0123456789", "123456789", "1234567890",
}
# DMI vendors of hypervisor guests: their "model" says nothing about hardware.
HYPERVISORS = ("qemu", "innotek", "vmware", "microsoft", "xen", "bochs", "parallels", "bhyve")
DEVICE_CF = ("os_version", "kernel", "cpu_model", "memory_mb")
VM_CF = ("os_version", "kernel")
MEMORY_TOLERANCE = 0.15  # guest-visible memory runs a little under what's configured


def usable(value) -> bool:
    s = str(value or "").strip()
    return s.lower() not in JUNK and set(s) != {"0"} and not s.lower().startswith("to be filled")


def clean(value) -> str:
    return re.sub(r"\s+", " ", str(value or "").replace("\x00", "")).strip()


def slugify(text: str, maxlen: int = 50) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:maxlen].strip("-")


def norm_mac(mac) -> str:
    return clean(mac).upper().replace("-", ":")


def truenas_version(raw: str) -> str:
    """The release from /etc/version ("25.04.2.1", or the older
    "TrueNAS-SCALE-22.12.3"); "" when it doesn't look like one."""
    m = re.search(r"(\d+\.\d+(?:\.\d+)*)", clean(raw))
    return m.group(1) if m else ""


def _platform(facts: dict, variant: str, tn_version: str = "") -> tuple[str, str, str]:
    """(display OS name, platform name, platform slug)."""
    if variant == "truenas" and tn_version:
        # The platform is the release train (25.04), not the point release.
        # 25.04 dropped "SCALE" from the name; older builds keep it.
        train = ".".join(tn_version.split(".")[:2])
        name = "TrueNAS" if int(train.split(".")[0]) >= 25 else "TrueNAS SCALE"
        return name, f"{name} {train}", slugify(f"{name} {train}")
    distro = clean(facts.get("distribution"))
    major = clean(facts.get("distribution_major_version"))
    version = clean(facts.get("distribution_version"))
    release = clean(facts.get("distribution_release"))
    if release.lower() in ("na", "n/a"):
        release = ""
    if variant == "raspios" and release:
        return "Raspberry Pi OS", f"Raspberry Pi OS ({release})", f"raspios-{slugify(release)}"
    if variant == "armbian" and release:
        return "Armbian", f"Armbian ({release})", f"armbian-{slugify(release)}"
    if distro.lower() == "ubuntu":
        v = ".".join(version.split(".")[:2]) or major
        return distro, f"Ubuntu {v}", f"ubuntu-{slugify(v)}"
    if not distro:
        return "", "", ""
    return distro, f"{distro} {major}".strip(), slugify(f"{distro}-{major}")


def _cpu(facts: dict) -> str | None:
    entries = [clean(e) for e in facts.get("processor") or [] if clean(e) and not clean(e).isdigit()]
    if not entries:
        return None
    if facts.get("architecture") in X86 and len(entries) >= 2:
        return entries[1]  # [0] is the vendor id (GenuineIntel, AuthenticAMD)
    return entries[0]


# Single-board computers name themselves by product line in the device tree
# ("Orange Pi 5 Pro"); map the line to its maker so the manufacturer isn't just
# the first word. Unknown boards fall back to that first word.
BOARD_MAKERS = (
    ("raspberry pi", "Raspberry Pi"),
    ("orange pi", "Orange Pi"),
    ("banana pi", "Banana Pi"),
    ("radxa", "Radxa"),
    ("nanopi", "FriendlyElec"),
    ("libre computer", "Libre Computer"),
)


def _device_type(facts: dict, probe: dict) -> tuple[str, str] | None:
    """(manufacturer, model) from DMI, else the Pi/device-tree model."""
    vendor, product = clean(facts.get("system_vendor")), clean(facts.get("product_name"))
    if any(h in vendor.lower() for h in HYPERVISORS):
        return None
    if usable(vendor) and usable(product):
        return vendor[:50], product[:100]
    tree = re.sub(r"\s+Rev\s+\S+$", "", clean(probe.get("model")))
    if usable(tree):
        low = tree.lower()
        for prefix, maker in BOARD_MAKERS:
            if low.startswith(prefix):
                return maker, tree[:100]
        return tree.split(" ")[0][:50], tree[:100]
    return None


def observed(facts: dict, probe: dict | None) -> dict:
    """What the host says about itself. `facts` is ansible_facts, `probe` the
    device-tree/Pi probe (model, serial, variant), empty values where absent."""
    probe = probe or {}
    variant = clean(probe.get("variant"))
    tn = truenas_version(probe.get("version")) if variant == "truenas" else ""
    osname, pname, pslug = _platform(facts, variant, tn)
    version, release = clean(facts.get("distribution_version")), clean(facts.get("distribution_release"))
    if tn:
        # TrueNAS's own release, not the Debian underneath it.
        version, release = tn, ""
    os_version = " ".join(p for p in (osname, version) if p)
    if release and release.lower() not in ("na", "n/a"):
        os_version += f" ({release})"
    mem = facts.get("memtotal_mb")
    serial = clean(facts.get("product_serial"))
    if not usable(serial):
        serial = clean(probe.get("serial"))
    dt = _device_type(facts, probe)
    out = {
        "os_version": os_version or None,
        "kernel": clean(facts.get("kernel")) or None,
        "cpu_model": _cpu(facts),
        "memory_mb": int(mem) if mem not in (None, "") else None,
        "serial": serial[:50] if usable(serial) else None,
        "platform": {"name": pname, "slug": pslug} if pslug else None,
        "device_type": None,
        "vcpus": facts.get("processor_vcpus"),
    }
    if dt:
        vendor, model = dt
        mslug = slugify(vendor)
        tslug = slugify(model if model.lower().startswith(vendor.lower()) else f"{vendor} {model}")
        if mslug and tslug and tslug != PLACEHOLDER_DEVICE_TYPE:
            out["device_type"] = {
                "manufacturer": {"name": vendor, "slug": mslug},
                "model": model,
                "slug": tslug,
            }
    return out


def iface_by_ip(facts: dict, ip: str) -> dict | None:
    """The host's own interface that holds `ip` (primary or secondary), by
    address and never by name: {'name', 'mac', 'type'} ('bridge', 'bonding', 'ether'). Fact keys use '_' for '-' and '.'."""
    for name in facts.get("interfaces") or []:
        f = facts.get(re.sub(r"[-.]", "_", name))
        if not isinstance(f, dict):
            continue
        addrs = [(f.get("ipv4") or {}).get("address")]
        addrs += [s.get("address") for s in f.get("ipv4_secondaries") or []]
        if ip in addrs:
            return {"name": name, "mac": norm_mac(f.get("macaddress")) or None,
                    "type": f.get("type") or "ether"}
    return None


def mac_decision(nb_iface: dict, host_mac: str | None) -> str:
    """'set' (NetBox has none, host has one), 'same', 'differs', 'host-has-none'."""
    if not host_mac:
        return "host-has-none"
    primary = (nb_iface.get("primary_mac_address") or {}).get("mac_address")
    if not primary:
        return "set"
    return "same" if norm_mac(primary) == norm_mac(host_mac) else "differs"


def _custom_fields(obj: dict, obs: dict, keys: tuple, body: dict, skipped: list) -> list[str]:
    have = obj.get("custom_fields") or {}
    changed = []
    for k in keys:
        if obs.get(k) is None:
            continue
        if k not in have:
            skipped.append(k)
        elif have[k] != obs[k]:
            body[k] = obs[k]
            changed.append(f"custom_fields.{k}")
    return changed


def device_patch(device: dict, obs: dict, platform_id, device_type_id, now: str) -> dict:
    """The partial PATCH body for a physical device and the field names in it.
    Only what differs; the device type only when it is still the placeholder."""
    body: dict = {}
    fields: list[str] = []
    skipped: list[str] = []
    if obs.get("serial") and device.get("serial") != obs["serial"]:
        body["serial"] = obs["serial"]
        fields.append("serial")
    if platform_id is not None and (device.get("platform") or {}).get("id") != platform_id:
        body["platform"] = platform_id
        fields.append("platform")
    if device_type_id is not None and (device.get("device_type") or {}).get("slug") == PLACEHOLDER_DEVICE_TYPE:
        body["device_type"] = device_type_id
        fields.append("device_type")
    cf: dict = {}
    fields += _custom_fields(device, obs, DEVICE_CF, cf, skipped)
    if fields and "facts_updated" in (device.get("custom_fields") or {}):
        cf["facts_updated"] = now
        fields.append("custom_fields.facts_updated")
    elif fields:
        skipped.append("facts_updated")
    if cf:
        body["custom_fields"] = cf
    return {"body": body, "fields": fields, "skipped": skipped}


def vm_patch(vm: dict, obs: dict, now: str) -> dict:
    """VMs: os_version, kernel and (where the field exists) facts_updated only."""
    cf: dict = {}
    skipped: list[str] = []
    fields = _custom_fields(vm, obs, VM_CF, cf, skipped)
    if fields and "facts_updated" in (vm.get("custom_fields") or {}):
        cf["facts_updated"] = now
        fields.append("custom_fields.facts_updated")
    elif fields:
        skipped.append("facts_updated")
    return {"body": {"custom_fields": cf} if cf else {}, "fields": fields, "skipped": skipped}


def vm_differences(vm: dict, obs: dict) -> list[str]:
    """Report-only: shape differences between NetBox and the running VM."""
    out = []
    vcpus = obs.get("vcpus")
    if vcpus not in (None, "") and vm.get("vcpus") is not None and int(float(vm["vcpus"])) != int(vcpus):
        out.append("vcpus")
    mem, want = obs.get("memory_mb"), vm.get("memory")
    if mem and want and abs(int(mem) - int(want)) > MEMORY_TOLERANCE * int(want):
        out.append("memory")
    return out
