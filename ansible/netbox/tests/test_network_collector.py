"""Tests for network_collector.py: SNMP encoding, MAC-table inference, RouterOS
neighbour links, the NetBox write rules, with fake data (locally administered
MACs, no real serials) and a stub NetBox. No network."""

import contextlib
import importlib.util
import io
import pathlib
import sys
import unittest

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("network_collector", HERE.parent / "network_collector.py")
n = importlib.util.module_from_spec(spec)
sys.modules["network_collector"] = n
spec.loader.exec_module(n)

NOW = "2026-12-12T00:00:00Z"


def mac(i):
    return f"02:00:00:00:00:{i:02X}"


def sw(name, own, fdb, kind="swos", ports=("p1", "p2", "p3", "p4"), neighbours=(), down=()):
    c = n.Collected(name, kind, model="CRS328-24P-4S+", version="2.20")
    c.own_macs = {mac(own)}
    c.ports = {p: n.Port(p, True, 1_000_000, p not in down) for p in ports}
    c.fdb = {p: {mac(m) for m in ms} for p, ms in fdb.items()}
    c.neighbours = list(neighbours)
    return c


def devs(*cs):
    return {c.name: c for c in cs}


E = n.Endpoint


class Snmp(unittest.TestCase):
    def test_request_roundtrip_and_response(self):
        req = n.build_request(n.T_GETNEXT, "c0mmunity", 1234, (1, 3, 6, 1, 2, 1, 17, 4, 3, 1, 2, 2, 0, 0, 0, 0, 1))
        self.assertEqual(req[0], 0x30)
        self.assertIn(b"c0mmunity", req)
        # a response: version, community, GetResponse{id 1234, 0, 0, {{oid, OCTET STRING "hi"}}}
        oid = n.enc_oid((1, 3, 6, 1, 2, 1, 1, 1, 0))
        vb = n._tlv(n.T_SEQ, oid + n._tlv(n.T_OCTETS, b"hi"))
        pdu = n._tlv(n.T_RESPONSE, n.enc_int(1234) + n.enc_int(0) + n.enc_int(0) + n._tlv(n.T_SEQ, vb))
        msg = n._tlv(n.T_SEQ, n.enc_int(1) + n._tlv(n.T_OCTETS, b"c") + pdu)
        self.assertEqual(n.parse_response(msg, 1234), ((1, 3, 6, 1, 2, 1, 1, 1, 0), b"hi", False))
        self.assertIsNone(n.parse_response(msg, 9))  # another request's answer

    def test_integers_and_big_arcs(self):
        for v in (0, 1, 127, 128, 255, 65535, -1, -129, 2**31 - 1):
            tag, body, _ = n._read(n.enc_int(v), 0)
            self.assertEqual(n.dec_value(tag, body), v)
        o = (1, 3, 6, 1, 4, 1, 14988, 1, 300000)
        tag, body, _ = n._read(n.enc_oid(o), 0)
        self.assertEqual(n.dec_oid(body), o)

    def test_long_length_and_exceptions(self):
        tag, body, nxt = n._read(n._tlv(n.T_OCTETS, b"x" * 300), 0)
        self.assertEqual((tag, len(body), nxt), (n.T_OCTETS, 300, 304))
        with self.assertRaises(n.SnmpError):
            n._read(b"\x04\x05ab", 0)

    def test_error_status(self):
        pdu = n._tlv(n.T_RESPONSE, n.enc_int(7) + n.enc_int(2) + n.enc_int(0) + n._tlv(n.T_SEQ, b""))
        msg = n._tlv(n.T_SEQ, n.enc_int(1) + n._tlv(n.T_OCTETS, b"c") + pdu)
        with self.assertRaises(n.SnmpError):
            n.parse_response(msg, 7)

    def test_walk_stops_at_the_subtree(self):
        base = (1, 3, 6, 1, 2, 1, 2, 2, 1, 2)
        seq = [(base + (1,), b"a", False), (base + (2,), b"b", False), ((1, 3, 6, 1, 2, 1, 2, 2, 1, 3, 1), b"x", False)]
        s = n.Snmp.__new__(n.Snmp)
        it = iter(seq)
        s._ask = lambda kind, oid: next(it)
        self.assertEqual(n.Snmp.walk(s, base), [(base + (1,), b"a"), (base + (2,), b"b")])

    def test_sysdescr(self):
        self.assertEqual(n.parse_sysdescr("CRS328-24P-4S+ SwOS 2.20"), ("CRS328-24P-4S+", "2.20"))
        self.assertEqual(n.parse_sysdescr("garbage"), ("", ""))

    def test_build_swos_maps_ports_and_own_macs(self):
        iftable = {1: {"name": "Port1", "admin": 1, "mbps": 1000, "mac": mac(1)}, 2: {"name": "Port2", "admin": 2, "mbps": 0}}
        fdb = [(mac(50), 2, 3), (mac(1), 1, 4), (mac(51), 9, 3)]  # a self entry; a port nobody knows
        c = n.build_swos("a", "CSS326-24G-2S+ 2.20", iftable, fdb, mac(2), {})
        self.assertEqual(c.fdb, {"Port2": {mac(50)}})
        self.assertEqual(c.own_macs, {mac(1), mac(2)})
        self.assertEqual((c.ports["Port1"].enabled, c.ports["Port1"].speed_kbps), (True, 1_000_000))
        self.assertFalse(c.ports["Port2"].enabled)


class Inference(unittest.TestCase):
    def test_two_switches_agree(self):
        a = sw("a", 1, {"p1": [2], "p2": [100]})
        b = sw("b", 2, {"p3": [1], "p4": [101]})
        res = n.analyse(devs(a, b))
        self.assertEqual(res.links, {frozenset((E("a", "p1"), E("b", "p3"))): "mac-table"})
        self.assertEqual(res.ambiguous, [])

    def test_seen_from_one_side_only_is_reported(self):
        a = sw("a", 1, {"p1": [2]})
        b = sw("b", 2, {"p3": [100]})
        res = n.analyse(devs(a, b))
        self.assertEqual(res.links, {})
        self.assertEqual(len(res.ambiguous), 1)
        self.assertIn("seen from a only", res.ambiguous[0])
        self.assertIn(E("a", "p1"), res.undecided)

    def test_third_switch_between_is_not_a_direct_link(self):
        # chain a - c - b: a sees c and b on one port, b sees c and a on one port
        a = sw("a", 1, {"p1": [3, 2]})
        b = sw("b", 2, {"p3": [3, 1]})
        c = sw("c", 3, {"p1": [1], "p2": [2]})
        res = n.analyse(devs(a, b, c))
        links = {tuple(sorted(e.label() for e in k)) for k in res.links}
        self.assertEqual(links, {("a:p1", "c:p1"), ("b:p3", "c:p2")})
        self.assertEqual(res.ambiguous, [])

    def test_several_ports_for_one_pair_is_ambiguous(self):
        a = sw("a", 1, {"p1": [2], "p2": [2]})
        b = sw("b", 2, {"p3": [1]})
        res = n.analyse(devs(a, b))
        self.assertEqual(res.links, {})
        self.assertIn("several ports", res.ambiguous[0])

    def test_routeros_neighbour_with_remote_port_from_the_table(self):
        r = sw("r", 9, {"ether3": [2]}, kind="routeros", ports=("ether3",),
               neighbours=[n.Neighbour("ether3", mac(2), "b", "", True)])
        b = sw("b", 2, {"p4": [9]})
        res = n.analyse(devs(r, b))
        self.assertEqual(res.links, {frozenset((E("r", "ether3"), E("b", "p4"))): "neighbor"})

    def test_mndp_through_a_switch_needs_lldp_to_choose(self):
        mn = [n.Neighbour("ether3", mac(2), "b", "", False), n.Neighbour("ether3", mac(3), "c", "", False)]
        r = sw("r", 9, {"ether3": [2, 3]}, kind="routeros", ports=("ether3",), neighbours=mn)
        res = n.analyse(devs(r, sw("b", 2, {}), sw("c", 3, {})))
        self.assertEqual(res.links, {})
        self.assertIn("none confirmed by LLDP", res.ambiguous[0])
        mn[0] = n.Neighbour("ether3", mac(2), "b", "p1", True)  # LLDP names the adjacent one
        r = sw("r", 9, {"ether3": [2, 3]}, kind="routeros", ports=("ether3",), neighbours=mn)
        res = n.analyse(devs(r, sw("b", 2, {}), sw("c", 3, {})))
        self.assertEqual(list(res.links), [frozenset((E("r", "ether3"), E("b", "p1")))])

    def test_a_port_in_two_links_is_dropped(self):
        r = sw("r", 9, {"ether3": [2]}, kind="routeros", ports=("ether3",),
               neighbours=[n.Neighbour("ether3", mac(2), "b", "p1", True)])
        a = sw("a", 1, {"p1": [2]})
        b = sw("b", 2, {"p1": [1]})  # b:p1 is claimed by r (LLDP) and by a (tables)
        res = n.analyse(devs(r, a, b))
        self.assertEqual(res.links, {})
        self.assertTrue(any("different links" in x for x in res.ambiguous))

    def test_neighbour_not_collected_is_ignored(self):
        r = sw("r", 9, {}, kind="routeros", ports=("ether3",), neighbours=[n.Neighbour("ether3", mac(77), "somebody", "", True)])
        self.assertEqual(n.analyse(devs(r)).links, {})


class Hosts(unittest.TestCase):
    def test_edge_port_placed_uplink_not(self):
        a = sw("a", 1, {"p1": [2, 100], "p2": [100, 101]})  # p1 is the uplink toward b (b's MAC is there)
        b = sw("b", 2, {"p3": [1, 100], "p4": [102]})
        res = n.analyse(devs(a, b))
        pl = n.place_hosts(devs(a, b), res, {})
        self.assertEqual(pl.placed[mac(101)], E("a", "p2"))
        self.assertEqual(pl.placed[mac(102)], E("b", "p4"))
        # 100 is on a's uplink and b's uplink and a's edge p2: one edge sighting only
        self.assertEqual(pl.placed[mac(100)], E("a", "p2"))
        self.assertNotIn(mac(2), pl.placed)  # a switch's own MAC is no host

    def test_mac_on_two_edge_ports_is_skipped(self):
        a = sw("a", 1, {"p1": [100]})
        b = sw("b", 2, {"p3": [100]})
        pl = n.place_hosts(devs(a, b), n.analyse(devs(a, b)), {})
        self.assertNotIn(mac(100), pl.placed)
        self.assertTrue(pl.notes)

    def test_many_hosts_on_one_port_suspect_unmanaged_switch(self):
        a = sw("a", 1, {"p1": [100, 101, 102]})
        pl = n.place_hosts(devs(a), n.analyse(devs(a)), {})
        self.assertEqual(pl.placed, {})
        self.assertIn("suspected unmanaged switch", pl.notes[0])

    def test_one_device_with_several_macs_is_not_a_switch(self):
        a = sw("a", 1, {"p1": [100, 101, 102]})
        owners = {mac(100): "7", mac(101): "7", mac(102): "7"}
        pl = n.place_hosts(devs(a), n.analyse(devs(a)), owners)
        self.assertEqual(len(pl.placed), 3)


class Stub:
    """A NetBox stub: lists by path, records writes, hands out ids."""

    def __init__(self, devices, interfaces=(), cables=(), macs=(), cf_cable=True, tag=True, platforms=(), types=(), mfrs=(),
                 cf_seen=True, refuse=()):
        self.data = {
            "dcim/devices/": list(devices), "dcim/interfaces/": list(interfaces), "dcim/cables/": list(cables),
            "dcim/mac-addresses/": list(macs), "dcim/platforms/": list(platforms), "dcim/manufacturers/": list(mfrs),
            "dcim/device-types/": list(types),
            "extras/custom-fields/": ([{"name": n.CF_MISSES}] if cf_cable else []) + ([{"name": n.CF_SEEN}] if cf_seen else []),
            "extras/tags/": [{"slug": n.SELECTOR_TAG}] if tag else [],
        }
        self.writes, self.k, self.refuse = [], 500, set(refuse)

    def list(self, path, **params):
        if path == "extras/custom-fields/":
            return [c for c in self.data[path] if c["name"] == params.get("name", c["name"])]
        return self.data[path]

    def _check(self, method, path):
        if (method, path) in self.refuse:
            raise SystemExit(f"NetBox {method} {path}: HTTP 403")

    def post(self, path, body):
        self._check("POST", path)
        self.writes.append(("POST", path, body))
        self.k += 1
        return {"id": self.k}

    def patch(self, path, body):
        self._check("PATCH", path)
        self.writes.append(("PATCH", path, body))
        return {}

    def delete(self, path):
        self.writes.append(("DELETE", path, None))
        return {}


def nbdev(i, name, typ="generic", cf=True, serial="", platform=None, tags=("network-collector", "swos"), ip="172.20.250.2/16", status="active"):
    return {"id": i, "name": name, "serial": serial, "platform": platform, "device_type": {"slug": typ},
            "status": {"value": status}, "tags": [{"slug": t} for t in tags], "primary_ip4": {"address": ip},
            "custom_fields": {"os_version": None, "facts_updated": None} if cf else {}}


def nbif(i, dev, name, enabled=True, speed=None, cf=True):
    return {"id": i, "device": {"id": dev}, "name": name, "enabled": enabled, "speed": speed,
            "custom_fields": {n.CF_SEEN: []} if cf else {}}


def cable(i, ia, ib, tagged=True, misses=0):
    t = lambda x: [{"object_type": "dcim.interface", "object_id": x}]  # noqa: E731
    return {"id": i, "a_terminations": t(ia), "b_terminations": t(ib),
            "tags": [{"slug": n.CABLE_TAG}] if tagged else [], "custom_fields": {n.CF_MISSES: misses}}


def run(stub, collected, failed=(), check=False, limit=3):
    c = n.Collector(stub, check, NOW, limit)
    c.run(stub.data["dcim/devices/"], collected, set(failed))
    return c


def kinds(c):
    return [a.kind for a in c.actions]


def ab():
    a = sw("a", 1, {"p1": [2]})
    b = sw("b", 2, {"p3": [1]})
    return devs(a, b)


def base_stub(**kw):
    ifs = [nbif(11, 1, "p1"), nbif(12, 1, "p2"), nbif(13, 1, "p3"), nbif(14, 1, "p4"),
           nbif(21, 2, "p1"), nbif(22, 2, "p2"), nbif(23, 2, "p3"), nbif(24, 2, "p4")]
    for i in ifs:
        i["speed"], i["enabled"] = 1_000_000, True
    return Stub([nbdev(1, "a", typ="crs328"), nbdev(2, "b", typ="crs328")], interfaces=kw.pop("ifs", ifs),
                platforms=[{"id": 5, "slug": "swos", "name": "SwOS"}], **kw)


class Writes(unittest.TestCase):
    def test_cable_created_with_the_tag(self):
        s = base_stub()
        c = run(s, ab())
        posts = [w for w in s.writes if w[1] == "dcim/cables/"]
        self.assertEqual(len(posts), 1)
        body = posts[0][2]
        self.assertEqual(body["tags"], [{"slug": n.CABLE_TAG}])
        self.assertEqual({t["object_id"] for t in body["a_terminations"] + body["b_terminations"]}, {11, 23})
        self.assertEqual(body["custom_fields"], {n.CF_MISSES: 0})
        self.assertIn("cable-create", kinds(c))

    def test_existing_cable_untouched_and_counter_reset(self):
        s = base_stub(cables=[cable(900, 11, 23, misses=2)])
        run(s, ab())
        self.assertEqual([w for w in s.writes if w[1].startswith("dcim/cables")],
                         [("PATCH", "dcim/cables/900/", {"custom_fields": {n.CF_MISSES: 0}})])

    def test_removed_only_after_n_misses(self):
        link = devs(sw("a", 1, {}, down=("p1",)), sw("b", 2, {}))  # a's port is down: evidence against the link
        s = base_stub(cables=[cable(900, 11, 23, misses=0)])
        c = run(s, link)
        self.assertIn(("PATCH", "dcim/cables/900/", {"custom_fields": {n.CF_MISSES: 1}}), s.writes)
        self.assertNotIn("DELETE", [w[0] for w in s.writes])
        self.assertIn("cable-miss", kinds(c))
        s = base_stub(cables=[cable(900, 11, 23, misses=2)])
        c = run(s, link)
        self.assertIn(("DELETE", "dcim/cables/900/", None), s.writes)
        self.assertIn("cable-remove", kinds(c))

    def test_unreachable_device_is_never_a_miss(self):
        s = base_stub(cables=[cable(900, 11, 23, misses=2)])
        c = run(s, devs(sw("a", 1, {})), failed={"b"})
        self.assertEqual([w for w in s.writes if w[1].startswith("dcim/cables")], [])
        self.assertIn("device-failed", kinds(c))

    def test_unresolved_port_is_no_verdict(self):
        s = base_stub(cables=[cable(900, 11, 23, misses=2)])
        a, b = sw("a", 1, {"p1": [2]}), sw("b", 2, {})  # seen from one side: ambiguous, undecided
        run(s, devs(a, b))
        self.assertEqual([w for w in s.writes if w[1].startswith("dcim/cables")], [])

    def test_untagged_cables_are_never_touched(self):
        # an untagged cable on a:p1 to somewhere else, and one a:p4 - b:p4 nobody sees
        s = base_stub(cables=[cable(901, 11, 99, tagged=False), cable(902, 14, 24, tagged=False)])
        c = run(s, ab())
        self.assertEqual([w for w in s.writes if w[1].startswith("dcim/cables")], [])
        self.assertIn("skipped", kinds(c))

    def test_tagged_cable_to_another_peer_is_replaced(self):
        s = base_stub(cables=[cable(903, 11, 24)])  # a:p1 <-> b:p4, now b:p3 is seen
        run(s, ab())
        methods = [(w[0], w[1]) for w in s.writes if w[1].startswith("dcim/cables")]
        self.assertEqual(methods, [("DELETE", "dcim/cables/903/"), ("POST", "dcim/cables/")])

    def test_no_counter_field_means_no_removal(self):
        s = base_stub(cables=[cable(900, 11, 23, misses=5)], cf_cable=False)
        c = run(s, devs(sw("a", 1, {}), sw("b", 2, {})))
        self.assertEqual([w for w in s.writes if w[1].startswith("dcim/cables")], [])
        self.assertTrue(any("never removed" in w for w in c.warnings))

    def test_check_writes_nothing(self):
        s = base_stub(ifs=[nbif(11, 1, "p1")])
        c = run(s, ab(), check=True)
        self.assertEqual(s.writes, [])
        self.assertIn("interface-create", kinds(c))

    def test_interfaces_created_and_updated_by_name(self):
        s = base_stub(ifs=[nbif(11, 1, "p1", enabled=False, speed=100_000)])
        run(s, devs(sw("a", 1, {}, ports=("p1", "p9"))))
        self.assertIn(("PATCH", "dcim/interfaces/11/", {"enabled": True, "speed": 1_000_000}), s.writes)
        creates = [w for w in s.writes if w[0] == "POST" and w[1] == "dcim/interfaces/"]
        self.assertEqual([w[2]["name"] for w in creates], ["p9"])
        self.assertEqual(creates[0][2]["device"], 1)

    def test_host_placement_goes_on_the_switch_port_never_the_host(self):
        macs = [{"mac_address": mac(100), "assigned_object_type": "dcim.interface", "assigned_object": {"id": 301}},
                {"mac_address": mac(101), "assigned_object_type": "dcim.interface", "assigned_object": {"id": 302}}]
        s = base_stub(macs=macs)
        s.data["dcim/interfaces/"] += [nbif(301, 7, "eth0"), nbif(302, 8, "eth0")]
        run(s, devs(sw("a", 1, {"p2": [100, 101]})))
        self.assertEqual([w for w in s.writes if w[1].startswith("dcim/interfaces/")],
                         [("PATCH", "dcim/interfaces/12/", {"custom_fields": {n.CF_SEEN: [301, 302]}})])
        s.writes.clear()
        s.data["dcim/interfaces/"][1]["custom_fields"][n.CF_SEEN] = [{"id": 301}, {"id": 302}]  # as NetBox returns it
        run(s, devs(sw("a", 1, {"p2": [100, 101]})))
        self.assertEqual([w for w in s.writes if w[1].startswith("dcim/interfaces/")], [])

    def test_a_host_that_moved_leaves_its_old_port_and_an_aged_out_one_stays(self):
        macs = [{"mac_address": mac(100), "assigned_object_type": "dcim.interface", "assigned_object": {"id": 301}},
                {"mac_address": mac(101), "assigned_object_type": "dcim.interface", "assigned_object": {"id": 302}}]
        s = base_stub(macs=macs)
        s.data["dcim/interfaces/"] += [nbif(301, 7, "eth0"), nbif(302, 8, "eth0")]
        s.data["dcim/interfaces/"][1]["custom_fields"][n.CF_SEEN] = [301, 302]  # a:p2 had both
        run(s, devs(sw("a", 1, {"p3": [100]})))  # 100 now on p3; 101 aged out of the table
        patches = {w[1]: w[2]["custom_fields"][n.CF_SEEN] for w in s.writes if w[1].startswith("dcim/interfaces/")}
        self.assertEqual(patches, {"dcim/interfaces/12/": [302], "dcim/interfaces/13/": [301]})

    def test_missing_seen_field_warns_and_writes_nothing(self):
        s = base_stub(cf_seen=False, macs=[{"mac_address": mac(100), "assigned_object_type": "dcim.interface", "assigned_object": {"id": 301}}])
        s.data["dcim/interfaces/"] += [nbif(301, 7, "eth0")]
        c = run(s, devs(sw("a", 1, {"p2": [100]})))
        self.assertEqual([w for w in s.writes if w[1].startswith("dcim/interfaces/")], [])
        self.assertTrue(any(n.CF_SEEN in w for w in c.warnings))

    def test_unknown_mac_gets_nothing(self):
        s = base_stub()
        run(s, devs(sw("a", 1, {"p2": [100]})))
        self.assertEqual([w for w in s.writes if "mac" in w[1] or "interfaces/3" in w[1]], [])

    def test_vm_macs_are_known_owners_not_an_unmanaged_switch(self):
        vm = [{"mac_address": mac(i), "assigned_object_type": "virtualization.vminterface", "assigned_object": {"id": i}} for i in (101, 102, 103)]
        host = [{"mac_address": mac(100), "assigned_object_type": "dcim.interface", "assigned_object": {"id": 301}}]
        s = base_stub(macs=vm + host)
        s.data["dcim/interfaces/"] += [nbif(301, 7, "eth0")]
        c = run(s, devs(sw("a", 1, {"p2": [100, 101, 102, 103]})))
        self.assertNotIn("skipped", kinds(c))
        self.assertEqual([w[2]["custom_fields"][n.CF_SEEN] for w in s.writes if w[1].startswith("dcim/interfaces/")], [[301]])

    def test_aged_out_mac_is_not_a_cable_miss(self):
        s = base_stub(cables=[cable(900, 11, 23, misses=2)])
        run(s, devs(sw("a", 1, {}), sw("b", 2, {})))  # both up, tables just quiet
        self.assertEqual([w for w in s.writes if w[1].startswith("dcim/cables")], [])

    def test_another_device_on_the_port_contradicts_the_link(self):
        s = base_stub(cables=[cable(900, 11, 23, misses=2)])
        a, b, c3 = sw("a", 1, {"p1": [3]}), sw("b", 2, {}), sw("c", 3, {"p1": [1]})
        s.data["dcim/devices/"].append(nbdev(3, "c"))
        run(s, devs(a, b, c3))
        self.assertIn(("DELETE", "dcim/cables/900/", None), s.writes)

    def test_platform_and_type_are_created_once_for_three_switches(self):
        s = Stub([nbdev(i, f"s{i}") for i in (1, 2, 3)])
        cs = {f"s{i}": n.Collected(f"s{i}", "swos", model="CRS328-24P-4S+", version="2.20") for i in (1, 2, 3)}
        run(s, cs)
        posts = [w[1] for w in s.writes if w[0] == "POST"]
        self.assertEqual(sorted(posts), ["dcim/device-types/", "dcim/manufacturers/", "dcim/platforms/"])

    def test_a_cable_is_deleted_once(self):
        # one tagged cable can block two observed links (replaced from both ends)
        s = base_stub()
        c = n.Collector(s, False, NOW)
        c.delete_cable(903)
        c.delete_cable(903)
        self.assertEqual(s.writes, [("DELETE", "dcim/cables/903/", None)])

    def test_a_404_on_delete_is_done(self):
        nb = n.NB("https://nb.invalid", "t")
        def fake(method, path, body=None):
            raise SystemExit(f"NetBox {method} {path}: HTTP 404")
        nb._req = fake
        self.assertEqual(nb.delete("dcim/cables/1/"), {})
        def boom(method, path, body=None):
            raise SystemExit(f"NetBox {method} {path}: HTTP 500")
        nb._req = boom
        with self.assertRaises(SystemExit):
            nb.delete("dcim/cables/1/")

    def test_a_4xx_skips_that_device_and_the_run_goes_on(self):
        s = base_stub(refuse={("PATCH", "dcim/devices/1/")})
        s.data["dcim/devices/"][0]["device_type"] = {"slug": "generic"}
        s.data["dcim/devices/"][1]["device_type"] = {"slug": "generic"}
        c = run(s, ab())
        self.assertEqual(c.errors, 1)
        self.assertIn(("PATCH", "dcim/devices/2/", s.writes[[w[1] for w in s.writes].index("dcim/devices/2/")][2]), s.writes)
        self.assertIn("device-failed", kinds(c))
        self.assertTrue([w for w in s.writes if w[1] == "dcim/cables/"])  # cabling still done


class DeviceFields(unittest.TestCase):
    def test_generic_type_replaced_only_while_generic(self):
        c = n.Collected("a", "routeros", model="RB5009UG+S+", serial="FAKE123", version="7.20.8")
        got = n.device_body(nbdev(1, "a", typ="generic"), c, 5, 8, NOW)
        self.assertEqual(got["body"]["device_type"], 8)
        self.assertEqual(got["body"]["serial"], "FAKE123")
        self.assertEqual(got["body"]["custom_fields"], {"os_version": "RouterOS 7.20.8", "facts_updated": NOW})
        got = n.device_body(nbdev(1, "a", typ="rb5009ug-s"), c, 5, 8, NOW)
        self.assertNotIn("device_type", got["body"])

    def test_swos_has_no_serial_and_second_run_changes_nothing(self):
        c = n.Collected("a", "swos", model="CRS328", serial="never", version="2.20")
        dev = nbdev(1, "a", typ="crs", platform={"id": 5})
        dev["custom_fields"] = {"os_version": "SwOS 2.20", "facts_updated": "x"}
        self.assertEqual(n.device_body(dev, c, 5, None, NOW)["body"], {})

    def test_missing_custom_fields_are_skipped(self):
        c = n.Collected("a", "swos", version="2.20")
        got = n.device_body(nbdev(1, "a", typ="crs", cf=False), c, 5, None, NOW)
        self.assertEqual(got["body"], {"platform": 5})

    def test_device_type_created_for_generic(self):
        s = Stub([nbdev(1, "a")], mfrs=[], types=[])
        c = n.Collected("a", "swos", model="CSS326-24G-2S+", version="2.20")
        run(s, {"a": c})
        self.assertEqual([w[1] for w in s.writes[:3]], ["dcim/platforms/", "dcim/manufacturers/", "dcim/device-types/"])
        patch = next(w for w in s.writes if w[0] == "PATCH")
        self.assertIn("device_type", patch[2])
        self.assertNotIn("name", patch[2])
        self.assertNotIn("status", patch[2])
        self.assertNotIn("tags", patch[2])

    def test_platform_names(self):
        self.assertEqual(n.platform_for(n.Collected("a", "routeros", version="7.20.8")), ("RouterOS 7", "routeros-7"))
        self.assertEqual(n.platform_for(n.Collected("a", "swos", version="2.20")), ("SwOS", "swos"))


class Selection(unittest.TestCase):
    def test_missing_tag_fails(self):
        with self.assertRaises(SystemExit) as e:
            n.select_devices(Stub([], tag=False))
        self.assertIn("does not exist", str(e.exception))

    def test_nothing_selected_fails(self):
        with self.assertRaises(SystemExit):
            n.select_devices(Stub([nbdev(1, "a", status="planned")]))

    def test_kind_ip_and_status_rules(self):
        devices = [nbdev(1, "a"), nbdev(2, "b", tags=("network-collector", "routeros")), nbdev(3, "c", tags=("network-collector",)),
                   nbdev(4, "d", status="planned"), nbdev(5, "e", ip="")]
        got = {d["name"]: d for d in n.select_devices(Stub(devices))}
        self.assertEqual((got["a"]["_kind"], got["a"]["_host"], got["a"]["_skip"]), ("swos", "172.20.250.2", ""))
        self.assertEqual(got["b"]["_kind"], "routeros")
        self.assertIn("exactly one", got["c"]["_skip"])
        self.assertEqual(got["d"]["_skip"], "not active")
        self.assertEqual(got["e"]["_skip"], "no primary IPv4")


class Tls(unittest.TestCase):
    def test_pins_per_host_with_router_fallback(self):
        pins = n.parse_fingerprints("172.20.250.4=" + "aa" * 32 + ", 172.20.250.6=" + "bb" * 32)
        self.assertEqual(n.fingerprint_for("172.20.250.4", pins, "cc" * 32), "aa" * 32)
        self.assertEqual(n.fingerprint_for("172.20.254.1", pins, "cc" * 32), "cc" * 32)
        self.assertEqual(n.fingerprint_for("172.20.250.9", pins, "cc" * 32), "")  # no pin: system CAs, fails closed

    def test_bad_map(self):
        with self.assertRaises(SystemExit):
            n.parse_fingerprints("nohash")


class RouterOS(unittest.TestCase):
    def test_build_routeros(self):
        c = n.build_routeros(
            "r", {"version": "7.20.8 (stable)"}, {"model": "RB5009UG+S+", "serial-number": "FAKE1"},
            [{"name": "ether1", "type": "ether", "mac-address": mac(9), "disabled": "false"},
             {"name": "bridge", "type": "bridge", "mac-address": mac(10)}],
            [{"name": "ether1", "speed": "1Gbps"}],
            [{"interface": "ether1,bridge", "mac-address": mac(2), "identity": "b", "discovered-by": "mndp,lldp", "interface-name": "p1"}],
            [{"on-interface": "ether1", "mac-address": mac(100), "local": "false"}, {"on-interface": "bridge", "mac-address": mac(10), "local": "true"}])
        self.assertEqual((c.version, c.serial, c.model), ("7.20.8", "FAKE1", "RB5009UG+S+"))
        self.assertEqual(list(c.ports), ["ether1"])
        self.assertEqual(c.ports["ether1"].speed_kbps, 1_000_000)
        self.assertEqual(c.own_macs, {mac(9), mac(10)})
        self.assertEqual(c.fdb, {"ether1": {mac(100)}})
        self.assertEqual(c.neighbours, [n.Neighbour("ether1", mac(2), "b", "p1", True)])


class FakeConn:
    """Stands in for discovery._Conn: answers /rest/<path> from a table, objects
    for /system/* and lists for menus, as RouterOS does."""
    routes: dict = {}
    seen: list = []

    def __init__(self, host, fingerprint, timeout):
        pass

    def request(self, method, path, headers=None):
        self.path = path

    def getresponse(self):
        key = self.path.removeprefix("/rest/")
        FakeConn.seen.append(key)
        if key not in FakeConn.routes:
            return type("R", (), {"status": 404, "read": lambda s: b"{}"})()
        import json
        body = json.dumps(FakeConn.routes[key]).encode()
        return type("R", (), {"status": 200, "read": lambda s: body})()

    def close(self):
        pass


class CollectRouterOS(unittest.TestCase):
    def setUp(self):
        self.old = n.disc._Conn
        n.disc._Conn = FakeConn
        FakeConn.seen = []
        FakeConn.routes = {
            "system/resource": {"version": "7.20.8 (stable)", "board-name": "RB5009UG+S+"},
            "system/routerboard": {"model": "RB5009UG+S+", "serial-number": "FAKE1"},
            "interface": [
                {"name": "ether1", "type": "ether", "mac-address": mac(9), "running": "true"},
                {"name": "sfp-sfpplus1", "type": "ether", "running": "false", "disabled": "true"},
                {"name": "bridge", "type": "bridge", "mac-address": mac(10)},
                {"name": "pppoe-out1", "type": "pppoe-out"}, {"name": "veth1", "type": "veth"}, {"name": "zt1", "type": "zerotier"}],
            "interface/ethernet": [{"name": "ether1", "speed": "10G-baseSR-LR"}, {"name": "sfp-sfpplus1", "speed": "1G-baseT-full"}],
            "ip/neighbor": [{"interface": "ether1,bridge", "mac-address": mac(2), "identity": "b", "discovered-by": "lldp"}],
            "interface/bridge/host": [{"on-interface": "ether1", "mac-address": mac(100)}],
        }

    def tearDown(self):
        n.disc._Conn = self.old

    def test_objects_and_lists_end_to_end(self):
        c = n.collect_routeros("r", "172.20.254.1", "pw", "")
        self.assertEqual((c.model, c.serial, c.version), ("RB5009UG+S+", "FAKE1", "7.20.8"))
        self.assertEqual(sorted(c.ports), ["ether1", "sfp-sfpplus1"])  # no pppoe, veth, zerotier, bridge
        self.assertEqual(c.ports["ether1"].speed_kbps, 10_000_000)
        self.assertEqual(c.ports["sfp-sfpplus1"].speed_kbps, 1_000_000)
        self.assertEqual((c.ports["ether1"].up, c.ports["sfp-sfpplus1"].enabled), (True, False))
        self.assertEqual(c.fdb, {"ether1": {mac(100)}})
        self.assertEqual([x.port for x in c.neighbours], ["ether1"])

    def test_http_error_fails_the_device(self):
        del FakeConn.routes["system/routerboard"]
        with self.assertRaises(RuntimeError):
            n.collect_routeros("r", "172.20.254.1", "pw", "")

    def test_a_list_where_an_object_is_expected_still_reads(self):
        FakeConn.routes["system/resource"] = [{"version": "7.20.8", "board-name": "x"}]
        self.assertEqual(n.collect_routeros("r", "172.20.254.1", "pw", "").version, "7.20.8")

    def test_speed_strings(self):
        for text, want in (("1Gbps", 1_000_000), ("10G-baseSR-LR", 10_000_000), ("2.5G-baseT", 2_500_000), ("100Mbps", 100_000), ("auto", None)):
            self.assertEqual(n._speed_kbps(text), want)


class SnmpLimits(unittest.TestCase):
    def test_walk_reports_truncation(self):
        base = (1, 3, 6, 1, 2, 1, 2, 2, 1, 2)
        s = n.Snmp.__new__(n.Snmp)
        it = iter((base + (i,), b"x", False) for i in range(1, 10))
        s._ask = lambda kind, oid: next(it)
        with self.assertRaises(n.SnmpError):
            n.Snmp.walk(s, base, limit=3)


class Output(unittest.TestCase):
    def test_report_has_names_and_counts_only(self):
        s = base_stub()
        c = run(s, ab(), check=True)
        text = n.report(c.actions, c.warnings, True, 2)
        self.assertTrue(text.startswith("planned: devices=2"))
        self.assertNotRegex(text, r"([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}")


if __name__ == "__main__":
    with contextlib.redirect_stdout(io.StringIO()):
        pass
    unittest.main()
