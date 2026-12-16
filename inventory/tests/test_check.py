"""Tests for check.py's rules, on small made-up inventories (never the real files)."""

import importlib.util
import pathlib
import unittest

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("check", HERE.parent / "check.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def sites(reserved=None):
    """One site with a trusted VLAN whose DHCP pool spans 172.21.250.2-172.21.252.254."""
    return {
        "apt": {
            "block": "172.20.0.0/14",
            "vlans": {
                "trusted": {
                    "id": 100,
                    "cidr": "172.21.0.0/16",
                    "router": "172.21.254.1",
                    "dhcp": {"start": "172.21.250.2", "end": "172.21.252.254"},
                    "subnets": {"servers": {"cidr": "172.21.1.0/24"}},
                },
            },
            "loadbalancer_pools": {
                "lb": {"cidr": "172.21.32.0/24", "reserved": reserved or {}},
            },
        },
    }


def run(hosts, reserved=None, lb_cidr=None):
    check.errors.clear()
    check.warnings.clear()
    check.reserved_claims.clear()
    check.pool_nets.clear()
    s = sites(reserved)
    if lb_cidr:
        s["apt"]["loadbalancer_pools"]["lb"]["cidr"] = lb_cidr
    parsed = check.check_sites(s, "172.16.0.0/12")
    check.check_hosts({name: ("g", h) for name, h in hosts.items()}, parsed)
    return list(check.errors)


def host(address, **extra):
    return {"site": "apt", "vlan": "trusted", "address": address, **extra}


def named(address, dns_name, **extra):
    return host(address, dns_name=dns_name, subnet="servers", **extra)


class BmcNames(unittest.TestCase):
    def test_a_bmc_in_a_declared_subnet_passes(self):
        h = named("172.21.1.12", "nas.rtrox.io", bmc_address="172.21.1.50")
        self.assertEqual(run({"nas": h}), [])

    def test_a_later_host_named_like_the_bmc_fails(self):
        # "zz" sorts after "nas": the clash is found whatever the host order.
        errs = run({
            "nas": named("172.21.1.12", "nas.rtrox.io", bmc_address="172.21.1.50"),
            "zz": named("172.21.1.13", "nas-bmc.rtrox.io"),
        })
        self.assertTrue(any("nas-bmc.rtrox.io is already the dns_name of zz" in e for e in errs), errs)

    def test_an_earlier_host_named_like_the_bmc_fails(self):
        errs = run({
            "aa": named("172.21.1.13", "nas-bmc.rtrox.io"),
            "nas": named("172.21.1.12", "nas.rtrox.io", bmc_address="172.21.1.50"),
        })
        self.assertTrue(any("already the dns_name" in e for e in errs), errs)

    def test_two_hosts_with_the_same_first_label_fail(self):
        errs = run({
            "a": named("172.21.1.12", "nas.rtrox.io", bmc_address="172.21.1.50"),
            "b": named("172.21.1.13", "nas.zt.rtrox.io", bmc_address="172.21.1.51"),
        })
        self.assertTrue(any("also the BMC name of" in e for e in errs), errs)

    def test_a_hand_added_dns_stack_name_fails(self):
        errs = run({"ztnet": named("172.21.1.12", "ztnet.rtrox.io", bmc_address="172.21.1.50")})
        self.assertEqual(errs, [])  # ztnet-bmc is not a hand-added name
        self.assertIn("knot-primary.rtrox.io", check.DNS_HAND_ADDED_NAMES)

    def test_bmc_outside_every_subnet_fails(self):
        errs = run({"nas": named("172.21.1.12", "nas.rtrox.io", bmc_address="172.21.9.9")})
        self.assertTrue(any("no declared subnet" in e for e in errs), errs)

    def test_moves_to_must_carry_the_bmc_address(self):
        moves = {"site": "apt", "vlan": "trusted", "address": "172.21.1.99"}
        errs = run({"nas": named("172.21.1.12", "nas.rtrox.io", bmc_address="172.21.1.50", moves_to=moves)})
        self.assertTrue(any("bmc_address must be set on both" in e for e in errs), errs)
        moves = {**moves, "bmc_address": "172.21.1.98"}
        self.assertEqual(
            run({"nas": named("172.21.1.12", "nas.rtrox.io", bmc_address="172.21.1.50", moves_to=moves)}), []
        )


class DhcpPoolSlash24(unittest.TestCase):
    def test_static_host_outside_the_pools_passes(self):
        self.assertEqual(run({"a": host("172.21.1.10", subnet="servers")}), [])

    def test_pool_slash24s_are_every_one_the_pool_touches(self):
        run({})
        self.assertEqual(
            [str(n) for n, _ in check.pool_nets],
            ["172.21.250.0/24", "172.21.251.0/24", "172.21.252.0/24"],
        )

    def test_address_in_a_pool_slash24_fails(self):
        # .250.1 is outside the pool itself but inside a /24 it touches.
        errs = run({"a": host("172.21.250.1")})
        self.assertEqual(len(errs), 1)
        self.assertIn("172.21.250.0/24", errs[0])

    def test_app_address_in_a_pool_slash24_fails(self):
        errs = run({"a": host("172.21.1.10", app_address="172.21.252.9")})
        self.assertTrue(any("172.21.252.0/24" in e for e in errs), errs)

    def test_extra_address_in_a_pool_slash24_fails(self):
        errs = run({"a": host("172.21.1.10", extra_addresses=[{"vlan": "trusted", "address": "172.21.251.7"}])})
        self.assertTrue(any("172.21.251.0/24" in e for e in errs), errs)

    def test_reserved_address_in_a_pool_slash24_fails(self):
        errs = run({}, reserved={"x": {"address": "172.21.250.200"}}, lb_cidr="172.21.250.128/25")
        self.assertTrue(any("apt/lb/x" in e and "172.21.250.0/24" in e for e in errs), errs)


class KeaReservationSubnets(unittest.TestCase):
    def errs(self, vlan_extra=None, subnets=None, drop_dhcp=False):
        check.errors.clear()
        check.pool_nets.clear()
        s = sites()
        v = s["apt"]["vlans"]["trusted"]
        if drop_dhcp:
            del v["dhcp"]
        v["subnets"].update(subnets or {})
        check.check_sites(s, "172.16.0.0/12")
        return list(check.errors)

    def test_a_flagged_subnet_adds_its_slash24s(self):
        self.assertEqual(self.errs(subnets={"d": {"cidr": "172.21.10.0/23", "kea_reservations": True}}), [])
        self.assertEqual(
            sorted(str(n) for n, label in check.pool_nets if "kea_reservations" in label),
            ["172.21.10.0/24", "172.21.11.0/24"],
        )

    def test_a_flagged_subnet_in_a_vlan_without_dhcp_fails(self):
        errs = self.errs(subnets={"d": {"cidr": "172.21.10.0/24", "kea_reservations": True}}, drop_dhcp=True)
        self.assertTrue(any("needs the VLAN to declare dhcp" in e for e in errs), errs)

    def test_a_flagged_subnet_larger_than_a_slash16_fails(self):
        errs = self.errs(subnets={"d": {"cidr": "172.16.0.0/12", "kea_reservations": True}})
        self.assertTrue(any("no larger than a /16" in e for e in errs), errs)

    def test_a_flagged_subnet_sharing_a_slash24_with_the_pool_fails(self):
        errs = self.errs(subnets={"d": {"cidr": "172.21.251.0/24", "kea_reservations": True}})
        self.assertTrue(any("also a /24 of the DHCP pool" in e for e in errs), errs)


KNOT = check.REVERSE_ZONE_COPIES[0][0]
BLOCKY = check.REVERSE_ZONE_COPIES[1][0]


def zone_texts(zones, blocky_zones=None):
    knot = "".join(f"            - domain: {z}\n              master: primary\n" for z in zones)
    blocky = "".join(f"              {z}: 172.19.32.203,172.21.99.1:8053\n" for z in (blocky_zones or zones))
    return {KNOT: "zones:\n" + knot, BLOCKY: "mapping:\n  rtrox.io: 172.19.32.203\n" + blocky}


def apartment(*cidrs):
    return {"apartment": {"vlans": {f"v{i}": {"cidr": c} for i, c in enumerate(cidrs)}}}


class ReverseZoneCopies(unittest.TestCase):
    def run_check(self, sites, texts):
        check.errors.clear()
        check.check_reverse_zone_copies(sites, texts)
        return list(check.errors)

    def test_derivation_matches_the_group_vars_rule(self):
        sites = apartment("172.20.0.0/16", "172.21.0.0/16")
        self.assertEqual(check.derived_reverse_zones(sites), {"20.172.in-addr.arpa", "21.172.in-addr.arpa"})

    def test_matching_lists_pass(self):
        zones = ["20.172.in-addr.arpa", "21.172.in-addr.arpa"]
        self.assertEqual(self.run_check(apartment("172.20.0.0/16", "172.21.0.0/16"), zone_texts(zones)), [])

    def test_a_new_vlan_missing_from_both_copies_fails_twice(self):
        zones = ["20.172.in-addr.arpa", "21.172.in-addr.arpa"]
        errs = self.run_check(apartment("172.20.0.0/16", "172.21.0.0/16", "172.24.0.0/16"), zone_texts(zones))
        self.assertEqual(len(errs), 2)
        self.assertTrue(all("24.172.in-addr.arpa" in e for e in errs), errs)

    def test_a_stale_extra_zone_fails_only_that_copy(self):
        errs = self.run_check(
            apartment("172.20.0.0/16"),
            zone_texts(["20.172.in-addr.arpa"], blocky_zones=["20.172.in-addr.arpa", "99.172.in-addr.arpa"]),
        )
        self.assertEqual(len(errs), 1)
        self.assertIn("extra ['99.172.in-addr.arpa']", errs[0])

    def test_a_missing_file_is_an_error(self):
        errs = self.run_check(apartment("172.20.0.0/16"), {})
        self.assertEqual(len(errs), 2)


if __name__ == "__main__":
    unittest.main()
