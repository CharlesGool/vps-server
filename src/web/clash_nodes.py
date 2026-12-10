"""Clash nodes for the link-quality page: read ``proxies`` from a Clash config, make sing-box outbounds.

The console has no YAML library (only the Python standard library), so this
reads the part of YAML that Clash configs use for nodes: block and flow
mappings and sequences (flow ones may span lines), quoted and plain scalars,
comments, anchors (``&a``), aliases (``*a``), merge keys (``<<: *a``) and the
``!!str`` tag. Plain scalars stay text except true/false/null, so a password
like ``012345`` keeps its digits; numbers are read where a number is meant.
Multi-line scalars (``|``, ``>``) and other tags are refused; when another
section of the file uses them, only the top-level anchors and the
``proxies`` block are read.

The reader works in time linear in the input (no backtracking regular
expressions on user text), refuses lines over ``LINE_LIMIT`` and nesting over
``DEPTH_LIMIT``, and never turns a collection into a string, so an input of a
few kilobytes cannot make it run for long or expand aliases into gigabytes.

``outbound(node, tag)`` turns one Clash node into a sing-box outbound for the
full-route test, or None when sing-box cannot test the same connection (an
unknown type, cipher or flow, a plugin, a certificate pin, ...): such a node
gets the entry measurement only, rather than a test of something else.
"""

import json
import re

NODE_LIMIT = 100
TEXT_LIMIT = 2 * 1024 * 1024
LINE_LIMIT = 64 * 1024
DEPTH_LIMIT = 64
NAME_LIMIT = 80

# What sing-box 1.13 accepts; anything else would stop the helper from starting.
SS_METHODS = frozenset((
    "none", "2022-blake3-aes-128-gcm", "2022-blake3-aes-256-gcm", "2022-blake3-chacha20-poly1305",
    "aes-128-gcm", "aes-192-gcm", "aes-256-gcm", "chacha20-ietf-poly1305", "xchacha20-ietf-poly1305",
    "aes-128-ctr", "aes-192-ctr", "aes-256-ctr", "aes-128-cfb", "aes-192-cfb", "aes-256-cfb",
    "rc4-md5", "chacha20-ietf", "xchacha20"))
VMESS_SECURITY = frozenset(("auto", "none", "zero", "aes-128-gcm", "chacha20-poly1305", "aes-128-ctr"))
UTLS = frozenset(("chrome", "firefox", "edge", "safari", "360", "qq", "ios", "android", "random", "randomized"))
VLESS_FLOWS = frozenset(("", "xtls-rprx-vision"))
TUIC_CONGESTION = frozenset(("cubic", "new_reno", "bbr"))
HY2_OBFS = frozenset(("salamander",))


class ClashError(ValueError):
    """The text cannot be read as a Clash config; the message is the error code."""


# -- YAML subset ------------------------------------------------------------------------------

ESCAPES = {"0": "\0", "a": "\a", "b": "\b", "t": "\t", "\t": "\t", "n": "\n", "v": "\v", "f": "\f",
           "r": "\r", "e": "\x1b", " ": " ", '"': '"', "/": "/", "\\": "\\", "N": "\x85", "_": "\xa0",
           "L": " ", "P": " "}
HEX_ESCAPES = {"x": 2, "u": 4, "U": 8}


def _quoted(text, index):
    """(string, next index) for the quoted scalar starting at text[index]."""
    quote = text[index]
    out = []
    index += 1
    while index < len(text):
        char = text[index]
        if quote == '"' and char == "\\":
            escape = text[index + 1:index + 2]
            if escape in HEX_ESCAPES:
                digits = text[index + 2:index + 2 + HEX_ESCAPES[escape]]
                if len(digits) != HEX_ESCAPES[escape] or not all(c in "0123456789abcdefABCDEF" for c in digits):
                    raise ClashError("invalid_yaml")
                try:
                    out.append(chr(int(digits, 16)))
                except (ValueError, OverflowError):
                    raise ClashError("invalid_yaml") from None
                index += 2 + len(digits)
                continue
            if escape not in ESCAPES:
                raise ClashError("invalid_yaml")
            out.append(ESCAPES[escape])
            index += 2
            continue
        if char == quote:
            if quote == "'" and text[index + 1:index + 2] == "'":
                out.append("'")
                index += 2
                continue
            return "".join(out), index + 1
        out.append(char)
        index += 1
    raise ClashError("invalid_yaml")


def _skip_quoted(text, index):
    """The index after the quoted scalar at text[index], or len(text) when it is not closed on this line."""
    quote = text[index]
    index += 1
    while index < len(text):
        char = text[index]
        if quote == '"' and char == "\\":
            index += 2
            continue
        if char == quote:
            if quote == "'" and text[index + 1:index + 2] == "'":
                index += 2
                continue
            return index + 1
        index += 1
    return len(text)


def _strip_comment(line):
    """The line without a trailing comment, and its flow bracket depth change, in one pass."""
    index, depth = 0, 0
    while index < len(line):
        char = line[index]
        if char in "\"'" and (index == 0 or line[index - 1] in " \t[{,:-"):
            index = _skip_quoted(line, index)
            continue
        if char == "#" and (index == 0 or line[index - 1] in " \t"):
            return line[:index].rstrip(), depth
        if char in "[{":
            depth += 1
        elif char in "]}":
            depth -= 1
        index += 1
    return line.rstrip(), depth


def _scalar(text):
    """A plain scalar: true/false/null typed, everything else (numbers included) kept as text."""
    text = text.strip()
    if text.startswith("!"):
        match = re.match(r"(!!str|!<[^>\s]*>)(\s+|$)", text)
        if not match:
            raise ClashError("unsupported_yaml")
        rest = text[match.end():]
        if rest[:1] in ("\"", "'"):
            value, end = _quoted(rest, 0)
            if rest[end:].strip():
                raise ClashError("invalid_yaml")
            return value
        return rest
    if text in ("", "~", "null", "Null", "NULL"):
        return None
    if text in ("true", "True", "TRUE"):
        return True
    if text in ("false", "False", "FALSE"):
        return False
    if text[0] in "|>%@`":
        raise ClashError("unsupported_yaml")
    return text


def _key_colon(text, start=0):
    """Index of the ":" that ends a plain block key (followed by a space or the end), or -1."""
    index = text.find(":", start)
    while index != -1:
        if index + 1 == len(text) or text[index + 1] in " \t":
            return index
        index = text.find(":", index + 1)
    return -1


class _Reader:
    """Parses one document of the YAML subset into dicts, lists and scalars."""

    def __init__(self, text):
        self.anchors = {}
        self.lines = []
        if text.startswith("﻿"):
            text = text[1:]
        raw_lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        pending, depth = None, 0
        for raw in raw_lines:
            if len(raw) > LINE_LIMIT:
                raise ClashError("invalid_yaml")
            if "\t" in raw[:len(raw) - len(raw.lstrip())]:
                raise ClashError("invalid_yaml")
            line, change = _strip_comment(raw)
            if pending is not None:
                # A flow collection that spans lines is joined into one line.
                if line.strip():
                    pending = (pending[0], pending[1] + " " + line.strip())
                    depth += change
                    if len(pending[1]) > LINE_LIMIT:
                        raise ClashError("invalid_yaml")
                if depth <= 0:
                    self.lines.append(pending)
                    pending = None
                continue
            if not line.strip() or line.strip() in ("---", "..."):
                continue
            entry = (len(line) - len(line.lstrip(" ")), line.strip())
            if change > 0:
                pending, depth = entry, change
            else:
                self.lines.append(entry)
        if pending is not None:
            raise ClashError("invalid_yaml")
        self.position = 0
        self.depth = 0

    def _deeper(self):
        self.depth += 1
        if self.depth > DEPTH_LIMIT:
            raise ClashError("invalid_yaml")

    # flow style: {a: 1, b: [x, y]}
    def flow(self, text, index):
        self._deeper()
        try:
            return self._flow(text, index)
        finally:
            self.depth -= 1

    def _flow(self, text, index):
        index = self._space(text, index)
        if index >= len(text):
            raise ClashError("invalid_yaml")
        char = text[index]
        if char == "{":
            result, index = {}, index + 1
            while True:
                index = self._space(text, index)
                if index >= len(text):
                    raise ClashError("invalid_yaml")
                if text[index] == "}":
                    return result, index + 1
                key, index = self._flow_key(text, index)
                value, index = self.flow(text, index)
                self._store(result, key, value)
                index = self._space(text, index)
                if index < len(text) and text[index] == ",":
                    index += 1
                elif index < len(text) and text[index] == "}":
                    return result, index + 1
                else:
                    raise ClashError("invalid_yaml")
        if char == "[":
            result, index = [], index + 1
            while True:
                index = self._space(text, index)
                if index >= len(text):
                    raise ClashError("invalid_yaml")
                if text[index] == "]":
                    return result, index + 1
                value, index = self.flow(text, index)
                result.append(value)
                index = self._space(text, index)
                if index < len(text) and text[index] == ",":
                    index += 1
                elif index < len(text) and text[index] == "]":
                    return result, index + 1
                else:
                    raise ClashError("invalid_yaml")
        if char in "\"'":
            return _quoted(text, index)
        if char in "*&":
            end = index + 1
            while end < len(text) and text[end] not in " \t,]}":
                end += 1
            name = text[index + 1:end]
            if not name:
                raise ClashError("invalid_yaml")
            if char == "*":
                if name not in self.anchors:
                    raise ClashError("invalid_yaml")
                return self.anchors[name], end
            value, end = self.flow(text, end)
            self.anchors[name] = value
            return value, end
        end = index
        while end < len(text) and text[end] not in ",]}":
            end += 1
        return _scalar(text[index:end]), end

    @staticmethod
    def _space(text, index):
        while index < len(text) and text[index] in " \t":
            index += 1
        return index

    def _flow_key(self, text, index):
        """(key, index after its ":") in a flow mapping."""
        if text[index] in "\"'":
            key, index = _quoted(text, index)
            index = self._space(text, index)
            if index >= len(text) or text[index] != ":":
                raise ClashError("invalid_yaml")
            return key, index + 1
        end = index
        while end < len(text):
            char = text[end]
            if char in ",{}[]":
                raise ClashError("invalid_yaml")
            if char == ":" and (end + 1 == len(text) or text[end + 1] in " \t[{\"'"):
                break
            end += 1
        if end >= len(text):
            raise ClashError("invalid_yaml")
        key = text[index:end].strip()
        if not key:
            raise ClashError("invalid_yaml")
        return key, end + 1

    def _store(self, mapping, key, value):
        if key == "<<":
            # Keys written in the mapping itself win over merged ones, before or after the merge.
            for item in value if isinstance(value, list) else [value]:
                if not isinstance(item, dict):
                    raise ClashError("invalid_yaml")
                for name, inner in item.items():
                    if name not in mapping:
                        mapping[name] = inner
            return
        if isinstance(key, str):
            mapping[key] = value

    # block style
    def block(self, indent):
        """The node whose lines start at ``indent`` (a mapping or a sequence)."""
        if self.position >= len(self.lines):
            return None
        level, text = self.lines[self.position]
        if level < indent:
            return None
        self._deeper()
        try:
            if text.startswith("- ") or text == "-":
                return self._sequence(level)
            return self._mapping(level)
        finally:
            self.depth -= 1

    def _value(self, rest, parent_indent):
        """The value after "key:" or "- ": inline, or a nested block on the following lines."""
        rest = rest.strip()
        anchor = None
        if rest.startswith("&"):
            end = 1
            while end < len(rest) and rest[end] not in " \t":
                end += 1
            anchor, rest = rest[1:end], rest[end:].strip()
            if not anchor:
                raise ClashError("invalid_yaml")
        if rest and rest[0] in "{[\"'*":
            # Flow collections, quoted scalars and aliases; nothing may follow them.
            value, end = self.flow(rest, 0)
            if rest[end:].strip():
                raise ClashError("invalid_yaml")
        elif rest:
            # In block context a plain scalar runs to the end of the line, commas included.
            value = _scalar(rest)
        else:
            nxt = self.lines[self.position] if self.position < len(self.lines) else None
            # A sequence may sit at the same indent as its key ("key:\n- a").
            if nxt and (nxt[0] > parent_indent or nxt[0] == parent_indent and nxt[1].startswith("- ")):
                value = self.block(nxt[0])
            else:
                value = None
        if anchor:
            self.anchors[anchor] = value
        return value

    @staticmethod
    def _split_key(text):
        """(key, rest after ":") of a block mapping line, or None when it is not "key: ..."."""
        if text[0] in "\"'":
            key, end = _quoted(text, 0)
            rest = text[end:].lstrip(" \t")
            if rest[:1] != ":" or (len(rest) > 1 and rest[1] not in " \t"):
                return None
            return key, rest[1:]
        colon = _key_colon(text)
        if colon <= 0:
            return None
        return text[:colon].rstrip(), text[colon + 1:]

    def _mapping(self, indent):
        result = {}
        while self.position < len(self.lines):
            level, text = self.lines[self.position]
            if level != indent or text.startswith("- ") or text == "-":
                if level > indent:
                    raise ClashError("invalid_yaml")
                break
            split = self._split_key(text)
            if split is None:
                raise ClashError("invalid_yaml")
            key, rest = split
            self.position += 1
            self._store(result, key, self._value(rest, indent))
        return result

    def _sequence(self, indent):
        result = []
        while self.position < len(self.lines):
            level, text = self.lines[self.position]
            if level != indent or not (text.startswith("- ") or text == "-"):
                if level > indent:
                    raise ClashError("invalid_yaml")
                break
            rest = text[1:].lstrip(" ")
            item_indent = indent + (len(text) - len(rest))
            # "- key: value" starts a mapping whose other keys line up with "key".
            if rest and rest[0] not in "{[*&!|>" and self._split_key(rest) is not None:
                self.lines[self.position] = (item_indent, rest)
                result.append(self.block(item_indent))
            else:
                self.position += 1
                result.append(self._value(rest, indent))
        return result


def parse_yaml(text):
    reader = _Reader(text)
    try:
        value = reader.block(0)
    except (RecursionError, IndexError, ValueError, TypeError, AttributeError) as error:
        if isinstance(error, ClashError):
            raise
        raise ClashError("invalid_yaml") from None
    if reader.position != len(reader.lines):
        raise ClashError("invalid_yaml")
    return value


# -- nodes ------------------------------------------------------------------------------------

def _proxies_part(text):
    """The top-level anchors (with their indented bodies), then the ``proxies:`` block."""
    kept, inside = [], False
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        top = bool(line) and not line[0].isspace() and not line.startswith("#")
        if top and not line.startswith("- ") and line != "-":
            stripped = _strip_comment(line)[0]
            colon = _key_colon(stripped)
            inside = stripped.startswith("proxies:") or (colon > 0 and stripped[colon + 1:].lstrip().startswith("&"))
        if inside:
            kept.append(line)
    return "\n".join(kept)


def _text(value):
    return value.strip() if isinstance(value, str) and value.strip() else None


def _port(value):
    if isinstance(value, str) and value.strip().isdecimal() and len(value.strip()) <= 5:
        number = int(value.strip())
        return number if 1 <= number <= 65535 else None
    return None


def read_nodes(text):
    """[{"name", "type", "server", "port", "options"}] from a Clash config or a bare ``proxies`` list."""
    if not isinstance(text, str) or not text.strip():
        raise ClashError("text_required")
    if len(text) > TEXT_LIMIT:
        raise ClashError("text_too_long")
    try:
        data = parse_yaml(text)
    except ClashError:
        # Rules and other sections may use YAML this reader does not know; the nodes need only
        # the top-level anchors and the proxies block.
        data = parse_yaml(_proxies_part(text))
    proxies = data.get("proxies") if isinstance(data, dict) else data
    if not isinstance(proxies, list):
        raise ClashError("no_proxies")
    nodes, seen = [], set()
    for item in proxies:
        if not isinstance(item, dict):
            continue
        name, kind, server, port = _text(item.get("name")), _text(item.get("type")), \
            _text(item.get("server")), _port(item.get("port"))
        if not name or not kind or not server or not port:
            continue
        name = name[:NAME_LIMIT].strip()
        if name in seen:
            continue
        seen.add(name)
        nodes.append({"name": name, "type": kind.lower(), "server": server, "port": port, "options": item})
    if not nodes:
        raise ClashError("no_proxies")
    if len(nodes) > NODE_LIMIT:
        raise ClashError("too_many")
    return nodes


class _Unsupported(Exception):
    """sing-box cannot test the same connection as this node."""


def _tls(options, enabled_by_default):
    enabled = options.get("tls", enabled_by_default)
    if enabled is not True:
        if enabled not in (False, None):
            raise _Unsupported
        return None
    # A pinned certificate or a private CA: mihomo pins the whole certificate, sing-box cannot do the same.
    if (_text(options.get("fingerprint")) or _text(options.get("ca")) or _text(options.get("ca-str"))) \
            and options.get("skip-cert-verify") is not True:
        raise _Unsupported
    tls = {"enabled": True}
    server_name = _text(options.get("sni")) or _text(options.get("servername")) or _text(options.get("peer"))
    if server_name:
        tls["server_name"] = server_name
    if options.get("skip-cert-verify") is True:
        tls["insecure"] = True
    alpn = options.get("alpn")
    if isinstance(alpn, str):
        alpn = [item.strip() for item in alpn.split(",") if item.strip()]
    if isinstance(alpn, list):
        if not all(isinstance(item, str) and item for item in alpn):
            raise _Unsupported
        if alpn:
            tls["alpn"] = alpn
    elif alpn is not None:
        raise _Unsupported
    fingerprint = options.get("client-fingerprint")
    if fingerprint is not None:
        fingerprint = _text(fingerprint)
        if not fingerprint or fingerprint.lower() not in UTLS:
            raise _Unsupported
        tls["utls"] = {"enabled": True, "fingerprint": fingerprint.lower()}
    reality = options.get("reality-opts")
    if reality is not None:
        if not isinstance(reality, dict) or not _text(reality.get("public-key")):
            raise _Unsupported
        short_id = reality.get("short-id")
        short_id = "" if short_id is None else short_id
        if not isinstance(short_id, str) or len(short_id) > 16 or len(short_id) % 2 \
                or any(char not in "0123456789abcdefABCDEF" for char in short_id):
            raise _Unsupported
        tls["reality"] = {"enabled": True, "public_key": _text(reality["public-key"]), "short_id": short_id}
        tls.setdefault("utls", {"enabled": True, "fingerprint": "chrome"})
    return tls


def _headers(value):
    if value is None:
        return {}
    if not isinstance(value, dict) or not all(isinstance(key, str) and isinstance(item, str) for key, item in value.items()):
        raise _Unsupported
    return dict(value)


def _transport(options):
    """The sing-box transport for ``network``, or None for plain TCP."""
    network = options.get("network")
    network = "tcp" if network is None else network
    if network == "tcp":
        return None
    if network == "ws":
        ws = options.get("ws-opts")
        if ws is None:
            ws = {}
        if not isinstance(ws, dict):
            raise _Unsupported
        path = ws.get("path") if ws.get("path") is not None else options.get("ws-path")
        if path is not None and not isinstance(path, str):
            raise _Unsupported
        headers = _headers(ws.get("headers") if ws.get("headers") is not None else options.get("ws-headers"))
        if ws.get("v2ray-http-upgrade") is True:
            transport = {"type": "httpupgrade", "path": path or "/"}
            host = headers.pop("Host", None) or headers.pop("host", None)
            if host:
                transport["host"] = host
            if headers:
                transport["headers"] = headers
            return transport
        if ws.get("v2ray-http-upgrade") not in (None, False):
            raise _Unsupported
        transport = {"type": "ws", "path": path or "/"}
        if headers:
            transport["headers"] = headers
        early = ws.get("max-early-data")
        if early is not None:
            if not (isinstance(early, str) and early.isdecimal() and len(early) <= 7):
                raise _Unsupported
            if int(early):
                transport["max_early_data"] = int(early)
                # Without a header name both mihomo and sing-box send early data in the path.
                header = ws.get("early-data-header-name")
                if header is not None:
                    if not _text(header):
                        raise _Unsupported
                    transport["early_data_header_name"] = _text(header)
        return transport
    if network == "grpc":
        grpc = options.get("grpc-opts")
        if grpc is None:
            grpc = {}
        if not isinstance(grpc, dict):
            raise _Unsupported
        name = grpc.get("grpc-service-name")
        if name is not None and not isinstance(name, str):
            raise _Unsupported
        return {"type": "grpc", "service_name": name or ""}
    if network == "h2":
        opts = options.get("h2-opts")
        if opts is None:
            opts = {}
        if not isinstance(opts, dict):
            raise _Unsupported
        transport = {"type": "http"}
        hosts = opts.get("host")
        if hosts is not None:
            if not isinstance(hosts, list) or not all(isinstance(item, str) for item in hosts):
                raise _Unsupported
            transport["host"] = hosts
        path = opts.get("path")
        if path is not None:
            if not isinstance(path, str):
                raise _Unsupported
            transport["path"] = path
        return transport
    raise _Unsupported


def _need(options, key):
    value = _text(options.get(key))
    if value is None:
        raise _Unsupported
    return value


def _outbound(node, tag):
    options = node["options"]
    kind = node["type"]
    base = {"tag": tag, "server": node["server"], "server_port": node["port"]}
    if options.get("plugin") is not None or options.get("dialer-proxy") is not None:
        raise _Unsupported
    if kind == "anytls":
        return {**base, "type": "anytls", "password": _need(options, "password"), "tls": _tls(options, True)}
    if kind == "ss":
        method = _need(options, "cipher").lower()
        if method not in SS_METHODS or options.get("udp-over-tcp") is True:
            raise _Unsupported
        return {**base, "type": "shadowsocks", "method": method, "password": _need(options, "password")}
    if kind == "trojan":
        ss = options.get("ss-opts")
        if ss is not None and (not isinstance(ss, dict) or ss.get("enabled") not in (None, False)):
            raise _Unsupported
        result = {**base, "type": "trojan", "password": _need(options, "password"), "tls": _tls(options, True)}
    elif kind == "vless":
        encryption = options.get("encryption")
        if encryption not in (None, "", "none"):
            raise _Unsupported
        flow = options.get("flow")
        flow = "" if flow is None else flow
        if not isinstance(flow, str) or flow not in VLESS_FLOWS:
            raise _Unsupported
        result = {**base, "type": "vless", "uuid": _need(options, "uuid")}
        if flow:
            result["flow"] = flow
        tls = _tls(options, False)
        if tls:
            result["tls"] = tls
    elif kind == "vmess":
        security = options.get("cipher")
        security = "auto" if security is None else _text(security)
        alter_id = options.get("alterId")
        alter_id = "0" if alter_id is None else alter_id
        if not security or security.lower() not in VMESS_SECURITY or \
                not (isinstance(alter_id, str) and alter_id.isdecimal() and len(alter_id) <= 5):
            raise _Unsupported
        result = {**base, "type": "vmess", "uuid": _need(options, "uuid"), "security": security.lower(),
                  "alter_id": int(alter_id)}
        tls = _tls(options, False)
        if tls:
            result["tls"] = tls
    elif kind in ("hysteria2", "hy2"):
        result = {**base, "type": "hysteria2", "password": _need(options, "password"), "tls": _tls(options, True)}
        obfs = options.get("obfs")
        if obfs is not None:
            obfs = _text(obfs)
            if not obfs or obfs.lower() not in HY2_OBFS:
                raise _Unsupported
            result["obfs"] = {"type": obfs.lower(), "password": _need(options, "obfs-password")}
        return result
    elif kind == "tuic":
        result = {**base, "type": "tuic", "uuid": _need(options, "uuid"), "password": _need(options, "password"),
                  "tls": _tls(options, True)}
        congestion = options.get("congestion-controller")
        if congestion is not None:
            congestion = _text(congestion)
            if not congestion or congestion.lower() not in TUIC_CONGESTION:
                raise _Unsupported
            result["congestion_control"] = congestion.lower()
        return result
    elif kind in ("socks5", "http"):
        result = {**base, "type": "socks" if kind == "socks5" else "http"}
        if options.get("username") is not None:
            result["username"] = _need(options, "username")
            result["password"] = _need(options, "password")
        if kind == "socks5":
            if options.get("tls") not in (None, False):
                raise _Unsupported
        else:
            tls = _tls(options, False)
            if tls:
                result["tls"] = tls
        return result
    else:
        raise _Unsupported
    transport = _transport(options)
    if transport:
        result["transport"] = transport
    return result


def outbound(node, tag):
    """A sing-box outbound equal to this Clash node, or None when sing-box cannot test the same connection."""
    try:
        return _outbound(node, tag)
    except (_Unsupported, TypeError, ValueError, AttributeError, KeyError):
        return None


def helper_config(outbounds, port, secret):
    """The sing-box config of the full-route helper: the nodes plus the Clash API on loopback."""
    return json.dumps({
        "log": {"level": "error"},
        "experimental": {"clash_api": {"external_controller": f"127.0.0.1:{port}", "secret": secret}},
        "outbounds": [{"type": "direct", "tag": "direct"}, *outbounds],
    })


def check_config(outbound_item):
    """A minimal config with one outbound, for ``sing-box check``."""
    return json.dumps({"log": {"level": "error"}, "outbounds": [{"type": "direct", "tag": "direct"}, outbound_item]})
