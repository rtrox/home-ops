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


def _vlan(i, vid, name, site, router):
    return {"id": i, "vid": vid, "name": name, "site": {"slug": site}, "custom_fields": {"dhcp_router": router},
            "status": {"value": "active"}}


def _prefix(cidr, vlan=None, site="apartment", subnet_name=None, role=None):
    return {
        "prefix": cidr,
        "status": {"value": "active"},
        "scope_type": "dcim.site",
        "scope": {"slug": site},
        "vlan": {"id": vlan} if vlan else None,
        "role": {"slug": role} if role else None,
        "custom_fields": {"subnet_name": subnet_name},
    }


def _range(start, end, tags=("dhcp",)):
    return {"start_address": start, "end_address": end, "tags": [{"slug": t} for t in tags]}


def _ip(address, description, status="reserved"):
    return {"address": address, "description": description, "status": {"value": status},
            "assigned_object": {"name": "eth0", "mac_address": "should-be-dropped"}}


def raw():
    """NetBox API shapes, before reduce(). VLANs listed out of VLAN ID order."""
    return {
        "vlans": [
            _vlan(6, 100, "trusted", "apartment", "172.21.254.1"),
            _vlan(5, 10, "management", "apartment", "172.20.254.1"),
            _vlan(8, 300, "guest", "apartment", "172.23.254.1"),
            _vlan(1, 10, "management", "house", "172.28.0.254"),
        ],
        "prefixes": [
            _prefix("172.20.0.0/16", vlan=5),
            _prefix("172.20.1.0/24", vlan=5, subnet_name="nas-bmc"),
            _prefix("172.21.0.0/16", vlan=6),
            _prefix("172.21.99.0/24", vlan=6, subnet_name="network-services"),
            _prefix("fdc7:1fa7:4b49::/48", vlan=6),
            _prefix("172.23.0.0/16", vlan=8),
            _prefix("172.28.0.0/16", vlan=1, site="house"),
            _prefix("172.19.32.0/24", role="loadbalancer"),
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
        self.path.write_text('{"listings": {"vlans": []}}')
        with self.assertRaises(ipam.IpamError):
            ipam.read_snapshot(self.path)


if __name__ == "__main__":
    unittest.main()
