"""Tests for .taskfiles/dns/internal_names.py (what check-internal-zone expects, from NetBox)."""

import importlib.util
import pathlib
import sys
import unittest

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("internal_names", HERE.parents[2] / ".taskfiles" / "dns" / "internal_names.py")
n = importlib.util.module_from_spec(spec)
sys.modules["internal_names"] = n
spec.loader.exec_module(n)

_id = iter(range(1, 1000))


def ipo(addr, dns=None, desc="", status="active", on=None):
    a = {"id": next(_id), "address": addr, "dns_name": dns or "", "description": desc, "status": {"value": status}}
    if on:
        a["assigned_object"] = {"device": {"name": on}}
    return a


def dev(name, primary=None, oob=None, role="dns", status="active", site="apartment", cluster=None):
    return {
        "name": name, "role": {"slug": role}, "status": {"value": status}, "site": {"slug": site},
        "cluster": {"name": cluster} if cluster else None,
        "primary_ip4": {"id": primary["id"]} if primary else None,
        "oob_ip": {"id": oob["id"]} if oob else None,
    }


def world():
    z = "rtrox.io"
    ips, devices = [], []

    def host(name, addr, dns=True, **kw):
        p = ipo(addr, name if dns else None, on=name)
        ips.append(p)
        devices.append(dev(name, p, **kw))
        return p

    for i, a in enumerate(("172.30.99.1", "172.30.99.2", "172.21.99.3", "172.21.99.4"), 1):
        host(f"ns{i}.{z}", a)
    host(f"knot-primary.{z}", "172.21.99.5", dns=False)
    for i in (1, 2, 3):
        host(f"node0{i}.mini.{z}", f"172.21.31.{i}", dns=False, role="talos")
    bmc = ipo("172.20.1.12/16")
    ips.append(bmc)
    nas = ipo("172.21.1.12/16", f"nas.{z}", on=f"nas.{z}")
    ips += [
        nas,
        ipo("172.21.1.13/16", desc=f"nas.{z} app address", on=f"nas.{z}"),
        ipo("172.21.1.14/16", desc="other", on=f"nas.{z}"),
    ]
    devices.append(dev(f"nas.{z}", nas, oob=bmc, role="truenas"))
    ips.append(ipo("172.19.32.2/24", desc="envoy-external", status="reserved"))
    ips.append(ipo("172.19.32.1/24", desc="envoy-internal", status="reserved"))
    zt = ipo("146.190.167.99/32", f"ztnet.{z}")
    ips.append(zt)
    devices.append(dev(f"ztnet.{z}", zt, site="digitalocean", cluster="digitalocean-sfo3"))
    draft = ipo("172.22.5.5/16", f"draft.{z}")
    ips.append(draft)
    devices.append(dev(f"draft.{z}", draft, role="discovered", status="planned"))
    prefixes = [{"prefix": "172.19.32.0/24", "role": {"slug": "loadbalancer"}}, {"prefix": "172.21.0.0/16", "role": None}]
    return {"prefixes": prefixes, "ip_addresses": ips, "devices": devices, "vms": []}


class Names(unittest.TestCase):
    def test_default_servers(self):
        self.assertEqual(
            n.default_servers(world()),
            ["172.30.99.1:8053", "172.30.99.2:8053", "172.21.99.3:8053", "172.21.99.4:8053"],
        )

    def test_expected(self):
        w = n.expected_names(world())
        self.assertEqual(w["rtrox.io"], {"172.19.32.2"})
        self.assertEqual(w["ns3.rtrox.io"], {"172.21.99.3"})
        self.assertEqual(w["knot-primary.rtrox.io"], {"172.21.99.5"})
        self.assertEqual(w["nas.rtrox.io"], {"172.21.1.12"})
        self.assertEqual(w["nas-bmc.rtrox.io"], {"172.20.1.12"})
        for s in n.NAS_SERVICES:
            self.assertEqual(w[f"{s}.nas.rtrox.io"], {"172.21.1.13"})
        self.assertEqual(w["mini.rtrox.io"], {"172.21.31.1", "172.21.31.2", "172.21.31.3"})

    def test_drafts_and_cloud_left_out(self):
        w = n.expected_names(world())
        self.assertNotIn("draft.rtrox.io", w)
        self.assertNotIn("ztnet.rtrox.io", w)

    def test_planned_and_offline_left_out(self):
        for status in ("planned", "decommissioning"):
            d = world()
            p = ipo("172.21.77.7/16", "later.rtrox.io", on="later.rtrox.io")
            d["ip_addresses"].append(p)
            d["devices"].append(dev("later.rtrox.io", p, status=status))
            self.assertNotIn("later.rtrox.io", n.expected_names(d), status)

    def test_offline_stays_in(self):
        d = world()
        p = ipo("172.30.99.3/16", "avahi.rtrox.io", on="avahi.rtrox.io")
        d["ip_addresses"].append(p)
        d["devices"].append(dev("avahi.rtrox.io", p, status="offline"))
        self.assertEqual(n.expected_names(d)["avahi.rtrox.io"], {"172.30.99.3"})

    def test_missing_server_fails_closed(self):
        d = world()
        d["devices"] = [x for x in d["devices"] if x["name"] != "ns2.rtrox.io"]
        with self.assertRaises(SystemExit):
            n.default_servers(d)

    def test_two_apex_candidates_fail(self):
        d = world()
        d["ip_addresses"].append(ipo("172.19.32.9/24", desc="envoy-external", status="reserved"))
        with self.assertRaises(SystemExit):
            n.expected_names(d)


if __name__ == "__main__":
    unittest.main()
