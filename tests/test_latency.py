"""Link quality (latency.py): targets, buckets, windows, probing on loopback, matrix and push."""
import os
import shutil
import socket
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "web"))
os.environ.setdefault("VPSSRV_DATA_KEY_FILE", "/nonexistent/vps-server-test-key")
import latency  # noqa: E402
from latency import Latency, LatencyError  # noqa: E402

# 2026-01-01 12:00 UTC; whole hours keep the bucket arithmetic readable.
NOW = 1767268800


class AddressTest(unittest.TestCase):
    def test_accepts_ip_domain_and_bracketed_ipv6(self):
        self.assertEqual(latency.parse_address("203.0.113.5:443"), ("203.0.113.5", 443))
        self.assertEqual(latency.parse_address(" Example.COM:22 "), ("example.com", 22))
        self.assertEqual(latency.parse_address("[2001:db8::1]:8443"), ("2001:db8::1", 8443))
        self.assertEqual(latency.address_text("2001:db8::1", 8443), "[2001:db8::1]:8443")

    def test_rejects_bad_addresses(self):
        for text in ("203.0.113.5", "203.0.113.5:0", "203.0.113.5:70000", "2001:db8::1:443", "[203.0.113.5]:1",
                     "exa mple.com:1", "-bad.com:1", "999.1.1.1:80", "", None, "host:port"):
            with self.subTest(text=text), self.assertRaises(LatencyError):
                latency.parse_address(text)

    def test_fleet_url_gives_the_console_address(self):
        self.assertEqual(latency.fleet_address("https://203.0.113.9:45004/"), ("203.0.113.9", 45004))
        with self.assertRaises(LatencyError):
            latency.fleet_address("http://203.0.113.9:45004")


class TargetsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.store = Latency(self.tmp)

    def test_add_edit_remove(self):
        row = self.store.add("Edge", "203.0.113.5:443")
        self.assertEqual(row["address"], "203.0.113.5:443")
        with self.assertRaises(LatencyError) as caught:
            self.store.add("Again", "203.0.113.5:443")
        self.assertEqual(str(caught.exception), "exists")
        with self.assertRaises(LatencyError):
            self.store.add("", "203.0.113.6:443")
        self.store.record(row["id"], NOW, 20.0)
        self.store.edit(row["id"], "Edge 2", "203.0.113.5:443")
        self.assertIn(row["id"], self.store.fine, "renaming keeps the history")
        self.store.edit(row["id"], "Edge 2", "203.0.113.7:443")
        self.assertNotIn(row["id"], self.store.fine, "a new address starts a new history")
        self.assertEqual(Latency(self.tmp).targets()[0]["host"], "203.0.113.7")
        self.store.remove(row["id"])
        self.assertEqual(self.store.targets(), [])
        with self.assertRaises(LatencyError):
            self.store.remove(row["id"])

    def test_limit(self):
        for index in range(latency.LIMIT):
            self.store.add(f"T{index}", f"203.0.113.{index + 1}:1")
        with self.assertRaises(LatencyError) as caught:
            self.store.add("One more", "198.51.100.1:1")
        self.assertEqual(str(caught.exception), "too_many")

    def test_sync_replaces_only_synced_targets(self):
        mine = self.store.add("Mine", "203.0.113.5:443")
        self.assertEqual(self.store.sync([{"name": "A", "host": "198.51.100.1", "port": 1},
                                          {"name": "B", "host": "198.51.100.2", "port": 2},
                                          {"name": "Dup of mine", "host": "203.0.113.5", "port": 443}]), 2)
        first = {row["name"]: row["id"] for row in self.store.targets()}
        self.store.record(first["B"], NOW, 10.0)
        self.store.sync([{"name": "B renamed", "host": "198.51.100.2", "port": 2}])
        rows = {row["name"]: row for row in self.store.targets()}
        self.assertEqual(set(rows), {"Mine", "B renamed"})
        self.assertEqual(rows["B renamed"]["id"], first["B"], "same address keeps its id and history")
        self.assertIn(first["B"], self.store.fine)
        self.assertEqual(rows["Mine"]["id"], mine["id"])
        with self.assertRaises(LatencyError):
            self.store.sync([{"name": "x", "host": "bad host", "port": 1}])
        with self.assertRaises(LatencyError):
            self.store.sync("nope")


class StatsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.store = Latency(self.tmp)
        self.target = self.store.add("T", "203.0.113.5:443")["id"]

    def test_merge_counts_loss_and_jitter(self):
        for rtt in (10.0, 14.0, None, 12.0):
            self.store.record(self.target, NOW - 30, rtt)
        stats = self.store.summaries("hour", 0, now=NOW)[0]["stats"]
        self.assertEqual(stats["sent"], 4)
        self.assertEqual(stats["loss"], 25.0)
        self.assertEqual(stats["rtt"], 12.0)
        self.assertEqual(stats["min"], 10.0)
        self.assertEqual(stats["max"], 14.0)
        # |14 - 10| and |12 - 14|: a lost round does not break the chain.
        self.assertEqual(stats["jitter"], 3.0)

    def test_all_lost(self):
        self.store.record(self.target, NOW - 30, None)
        stats = self.store.summaries("hour", 0, now=NOW)[0]["stats"]
        self.assertEqual((stats["rtt"], stats["jitter"], stats["loss"]), (None, None, 100.0))

    def test_windows(self):
        self.store.record(self.target, NOW - 600, 10.0)          # within the hour
        self.store.record(self.target, NOW - 5 * 3600, 30.0)     # within the day
        self.store.record(self.target, NOW - 3 * 86400, 50.0)    # within the week, 12:00 UTC
        self.store.record(self.target, NOW - 3 * 86400 - 15 * 3600, 70.0)  # 21:00 UTC: the evening peak in UTC
        rtt = {window: self.store.summaries(window, 0, now=NOW)[0]["stats"]["rtt"] for window in latency.WINDOWS}
        self.assertEqual(rtt["hour"], 10.0)
        self.assertEqual(rtt["day"], 20.0)
        self.assertEqual(rtt["week"], 40.0)
        self.assertEqual(rtt["peak"], 70.0)
        # In UTC+8 the 12:00 UTC sample is at 20:00 and the 21:00 UTC one at 05:00.
        self.assertEqual(self.store.summaries("peak", 480, now=NOW)[0]["stats"]["rtt"], 50.0)
        # UTC-3: the samples fall at 08:00, 04:00, 09:00 and 18:00.
        self.assertIsNone(self.store.summaries("peak", -180, now=NOW)[0]["stats"])
        with self.assertRaises(LatencyError):
            self.store.summaries("month", 0)
        with self.assertRaises(LatencyError):
            self.store.summaries("day", 9999)

    def test_detail_and_spark(self):
        self.store.record(self.target, NOW - 60, 10.0)
        self.store.record(self.target, NOW - 60, None)
        self.store.record(self.target, NOW - 2 * 3600, 30.0)
        detail = self.store.detail(self.target, 0, now=NOW)
        self.assertEqual(len(detail["slots"]), latency.DETAIL_SLOTS)
        self.assertEqual(detail["slots"][-1][0], NOW)
        self.assertEqual(detail["slots"][-2][1:], [10.0, 10.0, 10.0, 50.0])
        self.assertEqual(detail["hours"][11][1:], [10.0, 50.0])
        self.assertEqual(detail["hours"][10][1], 30.0)
        self.assertEqual(self.store.detail(self.target, 480, now=NOW)["hours"][19][1], 10.0)
        self.assertEqual(self.store.summaries("day", 0, now=NOW)[0]["spark"], [30.0, 10.0])
        with self.assertRaises(LatencyError):
            self.store.detail("missing")

    def test_history_survives_a_restart(self):
        self.store.record(self.target, NOW - 60, 10.0)
        self.store.save()
        # Saving prunes by the real clock; NOW is in the past, so check with fresh samples too.
        import time
        self.store.record(self.target, time.time(), 12.0)
        self.store.save()
        again = Latency(self.tmp)
        stats = again.summaries("hour", 0)[0]["stats"]
        self.assertEqual(stats["rtt"], 12.0)
        self.store.remove(self.target)
        self.store.save()
        self.assertEqual(Latency(self.tmp).fine, {})


class ProbeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_listening_and_refused_ports_answer(self):
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(8)
        self.addCleanup(server.close)
        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        closed_port = closed.getsockname()[1]
        closed.close()
        store = Latency(self.tmp, resolve=lambda host, port: (_ for _ in ()).throw(OSError("no such name")))
        open_id = store.add("Open", f"127.0.0.1:{server.getsockname()[1]}")["id"]
        refused_id = store.add("Refused", f"127.0.0.1:{closed_port}")["id"]
        name_id = store.add("Unknown", "no-such-name.invalid:443")["id"]
        store.probe_round()
        # The name is still being looked up in the first round: no result yet.
        self.assertNotIn(name_id, store.fine)
        for _ in range(50):
            if ("no-such-name.invalid", 443) in store.addresses:
                break
            import time
            time.sleep(0.02)
        store.probe_round()
        rows = {item["id"]: item["stats"] for item in store.summaries("hour")}
        self.assertEqual(rows[open_id]["loss"], 0.0)
        self.assertEqual(rows[refused_id]["loss"], 0.0)
        self.assertLess(rows[open_id]["rtt"], latency.TIMEOUT * 1000)
        self.assertEqual(rows[name_id]["loss"], 100.0)


class FleetTest(unittest.TestCase):
    HOSTS = [{"id": "a", "name": "Alpha", "url": "https://198.51.100.1:4000"},
             {"id": "b", "name": "Beta", "url": "https://198.51.100.2:4000"},
             {"id": "c", "name": "Old", "url": "https://198.51.100.3:4000"}]

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.store = Latency(self.tmp)

    def test_matrix(self):
        import time
        target = self.store.add("Alpha here", "198.51.100.1:4000")["id"]
        self.store.record(target, time.time(), 40.0)
        answers = {
            "a": (200, {"targets": [{"name": "Beta", "host": "198.51.100.2", "port": 4000, "rtt": 5.0, "jitter": 1.0, "loss": 0.0},
                                    {"name": "CF", "host": "1.1.1.1", "port": 443, "rtt": 3.0, "jitter": 0.5, "loss": 0.0},
                                    {"name": "Silent", "host": "192.0.2.1", "port": 1, "rtt": None, "loss": None}]}),
            "b": (200, {"targets": [{"name": "Alpha", "host": "198.51.100.1", "port": 4000, "rtt": 6.0, "jitter": 1.0, "loss": 1.0}]}),
            "c": (404, {}),
        }
        seen = []

        def fetch(row, path):
            seen.append(path)
            return answers[row["id"]]
        result = self.store.matrix(self.HOSTS, fetch, "Here", "week", 480)
        self.assertEqual(seen[0], "latency?window=week&tz=480")
        self.assertEqual([column["name"] for column in result["columns"]], ["Alpha", "Beta", "CF"])
        rows = {row["id"]: row for row in result["rows"]}
        self.assertEqual(rows["local"]["cells"]["198.51.100.1:4000"]["rtt"], 40.0)
        self.assertEqual(rows["a"]["column"], "198.51.100.1:4000")
        self.assertEqual(rows["b"]["cells"]["198.51.100.1:4000"]["loss"], 1.0)
        self.assertEqual(rows["c"], {"id": "c", "name": "Old", "local": False, "ok": False, "error": "unsupported",
                                     "column": "198.51.100.3:4000", "cells": {}})
        # Cached for a while; refresh asks again.
        self.store.matrix(self.HOSTS, fetch, "Here", "week", 480)
        self.assertEqual(len(seen), 3)
        self.store.matrix(self.HOSTS, fetch, "Here", "week", 480, refresh=True)
        self.assertEqual(len(seen), 6)

    def test_matrix_errors(self):
        def fetch(row, path):
            if row["id"] == "a":
                raise latency.LatencyError("unreachable")
            return (403, {"error": "feature_closed"}) if row["id"] == "b" else (401, {})
        rows = {row["id"]: row["error"] for row in self.store.matrix(self.HOSTS, fetch, "Here")["rows"] if not row["ok"]}
        self.assertEqual(rows, {"a": "unreachable", "b": "feature_closed", "c": "token_rejected"})

    def test_push_sends_each_host_the_others(self):
        sent = {}

        def send(row, body):
            sent[row["id"]] = body["targets"]
            return (200, {}) if row["id"] != "c" else (404, {})
        results = self.store.push(self.HOSTS, ["a", "b"], send)
        self.assertEqual(sent["a"], [{"name": "Beta", "host": "198.51.100.2", "port": 4000}])
        self.assertEqual(len(sent["b"]), 1)
        self.assertEqual(len(sent["c"]), 2)
        self.assertEqual(results["c"], {"ok": False, "error": "unsupported"})
        self.assertEqual(results["local"], {"ok": True})
        self.assertEqual({row["name"] for row in self.store.targets()}, {"Alpha", "Beta"})
        self.assertTrue(all(row["source"] == "fleet" for row in self.store.targets()))
        with self.assertRaises(LatencyError):
            self.store.push(self.HOSTS, "a", send)


if __name__ == "__main__":
    unittest.main()
