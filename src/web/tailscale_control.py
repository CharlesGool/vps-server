"""Small, allowlisted interface to the locally installed Tailscale client."""

import ipaddress
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

try:
    from .nft_runtime import tool as host_tool
except ImportError:  # Installed helpers are copied into one flat directory.
    from nft_runtime import tool as host_tool


BINARY = "/usr/local/bin/tailscale-vps-server"
UNIT = "vps-server-tailscale.service"
UNIT_PATH = Path("/etc/systemd/system") / UNIT
SOCKET = "/run/vps-server-tailscale/tailscaled.sock"
MEMORY_DROPIN = Path("/etc/systemd/system/vps-server-tailscale.service.d/30-memory.conf")
MEMORY_CONTENT = b"[Service]\nEnvironment=GOGC=10\n"
# An exit node or subnet router forwards its clients' packets, which the kernel only does with
# IP forwarding on (Tailscale's documentation says to turn it on). Kept here so it survives a reboot.
FORWARD_CONF = Path("/etc/sysctl.d/90-vps-server-tailscale.conf")
PROC_SYS = Path("/proc/sys")
VIRTUAL_LINKS = ("veth", "docker", "br-", "virbr", "vnet", "tailscale", "tun", "tap", "wg", "cni", "flannel", "lxc")
BOOL_SETTINGS = frozenset(("accept-dns", "accept-routes", "advertise-exit-node",
                           "shields-up", "snat-subnet-routes", "ssh",
                           "exit-node-allow-lan-access", "webclient"))


def call(*args, timeout=15):
    result = subprocess.run([BINARY, "--socket=" + SOCKET, *args], capture_output=True, text=True,
                            timeout=timeout, check=False)
    if result.returncode:
        raise RuntimeError("Tailscale command failed")
    return result.stdout


def read_json(*args):
    value = json.loads(call(*args))
    if not isinstance(value, dict):
        raise ValueError("unexpected Tailscale response")
    return value


def status():
    return read_json("status", "--json")


def prefs():
    return read_json("get", "--json")


def netcheck():
    return read_json("netcheck", "--format=json")


def normalize_routes(value):
    routes = []
    for item in value.split(","):
        item = item.strip()
        if not item:
            continue
        route = ipaddress.ip_network(item, strict=True)
        if route.is_multicast or route.is_unspecified or route.is_loopback:
            raise ValueError("invalid subnet route")
        routes.append(str(route))
    if len(routes) > 16 or len(set(routes)) != len(routes):
        raise ValueError("invalid subnet routes")
    return ",".join(routes)


def normalize_exit_node(value):
    value = value.strip()
    if value and not (re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}", value)
                      or _valid_tail_ip(value)):
        raise ValueError("invalid exit node")
    return value


def set_many(values):
    """Apply one group of validated settings in a single Tailscale request."""
    names = BOOL_SETTINGS | {"advertise-routes", "exit-node", "relay-server-port"}
    if not values or set(values) - names:
        raise ValueError("invalid Tailscale settings")
    flags = []
    for name, value in values.items():
        if name in BOOL_SETTINGS:
            if type(value) is not bool:
                raise ValueError("invalid Tailscale setting")
            flags.append(f"--{name}={'true' if value else 'false'}")
        elif name == "advertise-routes":
            flags.append("--advertise-routes=" + normalize_routes(value))
        elif name == "exit-node":
            flags.append("--exit-node=" + normalize_exit_node(value))
        else:
            value = value.strip()
            if value and (not value.isascii() or not value.isdecimal() or not 1 <= int(value) <= 65535):
                raise ValueError("invalid peer relay port")
            flags.append("--relay-server-port=" + value)
    call("set", *flags)


def connect(login_server="", auth_key=""):
    login_server = login_server.strip()
    if login_server:
        url = urlsplit(login_server)
        if (url.scheme != "https" or not url.hostname or url.username or url.password
                or url.query or url.fragment or len(login_server) > 255):
            raise ValueError("invalid control server URL")
    if len(auth_key) > 2048 or any(char in auth_key for char in "\r\n\0"):
        raise ValueError("invalid authentication key")
    command = ["up", "--timeout=10s"]
    if login_server:
        command.append("--login-server=" + login_server)
    key_path = None
    try:
        if auth_key:
            with tempfile.NamedTemporaryFile(mode="w", prefix="vps-tailscale-key-", delete=False) as temporary:
                key_path = Path(temporary.name)
                key_path.chmod(0o600)
                temporary.write(auth_key)
            command.append("--auth-key=file:" + str(key_path))
        return call(*command, timeout=13)
    finally:
        if key_path is not None:
            key_path.unlink(missing_ok=True)


def memory_mode():
    if MEMORY_DROPIN.is_symlink():
        raise ValueError("unsafe Tailscale memory drop-in")
    if not MEMORY_DROPIN.exists():
        return False
    if MEMORY_DROPIN.read_bytes() != MEMORY_CONTENT:
        raise ValueError("unrecognized Tailscale memory drop-in")
    return True


def set_memory_mode(enabled):
    if os.geteuid() != 0 or type(enabled) is not bool:
        raise PermissionError("root required")
    if not UNIT_PATH.is_file():
        raise FileNotFoundError("Tailscale service missing")
    if MEMORY_DROPIN.is_symlink():
        raise ValueError("unsafe Tailscale memory drop-in")
    previous = MEMORY_DROPIN.read_bytes() if MEMORY_DROPIN.is_file() else None
    if previous is not None and previous != MEMORY_CONTENT:
        raise ValueError("unrecognized Tailscale memory drop-in")
    if (previous is not None) == enabled:
        return
    MEMORY_DROPIN.parent.mkdir(parents=True, exist_ok=True)

    def replace(value):
        if value is None:
            MEMORY_DROPIN.unlink(missing_ok=True)
            return
        with tempfile.NamedTemporaryFile(mode="wb", dir=MEMORY_DROPIN.parent,
                                         prefix=".memory-", delete=False) as temporary:
            staged = Path(temporary.name)
            os.fchmod(temporary.fileno(), 0o644)
            temporary.write(value)
        try:
            os.replace(staged, MEMORY_DROPIN)
        finally:
            staged.unlink(missing_ok=True)

    try:
        replace(MEMORY_CONTENT if enabled else None)
        subprocess.run(["systemctl", "daemon-reload"], check=True, timeout=30)
        subprocess.run(["systemctl", "restart", UNIT], check=True, timeout=60)
        subprocess.run(["systemctl", "is-active", "--quiet", UNIT], check=True, timeout=10)
    except BaseException:
        replace(previous)
        subprocess.run(["systemctl", "daemon-reload"], check=False, timeout=30)
        subprocess.run(["systemctl", "restart", UNIT], check=False, timeout=60)
        raise


def forwarding_wanted(preferences):
    """Whether these settings make this device forward packets: an exit node or subnet routes."""
    return preferences.get("advertise-exit-node") is True or bool(str(preferences.get("advertise-routes") or "").strip())


def _read_sys(proc, key):
    try:
        return (proc / key).read_text().strip()
    except OSError:
        return None


def forwarding_active(proc=PROC_SYS):
    """IPv4 forwarding on, and IPv6 forwarding too where the kernel has IPv6."""
    ipv6 = _read_sys(proc, "net/ipv6/conf/all/forwarding")
    return _read_sys(proc, "net/ipv4/ip_forward") == "1" and ipv6 in (None, "1")


def forwarding_lines(proc=PROC_SYS):
    """The sysctl settings that turn forwarding on without losing IPv6 router advertisements.

    With IPv6 forwarding on, the kernel ignores router advertisements on an
    interface whose accept_ra is 1, so a host that gets its IPv6 default route
    by SLAAC would lose it. accept_ra 2 accepts them while forwarding; 0 (an
    interface configured statically, or by systemd-networkd in user space) is
    left alone. An interface already at 2 (the switch was turned off and on
    again) stays in the file, or it would fall back to 1 at the next boot. ``default`` covers
    interfaces that appear later.
    """
    lines = []
    conf = proc / "net/ipv6/conf"
    if (conf / "all/forwarding").exists():
        # Virtual links (containers, bridges, VPN tunnels) get no router advertisements worth keeping;
        # ``default`` still gives any of them that appear later accept_ra 2.
        names = sorted(item.name for item in conf.iterdir()
                       if item.name not in ("all", "lo") and not item.name.startswith(VIRTUAL_LINKS))
        for name in names:
            if _read_sys(proc, f"net/ipv6/conf/{name}/accept_ra") in ("1", "2"):
                # sysctl writes a dot in an interface name (eth0.100) as a slash.
                lines.append((f"net/ipv6/conf/{name}/accept_ra", f"net.ipv6.conf.{name.replace('.', '/')}.accept_ra", "2"))
        lines.append(("net/ipv6/conf/all/forwarding", "net.ipv6.conf.all.forwarding", "1"))
    lines.insert(0, ("net/ipv4/ip_forward", "net.ipv4.ip_forward", "1"))
    return lines


def set_forwarding(enabled, proc=PROC_SYS, conf_path=FORWARD_CONF):
    """Turn forwarding on now and at every boot, or stop keeping it on at boot.

    Turning the switch off never turns forwarding back off: it is one host-wide
    setting that port forwarding, Docker and others may rely on too (the same
    rule as port forwarding's ip_forward).
    """
    if os.geteuid() != 0 or type(enabled) is not bool:
        raise PermissionError("root required")
    if conf_path.is_symlink():
        raise ValueError("unsafe forwarding file")
    if not enabled:
        conf_path.unlink(missing_ok=True)
        return
    lines = forwarding_lines(proc)
    text = "# vps-server: Tailscale exit node / subnet routes need IP forwarding.\n" + \
        "".join(f"{key} = {value}\n" for _, key, value in lines)
    conf_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=conf_path.parent, prefix=".vps-server-", delete=False) as temporary:
        staged = Path(temporary.name)
        os.fchmod(temporary.fileno(), 0o644)
        temporary.write(text)
    try:
        os.replace(staged, conf_path)
    finally:
        staged.unlink(missing_ok=True)
    # accept_ra first, so no router advertisement is missed while forwarding turns on.
    for path, _, value in lines:
        if _read_sys(proc, path) != value:
            try:
                (proc / path).write_text(value + "\n")
            except FileNotFoundError:
                if "/accept_ra" not in path:
                    raise
                # An interface that went away meanwhile (a container's veth).
    if not forwarding_active(proc):
        raise RuntimeError("IP forwarding did not turn on")


def _valid_tail_ip(value):
    try:
        address = ipaddress.ip_address(value)
        return address in ipaddress.ip_network("100.64.0.0/10") or address in ipaddress.ip_network("fd7a:115c:a1e0::/48")
    except ValueError:
        return False


def peers(snapshot):
    result = []
    peer_map = snapshot.get("Peer") or {}
    if not isinstance(peer_map, dict):
        return result
    for peer in peer_map.values():
        if not isinstance(peer, dict):
            continue
        try:
            rx, tx = int(peer.get("RxBytes") or 0), int(peer.get("TxBytes") or 0)
        except (TypeError, ValueError):
            rx = tx = 0
        result.append({"id": str(peer.get("ID") or ""),
                       "name": str(peer.get("HostName") or peer.get("DNSName") or ""),
                       "exit_option": peer.get("ExitNodeOption") is True,
                       "selector": str(peer.get("DNSName") or "").rstrip("."),
                       "addresses": [str(ip) for ip in peer.get("TailscaleIPs", []) if isinstance(ip, str)],
                       "online": peer.get("Online") is True,
                       "os": str(peer.get("OS") or ""),
                       "relay": str(peer.get("Relay") or ""),
                       "rx": rx,
                       "tx": tx,
                       "last_seen": str(peer.get("LastSeen") or "")})
    return sorted(result, key=lambda peer: (not peer["online"], peer["name"].lower()))


def local_subnets():
    """Suggest directly connected IPv4 networks without changing routing."""
    try:
        result = subprocess.run([host_tool("ip"), "-j", "-4", "route", "show", "scope", "link"],
                                capture_output=True, text=True, timeout=5, check=True)
        routes = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    found = set()
    for route in routes if isinstance(routes, list) else []:
        if not isinstance(route, dict):
            continue
        try:
            network = ipaddress.ip_network(route.get("dst", ""), strict=True)
        except ValueError:
            continue
        if network.version == 4 and not (network.is_loopback or network.is_multicast or network.is_unspecified):
            found.add(str(network))
    return sorted(found)[:8]


if __name__ == "__main__":
    import sys
    if len(sys.argv) != 3 or sys.argv[1] not in ("memory", "forwarding") or sys.argv[2] not in ("on", "off"):
        raise SystemExit("invalid Tailscale helper action")
    if sys.argv[1] == "memory":
        set_memory_mode(sys.argv[2] == "on")
    else:
        set_forwarding(sys.argv[2] == "on")
