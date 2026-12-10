"""Link quality: latency, jitter and loss from this host to chosen targets.

Every ``ROUND_SECONDS`` the console opens one TCP connection to each target
(``host:port``) and times the handshake; an answer within ``TIMEOUT`` seconds
counts, a refused connection too (the RST also took one round trip), anything
else is a loss. Ten rounds a minute; jitter is the mean difference between
consecutive answered rounds. Results are kept as 5-minute buckets for a day
and hourly buckets for a week, in ``data/latency-history.json``; the targets
are in ``data/latency.json``. Both are written through ``secure_store``.

Targets come from this host (``source: "local"``) or from a central
management page (``source: "fleet"``), which replaces only its own targets.
"""

import errno
import hashlib
import http.client
import ipaddress
import json
import os
import re
import secrets
import selectors
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote, urlsplit

try:
    from . import clash_nodes, secure_store
    from .fleet import URL_RE
except ImportError:  # Installed helpers are copied into one flat directory.
    import clash_nodes
    import secure_store
    from fleet import URL_RE

LIMIT = 64
ROUND_SECONDS = 6
TIMEOUT = 1.0
FINE_SECONDS = 300
FINE_KEEP = 86400
HOUR_KEEP = 7 * 86400
SAVE_SECONDS = 600
RESOLVE_SECONDS = 300
WINDOWS = ("hour", "day", "week", "peak")
# The evening peak, in the viewer's local time: 20:00 to midnight.
PEAK_HOURS = range(20, 24)
DETAIL_SLOT = 600
DETAIL_SLOTS = 144
MATRIX_CACHE_SECONDS = 30
# Clash nodes: the full route is tested once a minute through a sing-box helper, like Clash's delay test.
ROUTE_SECONDS = 60
ROUTE_TIMEOUT_MS = 5000
ROUTE_WORKERS = 8
DEFAULT_TEST_URL = "https://cp.cloudflare.com/generate_204"
HELPER_RETRY_SECONDS = 600
ADDRESS_RE = re.compile(r"^(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9.-]{1,253}):(\d{1,5})$")
HOST_RE = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\.?$")
ANSWERED = (0, errno.ECONNREFUSED)
PENDING = object()


class LatencyError(ValueError):
    """A request the link-quality page refuses; the message is the error code."""


def parse_address(address):
    """``host:port`` (IPv6 in brackets) -> (host, port). Raises LatencyError("address_invalid")."""
    match = ADDRESS_RE.match(address.strip()) if isinstance(address, str) else None
    if not match:
        raise LatencyError("address_invalid")
    return check_host(match.group(1)), check_port(match.group(2))


def check_host(host):
    if not isinstance(host, str):
        raise LatencyError("address_invalid")
    host = host.strip()
    bracketed = host.startswith("[") and host.endswith("]")
    if bracketed:
        host = host[1:-1]
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        if bracketed and literal.version != 6:
            raise LatencyError("address_invalid")
        return str(literal)
    if bracketed or not HOST_RE.match(host) or host.replace(".", "").isdigit():
        raise LatencyError("address_invalid")
    return host.rstrip(".").lower()


def check_port(port):
    try:
        value = int(port)
    except (TypeError, ValueError):
        raise LatencyError("address_invalid") from None
    if isinstance(port, bool) or not 1 <= value <= 65535:
        raise LatencyError("address_invalid")
    return value


def check_name(name):
    name = name.strip() if isinstance(name, str) else ""
    if not 1 <= len(name) <= 40:
        raise LatencyError("name_invalid")
    return name


def address_text(host, port):
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def empty_row():
    # sent, answered, rtt sum, rtt min, rtt max, jitter sum, jitter count (times in ms)
    return [0, 0, 0.0, None, None, 0.0, 0]


def add_sample(row, rtt, previous):
    row[0] += 1
    if rtt is None:
        return
    row[1] += 1
    row[2] += rtt
    row[3] = rtt if row[3] is None else min(row[3], rtt)
    row[4] = rtt if row[4] is None else max(row[4], rtt)
    if previous is not None:
        row[5] += abs(rtt - previous)
        row[6] += 1


def merge(rows):
    """Combine bucket rows into {"rtt", "jitter", "loss", "min", "max", "sent"} (ms, %), or None."""
    sent = answered = jitter_count = 0
    total = jitter = 0.0
    low = high = None
    for row in rows:
        sent += row[0]
        answered += row[1]
        total += row[2]
        jitter += row[5]
        jitter_count += row[6]
        if row[3] is not None:
            low = row[3] if low is None else min(low, row[3])
        if row[4] is not None:
            high = row[4] if high is None else max(high, row[4])
    if not sent:
        return None
    return {"rtt": round(total / answered, 2) if answered else None,
            "jitter": round(jitter / jitter_count, 2) if jitter_count else (0.0 if answered else None),
            "loss": round(100.0 * (sent - answered) / sent, 2), "min": low, "max": high, "sent": sent}


def check_window(window, tz):
    if window not in WINDOWS:
        raise LatencyError("invalid_request")
    try:
        offset = int(tz)
    except (TypeError, ValueError):
        raise LatencyError("invalid_request") from None
    if not -840 <= offset <= 840:
        raise LatencyError("invalid_request")
    return window, offset


def local_hour(start, tz):
    """The hour of day (0-23) at ``start`` for a zone ``tz`` minutes east of UTC."""
    return int((start + tz * 60) // 3600) % 24


class Latency:
    def __init__(self, data_dir, active=None, resolve=None, singbox=None):
        self.data_dir = Path(data_dir)
        self.targets_path = self.data_dir / "latency.json"
        self.clash_path = self.data_dir / "latency-clash.json"
        self.history_path = self.data_dir / "latency-history.json"
        # The home switch: closed, no probes are sent.
        self.active = active or (lambda: True)
        self.resolve = resolve or self._getaddrinfo
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.fine = {}
        self.hourly = {}
        self.last_rtt = {}
        self.addresses = {}
        self.resolving = set()
        self.matrix_cache = {}
        self._targets = None
        self._clash = None
        self.helper = RouteHelper(self.data_dir, singbox or (lambda: None))
        self._load_history()

    # -- targets -------------------------------------------------------------------

    def _load_targets(self):
        try:
            data = json.loads(secure_store.read_text(self.targets_path))
        except FileNotFoundError:
            return []
        rows = data.get("targets") if isinstance(data, dict) else None
        result = []
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict) or not isinstance(row.get("id"), str):
                continue
            try:
                result.append({"id": row["id"], "name": check_name(row.get("name")), "host": check_host(row.get("host")),
                               "port": check_port(row.get("port")),
                               "source": "fleet" if row.get("source") == "fleet" else "local",
                               "added": int(row.get("added") or 0)})
            except LatencyError:
                continue
        return result

    def _rows(self):
        if self._targets is None:
            self._targets = self._load_targets()
        return self._targets

    def _save_targets(self, rows):
        secure_store.write_text(self.targets_path, json.dumps({"targets": rows}, ensure_ascii=False, indent=2))
        self._targets = rows
        self.matrix_cache.clear()

    def targets(self):
        with self.lock:
            return [dict(row) for row in self._rows()]

    @staticmethod
    def public(row):
        return {"id": row["id"], "name": row["name"], "host": row["host"], "port": row["port"],
                "address": address_text(row["host"], row["port"]), "source": row["source"]}

    def add(self, name, address):
        name = check_name(name)
        host, port = parse_address(address)
        with self.lock:
            rows = list(self._rows())
            if any((row["host"], row["port"]) == (host, port) for row in rows):
                raise LatencyError("exists")
            if len(rows) >= LIMIT:
                raise LatencyError("too_many")
            row = {"id": secrets.token_hex(6), "name": name, "host": host, "port": port, "source": "local",
                   "added": int(time.time())}
            self._save_targets(rows + [row])
        return self.public(row)

    def edit(self, target_id, name, address):
        name = check_name(name)
        host, port = parse_address(address)
        with self.lock:
            rows = [dict(row) for row in self._rows()]
            row = next((item for item in rows if item["id"] == target_id), None)
            if row is None:
                raise LatencyError("not_found")
            if any(item is not row and (item["host"], item["port"]) == (host, port) for item in rows):
                raise LatencyError("exists")
            moved = (row["host"], row["port"]) != (host, port)
            # Edited by hand, a synced target becomes this host's own; the next sync leaves it alone.
            row.update(name=name, host=host, port=port, source="local")
            self._save_targets(rows)
            if moved:
                self._forget(target_id)
        return self.public(row)

    def remove(self, target_id):
        with self.lock:
            rows = self._rows()
            kept = [row for row in rows if row["id"] != target_id]
            if len(kept) == len(rows):
                raise LatencyError("not_found")
            self._save_targets(kept)
            self._forget(target_id)

    def sync(self, entries):
        """Replace the targets a central management page set here; this host's own stay.

        ``entries`` is a list of {"name", "host", "port"}. A target already kept
        under the same address keeps its id and history.
        """
        if not isinstance(entries, list) or len(entries) > LIMIT:
            raise LatencyError("invalid_request")
        wanted = []
        for entry in entries:
            if not isinstance(entry, dict):
                raise LatencyError("invalid_request")
            key = (check_host(entry.get("host")), check_port(entry.get("port")))
            if key not in (item[1] for item in wanted):
                wanted.append((check_name(entry.get("name")), key))
        with self.lock:
            rows = self._rows()
            local = [row for row in rows if row["source"] == "local"]
            synced = {(row["host"], row["port"]): row for row in rows if row["source"] == "fleet"}
            taken = {(row["host"], row["port"]) for row in local}
            fresh = []
            for name, key in wanted:
                if key in taken:
                    continue
                old = synced.get(key)
                fresh.append({"id": old["id"] if old else secrets.token_hex(6), "name": name, "host": key[0],
                              "port": key[1], "source": "fleet", "added": old["added"] if old else int(time.time())})
            if len(local) + len(fresh) > LIMIT:
                raise LatencyError("too_many")
            kept_ids = {row["id"] for row in fresh}
            for row in synced.values():
                if row["id"] not in kept_ids:
                    self._forget(row["id"])
            self._save_targets(local + fresh)
            return len(fresh)

    def _forget(self, target_id):
        for key in (target_id, target_id + "/route"):
            self.fine.pop(key, None)
            self.hourly.pop(key, None)
            self.last_rtt.pop(key, None)

    # -- Clash nodes -------------------------------------------------------------------

    def _clash_state(self):
        if self._clash is None:
            try:
                data = json.loads(secure_store.read_text(self.clash_path))
            except FileNotFoundError:
                data = {}
            nodes = data.get("nodes") if isinstance(data, dict) else None
            url = data.get("url") if isinstance(data, dict) else None
            self._clash = {"url": url if isinstance(url, str) and check_test_url(url, quiet=True) else DEFAULT_TEST_URL,
                           "nodes": [node for node in nodes if isinstance(node, dict) and isinstance(node.get("id"), str)
                                     and isinstance(node.get("name"), str)] if isinstance(nodes, list) else []}
        return self._clash

    def _save_clash(self, state):
        secure_store.write_text(self.clash_path, json.dumps(state, ensure_ascii=False, indent=2))
        self._clash = state

    @staticmethod
    def _clash_entry(node):
        """(host, port) of the node's server when it is an address this page can probe, else None."""
        try:
            return check_host(node.get("server")), check_port(node.get("port"))
        except LatencyError:
            return None

    @classmethod
    def _clash_address(cls, node):
        entry = cls._clash_entry(node)
        return address_text(*entry) if entry else f'{node.get("server")}:{node.get("port")}'

    def clash_import(self, text):
        """Replace the nodes with those of a Clash config; a node with a known name keeps its id,
        and its history too unless its server or port changed."""
        try:
            nodes = clash_nodes.read_nodes(text)
        except clash_nodes.ClashError as error:
            raise LatencyError(str(error)) from None
        with self.lock:
            state = self._clash_state()
            old = {node["name"]: node for node in state["nodes"]}
            fresh = []
            added = updated = unsupported = 0
            used = set()
            for item in nodes:
                # Each previous entry is taken once, and no two nodes share an id (it is the sing-box tag).
                previous = old.pop(item["name"], None)
                if previous and previous["id"] in used:
                    previous = None
                node_id = previous["id"] if previous else secrets.token_hex(6)
                used.add(node_id)
                route = clash_nodes.outbound(item, node_id)
                unsupported += route is None
                if previous:
                    updated += 1
                    if (previous.get("server"), previous.get("port")) != (item["server"], item["port"]):
                        self._forget(node_id)
                else:
                    added += 1
                fresh.append({"id": node_id, "name": item["name"], "type": item["type"], "server": item["server"],
                              "port": item["port"], "outbound": route})
            if len(fresh) > clash_nodes.NODE_LIMIT:
                raise LatencyError("too_many")
            kept = {node["id"] for node in fresh}
            for node in state["nodes"]:
                if node["id"] not in kept:
                    self._forget(node["id"])
            self._save_clash({"url": state["url"], "nodes": fresh})
        return {"added": added, "updated": updated, "unsupported": unsupported}

    def clash_remove(self, node_id=None):
        """Delete one node, or all of them when ``node_id`` is None."""
        with self.lock:
            state = self._clash_state()
            kept = [node for node in state["nodes"] if node_id is not None and node["id"] != node_id]
            if node_id is not None and len(kept) == len(state["nodes"]):
                raise LatencyError("not_found")
            kept_ids = {node["id"] for node in kept}
            for node in state["nodes"]:
                if node["id"] not in kept_ids:
                    self._forget(node["id"])
            self._save_clash({"url": state["url"], "nodes": kept})

    def clash_settings(self, url):
        url = check_test_url(url)
        with self.lock:
            state = self._clash_state()
            self._save_clash({"url": url, "nodes": state["nodes"]})

    def clash_summaries(self, window="day", tz=0, now=None):
        window, tz = check_window(window, tz)
        now = time.time() if now is None else now
        with self.lock:
            state = self._clash_state()
            nodes = []
            for node in state["nodes"]:
                nodes.append({"id": node["id"], "name": node["name"], "type": node["type"],
                              "address": self._clash_address(node),
                              "supported": node.get("outbound") is not None,
                              "entry": merge(self._window_rows(node["id"], window, tz, now)),
                              "route": merge(self._window_rows(node["id"] + "/route", window, tz, now)),
                              "spark": self._spark(node["id"] + "/route", now)})
            url = state["url"]
        return {"nodes": nodes, "url": url, "engine": self.helper.state(any(node["supported"] for node in nodes))}

    def route_round(self):
        """Test the full route of every supported node once, through the sing-box helper."""
        with self.lock:
            state = self._clash_state()
            outbounds = [node["outbound"] for node in state["nodes"] if node.get("outbound")]
            url = state["url"]
        if not outbounds:
            self.helper.stop()
            return
        if not self.helper.ensure(outbounds):
            # One node sing-box rejects (an option it reads differently) must not stop the others:
            # find it, test it by entry only from now on, and start the helper with the rest.
            rejected = self.helper.rejected(outbounds) if self.helper.fresh_failure else set()
            if not rejected:
                return
            with self.lock:
                state = self._clash_state()
                nodes = [{**node, "outbound": None} if node["id"] in rejected else node for node in state["nodes"]]
                self._save_clash({"url": state["url"], "nodes": nodes})
            outbounds = [item for item in outbounds if item["tag"] not in rejected]
            if not outbounds or not self.helper.ensure(outbounds):
                return
        with ThreadPoolExecutor(max_workers=ROUTE_WORKERS) as pool:
            results = list(pool.map(lambda item: (item["tag"], self.helper.delay(item["tag"], url)), outbounds))
        now = time.time()
        with self.lock:
            known = {node["id"] for node in self._clash_state()["nodes"]}
            for node_id, delay in results:
                if node_id in known:
                    self.record(node_id + "/route", now, delay)

    # -- history -------------------------------------------------------------------

    def _load_history(self):
        try:
            data = json.loads(secure_store.read_text(self.history_path))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        for name, table in (("fine", self.fine), ("hourly", self.hourly)):
            section = data.get(name)
            if not isinstance(section, dict):
                continue
            for target_id, buckets in section.items():
                if not isinstance(buckets, list):
                    continue
                kept = {}
                for item in buckets:
                    if (isinstance(item, list) and len(item) == 8
                            and all(value is None or isinstance(value, (int, float)) for value in item)
                            and item[0] is not None and item[1] is not None and item[2] is not None):
                        kept[int(item[0])] = [int(item[1]), int(item[2] or 0), float(item[3] or 0), item[4], item[5],
                                              float(item[6] or 0), int(item[7] or 0)]
                if kept:
                    table[target_id] = kept
        self._prune(time.time())

    def save(self):
        with self.lock:
            self._prune(time.time())
            ids = {row["id"] for row in self._rows()}
            for node in self._clash_state()["nodes"]:
                ids.update((node["id"], node["id"] + "/route"))

            def dump(table):
                return {target_id: [[start, row[0], row[1], round(row[2], 2), row[3], row[4], round(row[5], 2), row[6]]
                                    for start, row in sorted(buckets.items())]
                        for target_id, buckets in table.items() if target_id in ids}
            text = json.dumps({"fine": dump(self.fine), "hourly": dump(self.hourly)}, separators=(",", ":"))
        try:
            secure_store.write_text(self.history_path, text)
        except (OSError, ValueError):
            pass

    def _prune(self, now):
        for table, keep in ((self.fine, FINE_KEEP + FINE_SECONDS), (self.hourly, HOUR_KEEP + 3600)):
            for target_id in list(table):
                buckets = table[target_id]
                for start in [start for start in buckets if start < now - keep]:
                    del buckets[start]
                if not buckets:
                    del table[target_id]

    def record(self, target_id, now, rtt):
        """One round's result for a target: the handshake time in ms, or None when lost."""
        previous = self.last_rtt.get(target_id)
        for table, width in ((self.fine, FINE_SECONDS), (self.hourly, 3600)):
            start = int(now) // width * width
            add_sample(table.setdefault(target_id, {}).setdefault(start, empty_row()), rtt, previous)
        if rtt is not None:
            self.last_rtt[target_id] = rtt

    # -- probing ---------------------------------------------------------------------

    @staticmethod
    def _getaddrinfo(host, port):
        family, _, _, _, sockaddr = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)[0]
        return family, sockaddr

    def _resolve_later(self, host, port):
        def work():
            try:
                result = self.resolve(host, port)
            except (OSError, UnicodeError, IndexError):
                result = None
            with self.lock:
                self.addresses[(host, port)] = (time.monotonic(), result)
                self.resolving.discard((host, port))
        self.resolving.add((host, port))
        threading.Thread(target=work, name="latency-resolve", daemon=True).start()

    def _address(self, host, port):
        """(family, sockaddr), None when the name does not resolve, PENDING before the first answer."""
        try:
            literal = ipaddress.ip_address(host)
        except ValueError:
            literal = None
        if literal is not None:
            return ((socket.AF_INET6, (host, port, 0, 0)) if literal.version == 6 else (socket.AF_INET, (host, port)))
        cached = self.addresses.get((host, port))
        if (cached is None or time.monotonic() - cached[0] > RESOLVE_SECONDS) and (host, port) not in self.resolving:
            self._resolve_later(host, port)
        return PENDING if cached is None else cached[1]

    def probe_round(self):
        """Time one TCP handshake to every target; record the results."""
        with self.lock:
            plan = [(row["id"], self._address(row["host"], row["port"])) for row in self._rows()]
            for node in self._clash_state()["nodes"]:
                entry = self._clash_entry(node)
                if entry:
                    plan.append((node["id"], self._address(*entry)))
        results = []
        selector = selectors.DefaultSelector()
        started = {}
        try:
            for target_id, address in plan:
                if address is PENDING:
                    continue
                if address is None:
                    results.append((target_id, None))
                    continue
                try:
                    sock = socket.socket(address[0], socket.SOCK_STREAM)
                except OSError:
                    results.append((target_id, None))
                    continue
                sock.setblocking(False)
                begin = time.perf_counter()
                code = sock.connect_ex(address[1])
                if code in (errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EAGAIN):
                    selector.register(sock, selectors.EVENT_WRITE, target_id)
                    started[sock] = begin
                    continue
                results.append((target_id, (time.perf_counter() - begin) * 1000 if code in ANSWERED else None))
                sock.close()
            deadline = time.perf_counter() + TIMEOUT
            while started:
                remaining = deadline - time.perf_counter()
                if remaining <= 0:
                    break
                for key, _ in selector.select(remaining):
                    sock = key.fileobj
                    elapsed = (time.perf_counter() - started.pop(sock)) * 1000
                    code = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                    results.append((key.data, round(elapsed, 3) if code in ANSWERED else None))
                    selector.unregister(sock)
                    sock.close()
            for sock in started:
                results.append((selector.get_key(sock).data, None))
                selector.unregister(sock)
                sock.close()
        finally:
            selector.close()
        now = time.time()
        with self.lock:
            known = {row["id"] for row in self._rows()} | {node["id"] for node in self._clash_state()["nodes"]}
            for target_id, rtt in results:
                if target_id in known:
                    self.record(target_id, now, rtt)

    def run(self):
        next_round = time.monotonic()
        last_save = time.monotonic()
        while not self.stop_event.is_set():
            try:
                if self.active() and (self.targets() or self._has_clash()):
                    self.probe_round()
            except Exception as error:  # noqa: BLE001 - one bad round must not end the loop
                print(f"latency: {error}", file=sys.stderr)
            if time.monotonic() - last_save >= SAVE_SECONDS:
                self.save()
                last_save = time.monotonic()
            next_round += ROUND_SECONDS
            if next_round < time.monotonic():
                next_round = time.monotonic() + ROUND_SECONDS
            self.stop_event.wait(max(0.0, next_round - time.monotonic()))

    def _has_clash(self):
        with self.lock:
            return bool(self._clash_state()["nodes"])

    def run_routes(self):
        while not self.stop_event.is_set():
            try:
                if self.active():
                    self.route_round()
                else:
                    self.helper.stop()
            except Exception as error:  # noqa: BLE001 - one bad round must not end the loop
                print(f"latency: {error}", file=sys.stderr)
            self.stop_event.wait(ROUTE_SECONDS)

    def start(self):
        threading.Thread(target=self.run, name="latency", daemon=True).start()
        threading.Thread(target=self.run_routes, name="latency-routes", daemon=True).start()

    def stop(self):
        self.stop_event.set()
        self.helper.stop()
        self.save()

    # -- reading -----------------------------------------------------------------------

    def _window_rows(self, target_id, window, tz, now):
        if window in ("hour", "day"):
            since = now - (3600 if window == "hour" else 86400)
            return [row for start, row in self.fine.get(target_id, {}).items() if start + FINE_SECONDS > since]
        since = now - HOUR_KEEP
        return [row for start, row in self.hourly.get(target_id, {}).items()
                if start + 3600 > since and (window == "week" or local_hour(start, tz) in PEAK_HOURS)]

    def _spark(self, target_id, now):
        """Hourly average handshake times over the last 24 hours (hours without an answer left out)."""
        buckets = self.hourly.get(target_id, {})
        values = []
        for start in sorted(buckets):
            if start + 3600 > now - 86400 and buckets[start][1]:
                values.append(round(buckets[start][2] / buckets[start][1], 2))
        return values

    def summaries(self, window="day", tz=0, now=None):
        window, tz = check_window(window, tz)
        now = time.time() if now is None else now
        with self.lock:
            return [{**self.public(row), "stats": merge(self._window_rows(row["id"], window, tz, now)),
                     "spark": self._spark(row["id"], now)} for row in self._rows()]

    def detail(self, target_id, tz=0, now=None, kind="entry"):
        """A target's last 24 hours in 10-minute slots and its week by hour of day.

        For a Clash node, ``kind`` "route" gives its full-route test instead of the entry handshake.
        """
        _, tz = check_window("day", tz)
        now = time.time() if now is None else now
        if kind not in ("entry", "route"):
            raise LatencyError("invalid_request")
        with self.lock:
            row = next((self.public(item) for item in self._rows() if item["id"] == target_id), None)
            node = next((item for item in self._clash_state()["nodes"] if item["id"] == target_id), None)
            if node is not None:
                row = {"id": node["id"], "name": node["name"], "address": self._clash_address(node)}
            if row is None or kind == "route" and node is None:
                raise LatencyError("not_found")
            key = target_id + "/route" if kind == "route" else target_id
            fine = self.fine.get(key, {})
            first = int(now) // DETAIL_SLOT * DETAIL_SLOT - (DETAIL_SLOTS - 1) * DETAIL_SLOT
            slots = []
            for index in range(DETAIL_SLOTS):
                start = first + index * DETAIL_SLOT
                stats = merge([bucket for when, bucket in fine.items() if start <= when < start + DETAIL_SLOT])
                slots.append([start, stats["rtt"], stats["min"], stats["max"], stats["loss"]] if stats else [start, None, None, None, None])
            by_hour = [[] for _ in range(24)]
            for start, bucket in self.hourly.get(key, {}).items():
                if start + 3600 > now - HOUR_KEEP:
                    by_hour[local_hour(start, tz)].append(bucket)
            hours = []
            for hour, rows in enumerate(by_hour):
                stats = merge(rows)
                hours.append([hour, stats["rtt"] if stats else None, stats["loss"] if stats else None])
            return {**row, "slots": slots, "hours": hours}

    # -- central management ----------------------------------------------------------------

    def matrix(self, fleet_hosts, fetch, local_name, window="day", tz=0, refresh=False):
        """Every watched console's results side by side.

        ``fetch(host_row, path)`` returns (status, payload) for a token API GET or
        raises an error whose text is the error code. Rows: this host, then each
        fleet host; columns: every measured address, fleet hosts first.
        """
        window, tz = check_window(window, tz)
        cache_key = (window, tz)
        cached = self.matrix_cache.get(cache_key)
        if cached and not refresh and time.monotonic() - cached[0] < MATRIX_CACHE_SECONDS:
            return cached[1]

        def remote(row):
            try:
                status, payload = fetch(row, f"latency?window={window}&tz={tz}")
            except ValueError as error:
                return {"ok": False, "error": str(error)}
            if status == 200 and isinstance(payload, dict) and isinstance(payload.get("targets"), list):
                return {"ok": True, "targets": payload["targets"]}
            if status == 404:
                return {"ok": False, "error": "unsupported"}
            if status == 403 and isinstance(payload, dict) and payload.get("error") == "feature_closed":
                return {"ok": False, "error": "feature_closed"}
            return {"ok": False, "error": "token_rejected" if status in (401, 403) else "unreachable"}

        with ThreadPoolExecutor(max_workers=max(1, min(16, len(fleet_hosts)))) as pool:
            answers = list(pool.map(remote, fleet_hosts))
        own = {}
        for row in fleet_hosts:
            try:
                own[row["id"]] = address_text(*fleet_address(row["url"]))
            except LatencyError:
                continue
        local = [{"host": item["host"], "port": item["port"], "name": item["name"], **(item["stats"] or {})}
                 for item in self.summaries(window, tz) if item["stats"]]
        sources = [{"id": "local", "name": local_name, "local": True, "ok": True, "targets": local}]
        sources += [{"id": row["id"], "name": row["name"], "local": False, **answer}
                    for row, answer in zip(fleet_hosts, answers)]
        columns = {}
        names = {own[row["id"]]: row["name"] for row in fleet_hosts if row["id"] in own}
        rows = []
        for source in sources:
            cells = {}
            for item in source.pop("targets", None) or []:
                try:
                    key = address_text(check_host(item.get("host")), check_port(item.get("port")))
                except LatencyError:
                    continue
                if not isinstance(item.get("rtt"), (int, float)) and not isinstance(item.get("loss"), (int, float)):
                    continue
                columns.setdefault(key, names.get(key) or str(item.get("name") or key)[:40])
                cells[key] = {name: item.get(name) for name in ("rtt", "jitter", "loss")}
            rows.append({**source, "column": own.get(source["id"]), "cells": cells})
        order = [own[row["id"]] for row in fleet_hosts if own.get(row["id"]) in columns]
        order += sorted((key for key in columns if key not in order), key=lambda key: columns[key])
        result = {"columns": [{"key": key, "name": columns[key]} for key in order], "rows": rows,
                  "window": window, "checked": int(time.time())}
        self.matrix_cache[cache_key] = (time.monotonic(), result)
        return result

    def push(self, fleet_hosts, chosen_ids, send):
        """Have every fleet host (and this one) measure the chosen fleet hosts.

        ``send(host_row, body)`` POSTs the token API ``latency/targets`` and returns
        (status, payload) or raises an error whose text is the error code.
        Returns {host id: {"ok", "error"?}}; this host's own result is under "local".
        """
        if not isinstance(chosen_ids, list) or not all(isinstance(item, str) for item in chosen_ids):
            raise LatencyError("invalid_request")
        entries = []
        for row in fleet_hosts:
            if row["id"] in chosen_ids:
                try:
                    host, port = fleet_address(row["url"])
                except LatencyError:
                    continue
                entries.append({"name": row["name"][:40], "host": host, "port": port})
        if len(entries) > LIMIT:
            raise LatencyError("too_many")

        def one(row):
            try:
                mine = fleet_address(row["url"])
            except LatencyError:
                mine = None
            body = {"targets": [entry for entry in entries if (entry["host"], entry["port"]) != mine]}
            try:
                status, payload = send(row, body)
            except ValueError as error:
                return {"ok": False, "error": str(error)}
            if status == 200:
                return {"ok": True}
            if status == 404:
                return {"ok": False, "error": "unsupported"}
            return {"ok": False, "error": (payload.get("error") if isinstance(payload, dict) else None) or "failed"}

        with ThreadPoolExecutor(max_workers=max(1, min(16, len(fleet_hosts)))) as pool:
            results = dict(zip((row["id"] for row in fleet_hosts), pool.map(one, fleet_hosts)))
        try:
            self.sync(entries)
            results["local"] = {"ok": True}
        except LatencyError as error:
            results["local"] = {"ok": False, "error": str(error)}
        self.matrix_cache.clear()
        return results


def fleet_address(url):
    """The host and port of a fleet console URL, checked like a target address."""
    match = URL_RE.match(url.strip()) if isinstance(url, str) else None
    if not match:
        raise LatencyError("address_invalid")
    return check_host(match.group(1)), check_port(match.group(2))


def check_test_url(url, quiet=False):
    """The full-route test address: an http(s) URL of at most 500 characters."""
    text = url.strip() if isinstance(url, str) and len(url) <= 500 else ""
    try:
        parts = urlsplit(text)
        good = parts.scheme in ("http", "https") and bool(parts.hostname) and not any(char.isspace() for char in text)
    except ValueError:
        good = False
    if not good:
        if quiet:
            return None
        raise LatencyError("url_invalid")
    return text


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class RouteHelper:
    """A sing-box process with the Clash nodes as outbounds and the Clash API on loopback.

    Its delay test (``GET /proxies/<tag>/delay``) is the same as Clash's: one
    HTTP request through the node to the test address. The config holds the
    node passwords, so it is written 0600 and deleted once sing-box has read it.
    """

    def __init__(self, data_dir, singbox):
        self.data_dir = Path(data_dir)
        self.singbox = singbox
        self.process = None
        self.port = None
        self.secret = None
        self.digest = None
        self.error = ""
        # The last config that failed to start, and when: it is not retried for HELPER_RETRY_SECONDS.
        self.failed = None
        self.fresh_failure = False
        self.lock = threading.Lock()
        # A config left by a console that stopped between writing and deleting it.
        for stale in self.data_dir.glob("latency-helper-*.json"):
            try:
                stale.unlink()
            except OSError:
                pass

    def state(self, wanted):
        """idle (no node to test), missing (no sing-box), failed, starting or ready."""
        if not wanted:
            return "idle"
        if not self.singbox():
            return "missing"
        if self.error:
            return "failed"
        process = self.process
        return "ready" if process and process.poll() is None else "starting"

    def ensure(self, outbounds):
        """Start or restart the helper for these outbounds; True when it is running."""
        binary = self.singbox()
        if not binary:
            self.stop()
            return False
        digest = hashlib.sha256(json.dumps(outbounds, sort_keys=True).encode()).hexdigest()
        self.fresh_failure = False
        with self.lock:
            if self.process and self.process.poll() is None and digest == self.digest:
                return True
        if self.failed and self.failed[0] == digest and time.monotonic() - self.failed[1] < HELPER_RETRY_SECONDS:
            return False
        self.stop()
        port, secret = free_port(), secrets.token_hex(16)
        path = self.data_dir / f"latency-helper-{secrets.token_hex(4)}.json"
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w") as handle:
            handle.write(clash_nodes.helper_config(outbounds, port, secret))
        ready = False
        process = None
        try:
            process = subprocess.Popen([str(binary), "run", "-c", str(path)], stdin=subprocess.DEVNULL,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, start_new_session=True)
            for _ in range(50):
                if process.poll() is not None:
                    break
                try:
                    socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                    ready = True
                    break
                except OSError:
                    time.sleep(0.1)
        except OSError as error:
            self.error = str(error)[-300:]
            self.failed, self.fresh_failure = (digest, time.monotonic()), True
            return False
        finally:
            try:
                path.unlink()
            except OSError:
                pass
        if not ready:
            if process.poll() is None:
                process.kill()
            output = b""
            try:
                output = process.communicate(timeout=5)[1] or b""
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
            lines = [line for line in output.decode("utf-8", "replace").splitlines() if line.strip()]
            self.error = (lines[-1] if lines else "sing-box did not start")[-300:]
            print(f"latency: {self.error}", file=sys.stderr)
            self.failed, self.fresh_failure = (digest, time.monotonic()), True
            return False
        # Keep reading its output so a full pipe never blocks it.
        threading.Thread(target=self._drain, args=(process,), name="latency-helper", daemon=True).start()
        with self.lock:
            self.process, self.port, self.secret, self.digest, self.error = process, port, secret, digest, ""
        return True

    def rejected(self, outbounds):
        """Tags of the outbounds that ``sing-box check`` refuses on their own."""
        binary = self.singbox()
        if not binary:
            return set()
        bad = set()
        for item in outbounds:
            path = self.data_dir / f"latency-helper-{secrets.token_hex(4)}.json"
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w") as handle:
                handle.write(clash_nodes.check_config(item))
            try:
                result = subprocess.run([str(binary), "check", "-c", str(path)], stdin=subprocess.DEVNULL,
                                        capture_output=True, timeout=20, check=False)
                if result.returncode:
                    bad.add(item["tag"])
            except (OSError, subprocess.SubprocessError):
                return set()
            finally:
                try:
                    path.unlink()
                except OSError:
                    pass
        return bad

    @staticmethod
    def _drain(process):
        try:
            for _ in process.stderr:
                pass
            process.stderr.close()
        except (OSError, ValueError):
            pass

    def delay(self, tag, url):
        """The node's delay in ms, or None when the test failed."""
        with self.lock:
            port, secret = self.port, self.secret
        if not port:
            return None
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=ROUTE_TIMEOUT_MS / 1000 + 3)
        try:
            connection.request("GET", f"/proxies/{quote(tag, safe='')}/delay?timeout={ROUTE_TIMEOUT_MS}&url={quote(url, safe='')}",
                               headers={"Authorization": "Bearer " + secret})
            response = connection.getresponse()
            body = response.read(4096)
            if response.status != 200:
                return None
            value = json.loads(body.decode("utf-8")).get("delay")
            return float(value) if isinstance(value, (int, float)) and value > 0 else None
        except (OSError, ValueError, http.client.HTTPException):
            return None
        finally:
            connection.close()

    def stop(self):
        with self.lock:
            process, self.process, self.port, self.secret, self.digest = self.process, None, None, None, None
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
