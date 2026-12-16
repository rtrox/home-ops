"""Filters for the truenas role's BMC task (stdlib only: no netaddr here)."""
import ipaddress


def cidr_address(value):
    """'172.20.1.12/16' -> '172.20.1.12'."""
    return str(ipaddress.ip_interface(value).ip)


def cidr_netmask(value):
    """'172.20.1.12/16' -> '255.255.0.0'."""
    return str(ipaddress.ip_interface(value).netmask)


def in_cidr_network(address, cidr):
    """True when address is inside the network of the interface `cidr`."""
    return ipaddress.ip_address(address) in ipaddress.ip_interface(cidr).network


def cidr_network(value):
    """'172.20.1.12/16' -> '172.20.0.0/16'."""
    return str(ipaddress.ip_interface(value).network)


def cidr_broadcast(value):
    """'172.20.1.12/16' -> '172.20.255.255'."""
    return str(ipaddress.ip_interface(value).network.broadcast_address)


def ip_in_range(address, start, end):
    """True when start <= address <= end (all plain addresses)."""
    return ipaddress.ip_address(start) <= ipaddress.ip_address(address) <= ipaddress.ip_address(end)


class FilterModule(object):
    def filters(self):
        return {
            "cidr_address": cidr_address,
            "cidr_netmask": cidr_netmask,
            "in_cidr_network": in_cidr_network,
            "cidr_network": cidr_network,
            "cidr_broadcast": cidr_broadcast,
            "ip_in_range": ip_in_range,
        }
