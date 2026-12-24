"""Unit tests for netbox_ipam.py (made-up NetBox listings, a fake NetBox on
127.0.0.1, fake tokens). Standard library plus PyYAML."""

import copy
import http.server
import importlib.util
import json
import os
import pathlib
import stat
import tempfile
import threading
import unittest

HERE = pathlib.Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("netbox_ipam", HERE.parent / "netbox_ipam.py")
ipam = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ipam)


# NetBox site IDs: the house was created first, as in the real NetBox.
SITE_IDS = {"house": 1, "apartment": 2, "elsewhere": 3}


def _vlan(i, vid, name, site, router, description="", dns=None, lease=None):
    return {"id": i, "vid": vid, "name": name, "site": {"id": SITE_IDS[site], "slug": site},
            "description": description,
            "custom_fields": {"dhcp_router": router, "dhcp_dns_servers": dns, "dhcp_lease_time": lease},
            "status": {"value": "active"}}


_PREFIX_IDS = iter(range(100, 10_000))


def _prefix(cidr, vlan=None, site="apartment", subnet_name=None, role=None, purpose=None, kea=None, moves_to=None,
            description="", pid=None):
    return {
        "id": pid if pid is not None else next(_PREFIX_IDS),
        "prefix": cidr,
        "status": {"value": "active"},
        "scope_type": "dcim.site",
        "scope": {"id": SITE_IDS[site], "slug": site},
        "vlan": {"id": vlan} if vlan else None,
        "role": {"slug": role} if role else None,
        "description": description,
        "custom_fields": {"subnet_name": subnet_name, "purpose": purpose, "kea_reservations": kea,
                          "moves_to": moves_to},
    }


def _range(start, end, tags=("dhcp",)):
    return {"start_address": start, "end_address": end, "tags": [{"slug": t} for t in tags]}


def _ip(address, description, status="reserved"):
    return {"address": address, "description": description, "status": {"value": status},
            "assigned_object": {"name": "eth0", "mac_address": "should-be-dropped"}}


DNS = ["172.21.99.10", "172.21.99.3", "172.21.99.4"]


def raw():
    """NetBox API shapes, before reduce(). VLANs listed out of VLAN ID order."""
    global _PREFIX_IDS
    _PREFIX_IDS = iter(range(100, 10_000))  # the same IDs on every call
    return {
        "vlans": [
            _vlan(6, 100, "trusted", "apartment", "172.21.254.1", "Trusted", DNS, 86400),
            _vlan(5, 10, "management", "apartment", "172.20.254.1", "Management", DNS, 86400),
            _vlan(8, 300, "guest", "apartment", "172.23.254.1", "Guest", DNS, 3600),
            _vlan(1, 10, "management", "house", "172.28.0.254", "House management"),
        ],
        "prefixes": [
            _prefix("172.20.0.0/16", vlan=5),
            # IDs out of address order: subnets follow the IDs (creation order).
            _prefix("172.20.99.0/24", vlan=5, subnet_name="network-gear", purpose="Switches", pid=20),
            _prefix("172.20.1.0/24", vlan=5, subnet_name="nas-bmc", purpose="NAS BMC", pid=69),
            _prefix("172.21.0.0/16", vlan=6),
            _prefix("172.21.99.0/24", vlan=6, subnet_name="network-services", purpose="DNS", pid=25),
            _prefix("172.21.10.0/23", vlan=6, subnet_name="devices", purpose="Devices", kea=True, pid=28),
            _prefix("172.21.12.0/24", vlan=6, subnet_name="cameras", kea=False, pid=29),
            _prefix("fdc7:1fa7:4b49::/48", vlan=6),
            _prefix("172.23.0.0/16", vlan=8),
            _prefix("172.28.0.0/16", vlan=1, site="house"),
            _prefix("172.28.99.0/24", vlan=1, site="house", subnet_name="network-gear", purpose="House gear", pid=5),
            _prefix("172.19.32.0/24", role="loadbalancer", moves_to="172.30.32.0/24",
                    description="mini LoadBalancer pool", pid=68),
            _prefix("172.19.33.0/24"),
        ],
        "ip_ranges": [
            _range("172.20.250.2/16", "172.20.252.254/16"),
            _range("172.21.250.2/16", "172.21.252.254/16"),
            _range("172.21.10.1/16", "172.21.10.9/16", tags=("other",)),
            _range("172.28.0.20/16", "172.28.0.200/16"),
        ],
        "reserved_ips": [
            _ip("172.19.32.1/24", "envoy-internal"),
            _ip("172.19.32.200/24", "loki-lan"),
            _ip("172.19.33.5/24", "outside-pool"),
        ],
    }


def data(mutate=None):
    d = raw()
    if mutate:
        mutate(d)
    return ipam.reduce(d)


class SelectTest(unittest.TestCase):
    def test_vlan(self):
        self.assertEqual(
            ipam.query(data(), "vlan", site="apartment", name="management"),
            {"name": "management", "vid": 10, "cidr": "172.20.0.0/16", "router": "172.20.254.1",
             "dhcp": {"start": "172.20.250.2", "end": "172.20.252.254"}},
        )

    def test_vlan_without_dhcp_has_no_dhcp_key(self):
        v = ipam.query(data(), "vlan", site="apartment", name="guest")
        self.assertNotIn("dhcp", v)
        self.assertEqual(v["cidr"], "172.23.0.0/16")

    def test_vlan_ignores_ipv6_and_subnets(self):
        self.assertEqual(ipam.query(data(), "vlan", site="apartment", name="trusted")["cidr"], "172.21.0.0/16")

    def test_vlans_by_vid_and_site_only(self):
        vs = ipam.query(data(), "vlans", site="apartment")
        self.assertEqual([v["name"] for v in vs], ["management", "trusted", "guest"])
        self.assertEqual([v["cidr"] for v in ipam.query(data(), "vlans", site="house")], ["172.28.0.0/16"])

    def test_reserved(self):
        self.assertEqual(ipam.query(data(), "reserved", site="apartment", name="loki-lan"), "172.19.32.200")

    def test_exact_names_only(self):
        for kind, name in (("reserved", "loki"), ("reserved", "LOKI-LAN"), ("vlan", "manage")):
            with self.subTest(name=name), self.assertRaisesRegex(ipam.IpamError, "not found"):
                ipam.query(data(), kind, site="apartment", name=name)

    def test_reserved_outside_a_pool_or_site_is_missing(self):
        with self.assertRaisesRegex(ipam.IpamError, "not found"):
            ipam.query(data(), "reserved", site="apartment", name="outside-pool")
        with self.assertRaisesRegex(ipam.IpamError, "no prefix with role loadbalancer"):
            ipam.query(data(), "reserved", site="house", name="loki-lan")

    def test_reserved_needs_status_reserved(self):
        d = data(lambda d: d["reserved_ips"][1]["status"].update(value="active"))
        with self.assertRaisesRegex(ipam.IpamError, "not found"):
            ipam.query(d, "reserved", site="apartment", name="loki-lan")

    def test_ambiguous_fails(self):
        cases = {
            "two reservations": lambda d: d["reserved_ips"].append(_ip("172.19.32.9/24", "loki-lan")),
            "two VLANs": lambda d: d["vlans"].append(_vlan(9, 11, "management", "apartment", "172.20.254.1")),
            "two VLAN prefixes": lambda d: d["prefixes"].append(_prefix("172.24.0.0/16", vlan=5)),
            "two DHCP ranges": lambda d: d["ip_ranges"].append(_range("172.20.9.1/16", "172.20.9.9/16")),
        }
        for label, fn in cases.items():
            with self.subTest(label), self.assertRaises(ipam.IpamError):
                ipam.query(data(fn), "vlan" if "reserv" not in label else "reserved",
                           site="apartment", name="management" if "reserv" not in label else "loki-lan")

    def test_vlans_fails_if_any_vlan_is_bad(self):
        d = data(lambda d: d["vlans"][2]["custom_fields"].update(dhcp_router=None))
        with self.assertRaisesRegex(ipam.IpamError, "'guest'.*dhcp_router"):
            ipam.query(d, "vlans", site="apartment")

    def test_malformed_vlan_fails(self):
        cases = {
            "router missing": lambda d: d["vlans"][1]["custom_fields"].update(dhcp_router=""),
            "router has a length": lambda d: d["vlans"][1]["custom_fields"].update(dhcp_router="172.20.254.1/16"),
            "router outside": lambda d: d["vlans"][1]["custom_fields"].update(dhcp_router="172.21.254.1"),
            "no prefix": lambda d: d["prefixes"].pop(0),
            "prefix on another site": lambda d: d["prefixes"][0]["scope"].update(slug="house"),
            "range straddles": lambda d: d["ip_ranges"][0].update(end_address="172.21.0.5/16"),
        }
        for label, fn in cases.items():
            with self.subTest(label), self.assertRaises(ipam.IpamError):
                ipam.query(data(fn), "vlan", site="apartment", name="management")

    def test_bad_queries(self):
        with self.assertRaisesRegex(ipam.IpamError, "unknown query"):
            ipam.query(data(), "pools", site="apartment")
        with self.assertRaisesRegex(ipam.IpamError, "query 'vlan'"):
            ipam.query(data(), "vlan", site="apartment")
        with self.assertRaisesRegex(ipam.IpamError, "non-empty"):
            ipam.query(data(), "vlan", site="", name="management")
        with self.assertRaisesRegex(ipam.IpamError, "no VLANs"):
            ipam.query(data(), "vlans", site="nowhere")

    def test_reduce_drops_interfaces(self):
        self.assertNotIn("should-be-dropped", json.dumps(data()))


class SiteShapeTest(unittest.TestCase):
    """site_vlans and sites: sites.yaml's shape, for the kea and knot roles (C3)."""

    def test_site_vlans_shape(self):
        v = ipam.query(data(), "site_vlans", site="apartment")
        self.assertEqual(list(v), ["management", "trusted", "guest"])  # by VLAN ID
        self.assertEqual(v["management"], {
            "id": 10, "purpose": "Management", "cidr": "172.20.0.0/16", "router": "172.20.254.1",
            "dhcp": {"start": "172.20.250.2", "end": "172.20.252.254"},
            "dns_servers": DNS, "lease_time": 86400,
            "subnets": {"network-gear": {"cidr": "172.20.99.0/24", "purpose": "Switches"},
                        "nas-bmc": {"cidr": "172.20.1.0/24", "purpose": "NAS BMC"}},
        })
        # Subnets by NetBox ID, not by address; kea_reservations only when true;
        # an IPv6 prefix on the VLAN is left out.
        self.assertEqual(list(v["management"]["subnets"]), ["network-gear", "nas-bmc"])
        self.assertEqual(v["trusted"]["subnets"], {
            "network-services": {"cidr": "172.21.99.0/24", "purpose": "DNS"},
            "devices": {"cidr": "172.21.10.0/23", "purpose": "Devices", "kea_reservations": True},
            "cameras": {"cidr": "172.21.12.0/24"},
        })
        self.assertNotIn("ipv6", v["trusted"])

    def test_unset_fields_leave_their_keys_out(self):
        g = ipam.query(data(), "site_vlans", site="apartment")["guest"]
        self.assertEqual(g, {"id": 300, "purpose": "Guest", "cidr": "172.23.0.0/16", "router": "172.23.254.1",
                             "dns_servers": DNS, "lease_time": 3600})
        h = ipam.query(data(), "site_vlans", site="house")["management"]
        self.assertEqual(set(h), {"id", "purpose", "cidr", "router", "dhcp", "subnets"})
        d = data(lambda d: d["vlans"][2].update(description=""))
        self.assertNotIn("purpose", ipam.query(d, "site_vlans", site="apartment")["guest"])

    def test_malformed_dhcp_fields_fail(self):
        def cf(i, **kw):
            return lambda d: d["vlans"][i]["custom_fields"].update(kw)

        cases = {
            "dns a string": cf(1, dhcp_dns_servers="172.21.99.10"),
            "dns empty": cf(1, dhcp_dns_servers=[]),
            "dns with a length": cf(1, dhcp_dns_servers=["172.21.99.10/16"]),
            "dns not an address": cf(1, dhcp_dns_servers=["ns3"]),
            "lease a string": cf(1, dhcp_lease_time="86400"),
            "lease a bool": cf(1, dhcp_lease_time=True),
            "lease zero": cf(1, dhcp_lease_time=0),
        }
        for label, fn in cases.items():
            with self.subTest(label), self.assertRaisesRegex(ipam.IpamError, "'management'"):
                ipam.query(data(fn), "site_vlans", site="apartment")

    def test_malformed_subnets_fail(self):
        def pf(cidr, **kw):
            def fn(d):
                next(p for p in d["prefixes"] if p["prefix"] == cidr).update(kw)
            return fn

        cases = {
            "outside the VLAN": lambda d: d["prefixes"].append(_prefix("172.29.1.0/24", vlan=5, subnet_name="x")),
            "same name twice": lambda d: d["prefixes"].append(_prefix("172.20.2.0/24", vlan=5, subnet_name="nas-bmc")),
            "another site": lambda d: d["prefixes"].append(
                _prefix("172.20.3.0/24", vlan=5, site="house", subnet_name="x")),
            "flag not a bool": lambda d: next(p for p in d["prefixes"] if p["prefix"] == "172.20.1.0/24")[
                "custom_fields"].update(kea_reservations="true"),
            "no id": pf("172.20.1.0/24", id=None),
        }
        for label, fn in cases.items():
            with self.subTest(label), self.assertRaises(ipam.IpamError):
                ipam.query(data(fn), "site_vlans", site="apartment")

    def test_sites_by_id_with_pools(self):
        s = ipam.query(data(), "sites")
        self.assertEqual(list(s), ["house", "apartment"])  # by NetBox ID, as sites.yaml
        self.assertEqual(s["apartment"]["loadbalancer_pools"],
                         {"mini": {"cidr": "172.19.32.0/24", "moves_to": "172.30.32.0/24"}})
        self.assertEqual(s["house"]["loadbalancer_pools"], {})
        self.assertEqual(s["apartment"]["vlans"], ipam.query(data(), "site_vlans", site="apartment"))

    def test_a_pool_only_site_and_a_pool_named_by_its_prefix(self):
        d = data(lambda d: d["prefixes"].append(
            _prefix("172.24.32.0/24", site="elsewhere", role="loadbalancer", description="something else")))
        s = ipam.query(d, "sites")
        self.assertEqual(list(s), ["house", "apartment", "elsewhere"])
        self.assertEqual(s["elsewhere"], {"vlans": {}, "loadbalancer_pools": {"172.24.32.0/24": {"cidr": "172.24.32.0/24"}}})

    def test_sites_fail_on_what_the_guard_couldnt_place(self):
        unscoped = dict(scope_type=None, scope=None)
        cases = {
            "VLAN with no site": lambda d: d["vlans"].append(dict(_vlan(9, 400, "x", "house", "172.28.0.1"), site=None)),
            "pool with no site": lambda d: d["prefixes"].append(dict(_prefix("172.19.40.0/24", role="loadbalancer"),
                                                                     **unscoped)),
            "subnet with no site": lambda d: d["prefixes"].append(dict(_prefix("172.20.5.0/24", vlan=5, subnet_name="x"),
                                                                       **unscoped)),
            "subnet with no VLAN": lambda d: d["prefixes"].append(_prefix("172.20.6.0/24", subnet_name="x")),
            "flag without a name": lambda d: d["prefixes"].append(_prefix("172.20.7.0/24", vlan=5, kea=True)),
            "two pools, one name": lambda d: d["prefixes"].append(
                _prefix("172.19.41.0/24", role="loadbalancer", description="mini LoadBalancer pool")),
            "moves_to not a prefix": lambda d: next(p for p in d["prefixes"] if p["prefix"] == "172.19.32.0/24")[
                "custom_fields"].update(moves_to="nowhere"),
        }
        for label, fn in cases.items():
            with self.subTest(label), self.assertRaises(ipam.IpamError):
                ipam.query(data(fn), "sites")


class FakeNetBox:
    def __init__(self, test, bodies, status=200):
        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.server.seen.append((self.path, self.headers.get("Authorization")))
                body = bodies.get(self.path.split("?", 1)[0])
                if self.path.startswith("/elsewhere/"):
                    body = bodies.get("/api/" + self.path.split("?", 1)[0][len("/elsewhere/"):])
                code = status if body is not None else 404
                payload = json.dumps(body if code == 200 else {"detail": "nbt_secret_echo"}).encode()
                self.send_response(code)
                if code in (301, 302, 307, 308):
                    # Points at a path that would answer 200, so following it
                    # would succeed: only a refusal to follow fails the fetch.
                    self.send_header("Location", "/elsewhere/" + self.path[len("/api/"):])
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *a):
                pass

        self.srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        self.srv.seen = []
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        test.addCleanup(self.srv.server_close)
        test.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_port}"


def bodies(listings, truncate=None):
    out = {}
    for kind, path in ipam.LISTINGS.items():
        results = listings[kind]
        out["/api/" + path.split("?")[0]] = {"count": len(results) + (kind == truncate), "next": None,
                                             "results": results}
    return out


class FetchTest(unittest.TestCase):
    def test_fetch_reduces_and_authenticates(self):
        nb = FakeNetBox(self, bodies(raw()))
        self.assertEqual(ipam.fetch(nb.url, "nbt_fake.key"), data())
        paths = [p for p, _ in nb.srv.seen]
        self.assertIn("/api/ipam/ip-addresses/?status=reserved&limit=0", paths)
        self.assertTrue(all(a == "Bearer nbt_fake.key" for _, a in nb.srv.seen))

    def test_truncated_listing_fails(self):
        nb = FakeNetBox(self, bodies(raw(), truncate="prefixes"))
        with self.assertRaisesRegex(ipam.IpamError, "truncated"):
            ipam.fetch(nb.url, "nbt_fake.key")

    def test_http_error_names_status_only(self):
        nb = FakeNetBox(self, bodies(raw()), status=403)
        with self.assertRaises(ipam.IpamError) as cm:
            ipam.fetch(nb.url, "nbt_fake.key")
        self.assertIn("HTTP 403", str(cm.exception))
        self.assertNotIn("nbt_", str(cm.exception))

    def test_redirect_is_not_followed(self):
        nb = FakeNetBox(self, bodies(raw()), status=302)
        with self.assertRaisesRegex(ipam.IpamError, "HTTP 302"):
            ipam.fetch(nb.url, "nbt_fake.key")
        # One request only: the token never went to the redirect's target.
        self.assertEqual(len(nb.srv.seen), 1)
        self.assertFalse(any(p.startswith("/elsewhere/") for p, _ in nb.srv.seen))

    def test_unreachable_fails(self):
        nb = FakeNetBox(self, bodies(raw()))
        url = nb.url
        nb.srv.shutdown()
        nb.srv.server_close()
        with self.assertRaisesRegex(ipam.IpamError, "unreachable"):
            ipam.fetch(url, "nbt_fake.key")

    def test_no_token_fails_before_any_request(self):
        nb = FakeNetBox(self, bodies(raw()))
        with self.assertRaisesRegex(ipam.IpamError, "NETBOX_INVENTORY_TOKEN"):
            ipam.fetch(nb.url, "")
        self.assertEqual(nb.srv.seen, [])

    def test_url_must_be_https(self):
        self.assertEqual(ipam.check_url("https://netbox.example/"), "https://netbox.example")
        with self.assertRaises(ipam.IpamError):
            ipam.check_url("http://netbox.example")

    def test_api_endpoint_is_the_inventorys(self):
        self.assertEqual(ipam.api_endpoint(), "https://netbox.rtrox.io")


class SnapshotTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = pathlib.Path(self.tmp.name) / ipam.IPAM_SNAPSHOT_NAME

    def test_roundtrip_and_mode(self):
        ipam.write_snapshot(self.path, data(), "https://netbox.example")
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        self.assertEqual(ipam.read_snapshot(self.path), data())

    def test_empty_listing_is_refused_and_old_file_kept(self):
        ipam.write_snapshot(self.path, data(), "https://netbox.example")
        before = self.path.read_text()
        bad = copy.deepcopy(data())
        bad["vlans"] = []
        with self.assertRaises(ipam.IpamError):
            ipam.write_snapshot(self.path, bad, "https://netbox.example")
        self.assertEqual(self.path.read_text(), before)
        self.assertEqual(sorted(p.name for p in self.path.parent.iterdir()), [self.path.name])

    def test_every_listing_must_be_non_empty(self):
        for kind in ipam.LISTINGS:
            bad = copy.deepcopy(data())
            bad[kind] = []
            with self.subTest(kind), self.assertRaisesRegex(ipam.IpamError, f"no {kind}"):
                ipam.write_snapshot(self.path, bad, "https://netbox.example")

    def test_stale_ipam_snapshot_is_refused(self):
        inv = self.path.parent / ipam.SNAPSHOT_NAME
        inv.write_text("all: {}\n")
        ipam.write_snapshot(self.path, data(), "https://netbox.example")
        t = 1_000_000_000
        lag = ipam.MAX_IPAM_SNAPSHOT_LAG_SECONDS
        os.utime(inv, (t, t))
        os.utime(self.path, (t - lag, t - lag))  # at the limit: fine
        self.assertEqual(ipam.read_snapshot(self.path, inventory_snapshot=inv, now=t + 60), data())
        os.utime(self.path, (t + 30, t + 30))  # newer: fine
        self.assertEqual(ipam.read_snapshot(self.path, inventory_snapshot=inv, now=t + 60), data())
        os.utime(self.path, (t - lag - 1, t - lag - 1))
        with self.assertRaises(ipam.IpamError) as cm:
            ipam.read_snapshot(self.path, inventory_snapshot=inv, now=t + 60)
        msg = str(cm.exception)
        self.assertIn("older than the inventory snapshot", msg)
        self.assertIn("(6 minutes old)", msg)  # the IPAM snapshot's age
        self.assertIn("(1 minutes old)", msg)  # the inventory snapshot's age

    def test_missing_snapshot_fails_clearly(self):
        with self.assertRaisesRegex(ipam.IpamError, "OFFLINE: no NetBox IPAM snapshot"):
            ipam.read_snapshot(self.path)

    def test_malformed_snapshot_fails(self):
        self.path.write_text('{"schema": %d, "listings": {"vlans": []}}' % ipam.SNAPSHOT_SCHEMA)
        with self.assertRaises(ipam.IpamError):
            ipam.read_snapshot(self.path)

    def test_snapshot_of_another_schema_is_refused(self):
        ipam.write_snapshot(self.path, data(), "https://netbox.example")
        body = json.loads(self.path.read_text())
        self.assertEqual(body["schema"], ipam.SNAPSHOT_SCHEMA)
        for schema in (None, ipam.SNAPSHOT_SCHEMA - 1):
            if schema is None:
                body.pop("schema")
            else:
                body["schema"] = schema
            self.path.write_text(json.dumps(body))
            with self.subTest(schema), self.assertRaisesRegex(ipam.IpamError, "rerun task netbox:inventory-snapshot"):
                ipam.read_snapshot(self.path)


if __name__ == "__main__":
    unittest.main()
