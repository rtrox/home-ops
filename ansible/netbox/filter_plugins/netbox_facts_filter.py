"""Jinja filters for facts.yaml, thin wrappers over netbox_facts."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import netbox_facts  # noqa: E402


def nbf_observed(facts, probe=None):
    return netbox_facts.observed(facts, probe)


def nbf_iface_by_ip(facts, ip):
    return netbox_facts.iface_by_ip(facts, ip)


def nbf_mac_decision(nb_iface, host_mac):
    return netbox_facts.mac_decision(nb_iface, host_mac)


def nbf_norm_mac(mac):
    return netbox_facts.norm_mac(mac)


def nbf_device_patch(device, obs, platform_id, device_type_id, now):
    return netbox_facts.device_patch(device, obs, platform_id, device_type_id, now)


def nbf_vm_patch(vm, obs, now):
    return netbox_facts.vm_patch(vm, obs, now)


def nbf_vm_differences(vm, obs):
    return netbox_facts.vm_differences(vm, obs)


class FilterModule:
    def filters(self):
        return {
            "nbf_observed": nbf_observed,
            "nbf_iface_by_ip": nbf_iface_by_ip,
            "nbf_mac_decision": nbf_mac_decision,
            "nbf_norm_mac": nbf_norm_mac,
            "nbf_device_patch": nbf_device_patch,
            "nbf_vm_patch": nbf_vm_patch,
            "nbf_vm_differences": nbf_vm_differences,
        }
