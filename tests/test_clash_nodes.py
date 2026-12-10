"""Clash nodes on the link-quality page: the YAML reader, sing-box outbounds, import, and the full-route helper."""
import http.server
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src" / "web"))
os.environ.setdefault("VPSSRV_DATA_KEY_FILE", "/nonexistent/vps-server-test-key")
import clash_nodes  # noqa: E402
import latency  # noqa: E402
from clash_nodes import ClashError  # noqa: E402
from latency import Latency, LatencyError  # noqa: E402

NOW = 1767268800
SINGBOX = ROOT / "third_party" / "sing-box" / "sing-box"

CONFIG = """\
# comment line
mixed-port: 7890
x-anytls: &anytls {type: anytls, sni: www.bing.com, skip-cert-verify: true, udp: true}
proxies:
- {<<: *anytls, name: "节点-直连", server: 203.0.113.15, port: 24443, password: "p#1"}  # trailing comment
- {<<: *anytls, name: '节点 ''中转''', server: 203.0.113.15, port: 18443, password: abc}
- name: vless-reality
  type: vless
  server: example.com
  port: 443
  uuid: 11111111-2222-3333-4444-555555555555
  flow: xtls-rprx-vision
  tls: true
  servername: www.microsoft.com
  client-fingerprint: chrome
  reality-opts:
    public-key: PUBKEY
    short-id: ab12
- name: ws-vmess
  type: vmess
  server: 203.0.113.7
  port: 8443
  uuid: 11111111-2222-3333-4444-555555555555
  alterId: 0
  cipher: auto
  network: ws
  ws-opts:
    path: /ray
    headers:
      Host: cdn.example.com
- {name: ss-plugin, type: ss, server: 203.0.113.8, port: 8388, cipher: aes-128-gcm, password: x, plugin: obfs}
- {name: wireguard, type: wireguard, server: 203.0.113.9, port: 51820}
proxy-groups:
- {name: Auto, type: url-test, proxies: [节点-直连, ws-vmess], url: "https://cp.cloudflare.com/generate_204"}
rules:
- DOMAIN-SUFFIX,example.com,Auto
- MATCH,DIRECT
"""


class YamlTest(unittest.TestCase):
    def test_reads_clash_nodes(self):
        nodes = clash_nodes.read_nodes(CONFIG)
        self.assertEqual([node["name"] for node in nodes],
                         ["节点-直连", "节点 '中转'", "vless-reality", "ws-vmess", "ss-plugin", "wireguard"])
        first = nodes[0]
        self.assertEqual((first["type"], first["server"], first["port"]), ("anytls", "203.0.113.15", 24443))
        self.assertEqual(first["options"]["password"], "p#1")
        self.assertEqual(first["options"]["sni"], "www.bing.com")  # from the merge key
        self.assertEqual(nodes[3]["options"]["ws-opts"]["headers"], {"Host": "cdn.example.com"})

    def test_bare_proxies_list_and_sections_the_reader_does_not_know(self):
        text = "- {name: a, type: ss, server: 1.2.3.4, port: 1, cipher: aes-128-gcm, password: x}\n"
        self.assertEqual(clash_nodes.read_nodes(text)[0]["name"], "a")
        # A block scalar elsewhere in the file: the nodes are still read from the proxies block.
        text = "script:\n  code: |\n    def main(): pass\nproxies:\n" + text
        self.assertEqual(clash_nodes.read_nodes(text)[0]["server"], "1.2.3.4")

    def test_errors(self):
        for text, code in (("", "text_required"), (None, "text_required"), ("port: 1\n", "no_proxies"),
                           ("proxies: [{name: a}]\n", "no_proxies"), ("proxies:\n- {name: a, type: ss\n", "invalid_yaml"),
                           ("x" * (clash_nodes.TEXT_LIMIT + 1), "text_too_long")):
            with self.subTest(code=code), self.assertRaises(ClashError) as caught:
                clash_nodes.read_nodes(text)
            self.assertEqual(str(caught.exception), code)
        many = "proxies:\n" + "".join(f"- {{name: n{index}, type: ss, server: 1.2.3.4, port: {index + 1}}}\n"
                                      for index in range(clash_nodes.NODE_LIMIT + 1))
        with self.assertRaises(ClashError):
            clash_nodes.read_nodes(many)


class ReviewFixTest(unittest.TestCase):
    """Inputs found by review: slow or huge parses, numbers as text, escapes, duplicate names."""

    def test_long_lines_parse_in_linear_time(self):
        for text in ("x: {a" + " " * 60000 + "b}", "a" + " " * 60000 + "b", "x: [" + "a, " * 20000 + "]"):
            started = time.monotonic()
            with self.assertRaises(ClashError):
                clash_nodes.read_nodes(text)
            self.assertLess(time.monotonic() - started, 1.0)
        with self.assertRaises(ClashError):
            clash_nodes.read_nodes("a: " + "b" * (clash_nodes.LINE_LIMIT + 1))
        with self.assertRaises(ClashError):
            clash_nodes.read_nodes("x: " + "[" * 500 + "]" * 500)

    def test_alias_bomb_is_never_expanded(self):
        lines = ["a: &a [x, x, x, x, x, x, x, x, x, x]"]
        for index in range(1, 9):
            lines.append(f"l{index}: &l{index} [" + ", ".join([f"*{'a' if index == 1 else 'l' + str(index - 1)}"] * 10) + "]")
        lines.append("proxies:\n- {name: z, type: vmess, server: a.com, port: 1, uuid: u, network: ws, ws-opts: {path: *l8, headers: {Host: *l8}}}")
        started = time.monotonic()
        node = clash_nodes.read_nodes("\n".join(lines) + "\n")[0]
        self.assertIsNone(clash_nodes.outbound(node, "t"))
        self.assertLess(time.monotonic() - started, 1.0)

    def test_numbers_stay_text_and_escapes(self):
        nodes = clash_nodes.read_nodes(
            'proxies:\n- {name: "a\\U0001F600\\x41", type: ss, server: 1.2.3.4, port: "8388", cipher: AES-128-GCM, password: 0123}\n'
            '- "name": quoted key\n  type: trojan\n  server: x.com\n  port: 443\n  password: 1.0\n')
        self.assertEqual(nodes[0]["name"], "a\U0001F600A")
        self.assertEqual(clash_nodes.outbound(nodes[0], "t")["password"], "0123")
        self.assertEqual(clash_nodes.outbound(nodes[0], "t")["method"], "aes-128-gcm")
        self.assertEqual(clash_nodes.outbound(nodes[1], "t")["password"], "1.0")
        with self.assertRaises(ClashError):
            clash_nodes.read_nodes('proxies:\n- {name: "bad \\q", type: ss, server: a, port: 1}\n')

    def test_multiline_flow_tags_and_block_anchor_fallback(self):
        text = ("note: |\n  free text\nbase: &base\n  type: ss\n  cipher: aes-128-gcm\n"
                "proxies:\n  - {name: a, type: ss,\n     server: 1.1.1.1, port: 2,\n     cipher: none, password: !!str 7}\n"
                "  - name: m\n    <<: *base\n    cipher: none\n    server: 2.2.2.2\n    port: 3\n    password: p\n")
        first, second = clash_nodes.read_nodes(text)
        self.assertEqual((first["server"], first["options"]["password"]), ("1.1.1.1", "7"))
        self.assertEqual((second["type"], second["options"]["cipher"]), ("ss", "none"))  # explicit key wins

    def test_names_are_compared_after_trimming(self):
        long = "n" * 90
        nodes = clash_nodes.read_nodes(f"proxies:\n- {{name: '{long}a', type: ss, server: a.com, port: 1}}\n"
                                       f"- {{name: '{long}b', type: ss, server: a.com, port: 2}}\n"
                                       "- {name: ' x ', type: ss, server: a.com, port: 3}\n- {name: x, type: ss, server: a.com, port: 4}\n")
        self.assertEqual([node["port"] for node in nodes], [1, 3])


class OutboundTest(unittest.TestCase):
    def setUp(self):
        self.nodes = {node["name"]: node for node in clash_nodes.read_nodes(CONFIG)}

    def test_anytls(self):
        self.assertEqual(clash_nodes.outbound(self.nodes["节点-直连"], "t"), {
            "tag": "t", "type": "anytls", "server": "203.0.113.15", "server_port": 24443, "password": "p#1",
            "tls": {"enabled": True, "server_name": "www.bing.com", "insecure": True}})

    def test_vless_reality_and_vmess_ws(self):
        vless = clash_nodes.outbound(self.nodes["vless-reality"], "t")
        self.assertEqual(vless["flow"], "xtls-rprx-vision")
        self.assertEqual(vless["tls"]["reality"], {"enabled": True, "public_key": "PUBKEY", "short_id": "ab12"})
        self.assertEqual(vless["tls"]["utls"], {"enabled": True, "fingerprint": "chrome"})
        vmess = clash_nodes.outbound(self.nodes["ws-vmess"], "t")
        self.assertEqual(vmess["transport"], {"type": "ws", "path": "/ray", "headers": {"Host": "cdn.example.com"}})
        self.assertNotIn("tls", vmess)

    def test_unsupported(self):
        self.assertIsNone(clash_nodes.outbound(self.nodes["ss-plugin"], "t"))
        self.assertIsNone(clash_nodes.outbound(self.nodes["wireguard"], "t"))
        # Options sing-box would read differently make the node entry-only instead of testing something else.
        for extra in ("encryption: mlkem768x25519plus", "flow: xtls-rprx-direct", "fingerprint: AB:CD",
                      "client-fingerprint: weird", "tls: true\n  reality-opts: {public-key: k, short-id: xyz}"):
            node = clash_nodes.read_nodes("proxies:\n- name: v\n  type: vless\n  server: a.com\n  port: 1\n"
                                          f"  uuid: u\n  tls: true\n  {extra}\n".replace("tls: true\n  tls: true", "tls: true"))[0]
            with self.subTest(extra=extra):
                self.assertIsNone(clash_nodes.outbound(node, "t"))
        for text in ("{name: s, type: ss, server: a, port: 1, cipher: rc5, password: p}",
                     "{name: s, type: socks5, server: a, port: 1, tls: true}",
                     "{name: s, type: socks5, server: a, port: 1, username: u}",
                     "{name: s, type: tuic, server: a, port: 1, uuid: u}",
                     "{name: s, type: hysteria2, server: a, port: 1, password: p, obfs: salamander}",
                     "{name: s, type: trojan, server: a, port: 1, password: p, ss-opts: {enabled: true}}"):
            with self.subTest(text=text):
                self.assertIsNone(clash_nodes.outbound(clash_nodes.read_nodes("proxies:\n- " + text + "\n")[0], "t"))

    def test_ws_upgrade_and_early_data(self):
        node = clash_nodes.read_nodes("proxies:\n- {name: w, type: vmess, server: a.com, port: 1, uuid: u, network: ws, "
                                      "ws-opts: {path: /p, v2ray-http-upgrade: true, headers: {Host: h.com}}}\n")[0]
        self.assertEqual(clash_nodes.outbound(node, "t")["transport"], {"type": "httpupgrade", "path": "/p", "host": "h.com"})
        node = clash_nodes.read_nodes("proxies:\n- {name: w, type: vmess, server: a.com, port: 1, uuid: u, network: ws, "
                                      "ws-opts: {path: /p, max-early-data: 2048}}\n")[0]
        self.assertEqual(clash_nodes.outbound(node, "t")["transport"], {"type": "ws", "path": "/p", "max_early_data": 2048})


class ImportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.lat = Latency(self.tmp, resolve=lambda host, port: None)

    def test_import_keeps_ids_by_name_and_replaces_the_list(self):
        result = self.lat.clash_import(CONFIG)
        self.assertEqual(result, {"added": 6, "updated": 0, "unsupported": 2})
        first = {node["name"]: node for node in self.lat.clash_summaries(now=NOW)["nodes"]}
        self.lat.record(first["节点-直连"]["id"] + "/route", NOW - 60, 40.0)
        self.lat.record(first["ws-vmess"]["id"], NOW - 60, 20.0)
        # Second import: 节点-直连 unchanged, ws-vmess moved to another server, the rest gone.
        text = CONFIG.split("- {<<: *anytls, name: '节点 ''")[0].replace("mixed-port", "allow-lan: true\nmixed-port")
        text += "- {name: ws-vmess, type: vmess, server: 203.0.113.70, port: 8443, uuid: u}\n"
        self.assertEqual(self.lat.clash_import(text), {"added": 0, "updated": 2, "unsupported": 0})
        data = self.lat.clash_summaries(now=NOW)
        second = {node["name"]: node for node in data["nodes"]}
        self.assertEqual(set(second), {"节点-直连", "ws-vmess"})
        self.assertEqual(second["节点-直连"]["id"], first["节点-直连"]["id"])
        self.assertEqual(second["节点-直连"]["route"]["rtt"], 40.0)
        self.assertIsNone(second["ws-vmess"]["entry"])  # new address: old history dropped
        self.assertEqual(data["url"], latency.DEFAULT_TEST_URL)
        self.assertEqual(data["engine"], "missing")
        # Saved: a new instance reads the same nodes.
        again = Latency(self.tmp, resolve=lambda host, port: None)
        self.assertEqual({node["name"] for node in again.clash_summaries(now=NOW)["nodes"]}, {"节点-直连", "ws-vmess"})

    def test_bad_text_remove_clear_and_settings(self):
        with self.assertRaises(LatencyError) as caught:
            self.lat.clash_import("hello: [")
        self.assertEqual(str(caught.exception), "no_proxies")
        self.lat.clash_import(CONFIG)
        nodes = self.lat.clash_summaries(now=NOW)["nodes"]
        self.lat.clash_remove(nodes[0]["id"])
        self.assertEqual(len(self.lat.clash_summaries(now=NOW)["nodes"]), 5)
        with self.assertRaises(LatencyError):
            self.lat.clash_remove("missing")
        self.lat.clash_remove()
        self.assertEqual(self.lat.clash_summaries(now=NOW)["nodes"], [])
        self.lat.clash_settings("http://www.gstatic.com/generate_204")
        self.assertEqual(self.lat.clash_summaries(now=NOW)["url"], "http://www.gstatic.com/generate_204")
        for url in ("ftp://x", "https://", "https://a b", 5, "https://" + "a" * 600):
            with self.subTest(url=url), self.assertRaises(LatencyError):
                self.lat.clash_settings(url)

    def test_reimport_never_shares_an_id(self):
        self.lat.clash_import("proxies:\n- {name: a, type: ss, server: a.com, port: 1, cipher: none, password: x}\n")
        state = self.lat._clash_state()
        state["nodes"].append({**state["nodes"][0], "name": "b"})  # an older import that gave two names one id
        self.lat.clash_import("proxies:\n- {name: a, type: ss, server: a.com, port: 1, cipher: none, password: x}\n"
                              "- {name: b, type: ss, server: a.com, port: 2, cipher: none, password: x}\n")
        ids = [node["id"] for node in self.lat._clash_state()["nodes"]]
        self.assertEqual(len(set(ids)), 2)

    def test_a_node_sing_box_rejects_becomes_entry_only(self):
        self.lat.clash_import("proxies:\n- {name: good, type: ss, server: a.com, port: 1, cipher: none, password: x}\n"
                              "- {name: bad, type: ss, server: b.com, port: 2, cipher: none, password: x}\n")
        ids = {node["name"]: node["id"] for node in self.lat._clash_state()["nodes"]}
        started = []

        class Helper:
            fresh_failure = False

            def ensure(helper, outbounds):
                tags = {item["tag"] for item in outbounds}
                helper.fresh_failure = ids["bad"] in tags
                started.append(tags)
                return not helper.fresh_failure

            def rejected(helper, outbounds):
                return {ids["bad"]}

            def delay(helper, tag, url):
                return 12.0

            def stop(helper):
                pass

            def state(helper, wanted):
                return "ready"

        self.lat.helper = Helper()
        self.lat.route_round()
        self.assertEqual(started, [{ids["good"], ids["bad"]}, {ids["good"]}])
        nodes = {node["name"]: node for node in self.lat.clash_summaries(now=NOW + 3600)["nodes"]}
        self.assertFalse(nodes["bad"]["supported"])
        self.assertTrue(nodes["good"]["supported"])

    def test_entries_are_probed_and_details_work(self):
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(8)
        self.addCleanup(server.close)
        port = server.getsockname()[1]
        lat = Latency(self.tmp)
        lat.clash_import(f"proxies:\n- {{name: local, type: ss, server: 127.0.0.1, port: {port}, cipher: aes-128-gcm, password: x}}\n")
        lat.probe_round()
        node = lat.clash_summaries()["nodes"][0]
        self.assertEqual(node["entry"]["sent"], 1)
        self.assertEqual(node["entry"]["loss"], 0)
        self.assertEqual(lat.detail(node["id"], kind="route")["name"], "local")
        self.assertEqual(lat.detail(node["id"])["address"], f"127.0.0.1:{port}")
        with self.assertRaises(LatencyError):
            lat.detail(node["id"], kind="other")


class _Ok(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - http.server API
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args):
        pass


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@unittest.skipUnless(SINGBOX.is_file() and os.access(SINGBOX, os.X_OK), "bundled sing-box not present")
class HelperTest(unittest.TestCase):
    """The real sing-box: a socks node pointing at a local sing-box socks inbound, test address on loopback."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Ok)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        self.url = f"http://127.0.0.1:{web.server_address[1]}/generate_204"
        self.socks = _free_port()
        config = Path(self.tmp) / "server.json"
        config.write_text(json.dumps({"log": {"level": "error"},
                                      "inbounds": [{"type": "socks", "listen": "127.0.0.1", "listen_port": self.socks}],
                                      "outbounds": [{"type": "direct"}]}))
        server = subprocess.Popen([str(SINGBOX), "run", "-c", str(config)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(server.wait)
        self.addCleanup(server.terminate)
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", self.socks), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)

    def test_full_route(self):
        lat = Latency(self.tmp, singbox=lambda: SINGBOX)
        self.addCleanup(lat.helper.stop)
        lat.clash_import(f"proxies:\n- {{name: up, type: socks5, server: 127.0.0.1, port: {self.socks}}}\n"
                         f"- {{name: down, type: socks5, server: 127.0.0.1, port: {_free_port()}}}\n")
        lat.clash_settings(self.url)
        lat.route_round()
        nodes = {node["name"]: node for node in lat.clash_summaries()["nodes"]}
        self.assertEqual(lat.clash_summaries()["engine"], "ready")
        self.assertEqual(nodes["up"]["route"]["loss"], 0)
        self.assertGreater(nodes["up"]["route"]["rtt"], 0)
        self.assertEqual(nodes["down"]["route"]["loss"], 100)
        # No helper config with the passwords is left behind.
        self.assertEqual(list(Path(self.tmp).glob("latency-helper-*")), [])
        process = lat.helper.process
        lat.clash_remove()
        lat.route_round()
        self.assertIsNotNone(process.poll())


if __name__ == "__main__":
    unittest.main()
