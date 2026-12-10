"""Privileged, fixed-action module manager for the authenticated console.

The Web process submits only a module name and action. This helper rechecks
installed state and uses the version-matched installer payload; no request
body or shell text becomes a command.
"""

import fcntl
import codecs
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import select
import shutil
import subprocess
import sys
import tarfile
import time

try:
    from . import online_assets
except ImportError:  # Installed helpers are copied into one flat directory.
    import online_assets

try:
    from .state_paths import data_dir as state_data_dir, install_state_file, state_dir
except ImportError:
    from state_paths import data_dir as state_data_dir, install_state_file, state_dir

try:
    from .node_state import STATE_PATH as NODE_STATE_PATH, read_inventory, write_inventory
except ImportError:
    from node_state import STATE_PATH as NODE_STATE_PATH, read_inventory, write_inventory

try:
    from .frp_control import client_names as frpc_names, client_unit as frpc_unit
except ImportError:  # Installed helpers are copied into one flat directory.
    from frp_control import client_names as frpc_names, client_unit as frpc_unit

try:
    from .host_checks import NFT_CODES, check as host_check, install_nft
except ImportError:
    from host_checks import NFT_CODES, check as host_check, install_nft


MODULES = ("web", "iperf3", "proxy", "frps", "tailscale", "caddy")
STANDALONE_MODULES = ("frpc",)
FEATURES = ("speedtest", "portfwd", "visitors", "terminal", "files",
            "monitor", "system", "updates", "processes", "services", "ports", "filemanager", "fleet", "latency",
            "backup", "tasks")
# Off until switched on, unlike the older features (on unless switched off).
DEFAULT_OFF_FEATURES = ("files",)
GROUPS = ("proxy_nodes", "frpc")
# Switches carried by an installed module: the IP certificate runs on Caddy.
CADDY_FEATURES = ("ipcert",)
PUBLIC_LISTENERS = ("web_http", "web_https")
# One home switch for both public pages; the job sets both listeners together.
PUBLIC_PAGE = "web_public"
UNITS = {
    "proxy": "vps-server-proxy.service",
    "frps": "vps-server-frps.service",
    "tailscale": "vps-server-tailscale.service",
    "caddy": "vps-server-caddy.service",
}
CADDY_TIMER = "vps-server-caddy-dns.timer"
CADDY_PORTS = ((80, "vps-server Caddy HTTP", "web_http", "vps-server Web HTTP"),
               (443, "vps-server Caddy HTTPS", "web_https", "vps-server Web HTTPS"))
FRPC_BINARY = Path("/usr/local/bin/frpc")
FRPC_UNIT = Path("/etc/systemd/system/frpc@.service")
FRPC_CONFIG_DIR = Path("/etc/frp")
FRPC_SHA256 = "522352244a4872beaa0ad6fa136c8cc8d2e993e72bcf49f9c8a1d9683770d80e"
# Earlier pinned clients this project may have installed (frp 0.71.0). Upgrades
# replace them; uninstall still recognizes them as this project's.
PREVIOUS_FRPC_SHA256 = ("f79fff8de3089ec711ff8bdd4b73e00dfe491a1c3d754983c8b0f8d58c21b068",)
IPERF_SHA256 = "f1924a042ef4074b5974b8985a235ad2fcb45d52d02cec46b0dfb45e269b9bf2"


IPERF_MIN = (3, 1)  # --json client output as the console parses it


def iperf_binary(prefix):
    """The bundled iperf3; a host copy only when it reports IPERF_MIN or newer."""
    bundled = Path(prefix) / "vendor" / "iperf3" / "iperf3"
    if bundled.is_file():
        return str(bundled)
    system = shutil.which("iperf3")
    if not system:
        return None
    try:
        words = subprocess.run([system, "--version"], capture_output=True, text=True,
                               timeout=10, check=False).stdout.split()
        version = tuple(int(part) for part in words[1].split(".")[:2])
    except (OSError, subprocess.SubprocessError, IndexError, ValueError):
        return None
    return system if version >= IPERF_MIN else None


def frpc_installed():
    return FRPC_BINARY.is_file() and FRPC_UNIT.is_file()


def frpc_group_enabled(prefix):
    """The module switch is independent of its individual instance units."""
    data = state_data_dir()
    flag = data / "frpc-group-enabled"
    if flag.is_file():
        return flag.read_text().strip() == "1"
    # Older deployments only wrote this file when the group was switched off.
    return not (data / "frpc-group-active.json").exists()


def installed_modules(prefix):
    state = install_state_file()
    if not state.is_file():
        return set()
    for line in state.read_text(encoding="utf-8").splitlines():
        if line.startswith("modules="):
            recorded = set(line[8:].split(',')) & set(MODULES)
            present = set()
            if "web" in recorded and (Path(prefix) / "app.py").is_file():
                present.add("web")
            if "iperf3" in recorded and iperf_binary(prefix):
                present.add("iperf3")
            for module in ("proxy", "frps", "tailscale", "caddy"):
                if module in recorded and Path(f"/etc/systemd/system/{UNITS[module]}").is_file():
                    present.add(module)
            if frpc_installed():
                present.add("frpc")
            return present
    return set()


def status_path(prefix):
    return state_data_dir() / "module-job.json"


def log_path(prefix):
    return state_data_dir() / "module-job.log"

def history_path(prefix):
    return state_data_dir() / "module-history.log"


class JobOutput:
    def __init__(self, current, history):
        self.current = current
        self.history = history

    def write(self, value):
        self.current.write(value)
        self.history.write(value)
        return len(value)

    def flush(self):
        self.current.flush()
        self.history.flush()


def run_logged(command, *, env=None, timeout):
    """Stream a child into both module logs without passing a fake fd to Popen."""
    process = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               bufsize=0)
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    deadline = time.monotonic() + timeout
    try:
        fd = process.stdout.fileno()
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(command, timeout)
            ready, _, _ = select.select([fd], [], [], min(remaining, 1.0))
            if not ready:
                continue
            chunk = os.read(fd, 4096)
            if not chunk:
                break
            sys.stdout.write(decoder.decode(chunk))
            sys.stdout.flush()
        tail = decoder.decode(b"", final=True)
        if tail:
            sys.stdout.write(tail)
            sys.stdout.flush()
        returncode = process.wait(timeout=max(0.1, deadline - time.monotonic()))
        if returncode:
            raise subprocess.CalledProcessError(returncode, command)
    except BaseException:
        if process.poll() is None:
            process.kill()
        process.wait()
        raise
    finally:
        process.stdout.close()


def feature_enabled(prefix, feature):
    if feature not in FEATURES:
        raise ValueError("unknown feature")
    flag = state_data_dir() / f"{feature}-enabled"
    if not flag.is_file():
        return feature not in DEFAULT_OFF_FEATURES
    return flag.read_text().strip() != "0"


def caddy_enabled():
    """Domain forwarding holds 80/443; the public page is off meanwhile."""
    return subprocess.run(["systemctl", "is-enabled", "--quiet", UNITS["caddy"]],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          check=False).returncode == 0


def public_listener_enabled(prefix, listener, default=True, *, own_setting=False):
    """Whether the public page serves this port. own_setting ignores Caddy."""
    if listener not in PUBLIC_LISTENERS:
        raise ValueError("unknown public listener")
    if not own_setting and caddy_enabled():
        return False
    flag = state_data_dir() / f"{listener.replace('_', '-')}-enabled"
    if flag.is_file():
        return flag.read_text().strip() == "1"
    legacy = state_data_dir() / "web-public-enabled"
    return legacy.read_text().strip() == "1" if legacy.is_file() else default


def set_feature(prefix, feature, enabled):
    if feature not in FEATURES:
        raise ValueError("unknown feature")
    flag = state_data_dir() / f"{feature}-enabled"
    flag.parent.mkdir(parents=True, exist_ok=True)
    previous = flag.read_bytes() if flag.exists() else None
    temp = flag.with_suffix(".tmp")
    temp.write_text("1\n" if enabled else "0\n")
    os.chmod(temp, 0o600)
    os.replace(temp, flag)
    if feature == "portfwd":
        try:
            wait_portfwd_applied(prefix, enabled, flag)
        except Exception:
            if previous is None:
                flag.unlink(missing_ok=True)
            else:
                temp.write_bytes(previous)
                os.chmod(temp, 0o600)
                os.replace(temp, flag)
            raise


def wait_portfwd_applied(prefix, enabled, flag):
    state = flag.stat()
    revision = [state.st_ino, state.st_mtime_ns]
    applied = state_data_dir() / "portfwd-applied.json"
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            status = json.loads(applied.read_text())
            if status.get("enabled") is enabled and status.get("revision") == revision:
                return
        except (OSError, ValueError):
            pass
        time.sleep(0.1)
    raise RuntimeError("Web did not apply the port forwarding switch")


def save_status(prefix, module, state, **details):
    target = status_path(prefix)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps({"module": module, "state": state, "at": int(time.time()), **details}) + "\n")
    os.chmod(temp, 0o600)
    os.replace(temp, target)


class PublicPortOccupied(RuntimeError):
    def __init__(self, port):
        self.port = port
        super().__init__(f"Port {port} is already in use")


class HostCheckFailed(RuntimeError):
    def __init__(self, codes):
        self.codes = codes
        super().__init__("host check failed: " + ", ".join(codes))


def wait_public_listener_applied(prefix, listeners, enabled, old_pid):
    status_file = state_data_dir() / "public-listeners.json"
    names = ["http" if listener == "web_http" else "https" for listener in listeners]
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            status = json.loads(status_file.read_text())
            items = [status[name] for name in names]
            if status["pid"] != old_pid and all(item["enabled"] == enabled for item in items):
                for item in items:
                    if enabled and not item["bound"]:
                        if item.get("reason") == "occupied":
                            raise PublicPortOccupied(item["port"])
                        raise RuntimeError(f"Port {item['port']} could not start")
                return
        except (OSError, ValueError, KeyError, TypeError):
            pass
        time.sleep(0.1)
    raise RuntimeError("Web did not report the public listener state")


def switch_web_setting(path, enabled):
    # The restart below drops the console for a moment. Wait first so the browser can load the
    # status page the job's redirect points to instead of hitting the restarting service.
    time.sleep(2)
    previous = path.read_bytes() if path.exists() else None
    path.write_text("1\n" if enabled else "0\n")
    os.chmod(path, 0o600)
    try:
        subprocess.run(["systemctl", "restart", "vps-server-web.service"], check=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        if previous is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(previous)
            os.chmod(path, 0o600)
        subprocess.run(["systemctl", "restart", "vps-server-web.service"], check=False, timeout=60)
        raise


def switch_public_listener(prefix, listeners, enabled):
    """Set the listed public listeners on or off with one Web restart, all or nothing."""
    from console_port import reserve_owned_port, release_owned_port
    unit_file = Path("/etc/systemd/system/vps-server-web.service")
    try:
        lines = unit_file.read_text().splitlines()
    except OSError as exc:
        raise RuntimeError("cannot determine public listener port") from exc
    plan = []
    for listener in listeners:
        key = "VPSSRV_PUBLIC_HTTP_PORT" if listener == "web_http" else "VPSSRV_PUBLIC_HTTPS_PORT"
        default = 80 if listener == "web_http" else 443
        try:
            recorded = next((line.split("=", 2)[2] for line in lines
                             if line.startswith("Environment=" + key + "=")), "")
            port = int(recorded or default)
        except ValueError as exc:
            raise RuntimeError("cannot determine public listener port") from exc
        owner = "vps-server Web HTTP" if listener == "web_http" else "vps-server Web HTTPS"
        path = state_data_dir() / f"{listener.replace('_', '-')}-enabled"
        plan.append((port, owner, path, path.read_bytes() if path.exists() else None))
    status_file = state_data_dir() / "public-listeners.json"
    try:
        old_pid = json.loads(status_file.read_text()).get("pid")
    except (OSError, ValueError, TypeError):
        old_pid = None
    reserved = []
    try:
        for port, owner, path, _ in plan:
            if enabled and reserve_owned_port(prefix, port, owner):
                reserved.append((port, owner))
            path.write_text("1\n" if enabled else "0\n")
            os.chmod(path, 0o600)
        subprocess.run(["systemctl", "restart", "vps-server-web.service"], check=True, timeout=60)
        wait_public_listener_applied(prefix, listeners, enabled, old_pid)
        if not enabled:
            for port, owner, _, _ in plan:
                release_owned_port(prefix, port, owner)
    except (OSError, ValueError, subprocess.SubprocessError, RuntimeError):
        for _, _, path, previous in plan:
            if previous is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(previous)
                os.chmod(path, 0o600)
        subprocess.run(["systemctl", "restart", "vps-server-web.service"], check=False, timeout=60)
        for port, owner in reserved:
            release_owned_port(prefix, port, owner)
        raise


KEPT_PROXY_CONFIG = Path("/etc/vps-server-proxy/config.json")


def kept_nodes(state_path=NODE_STATE_PATH):
    """Enabled nodes that an earlier uninstall kept together with their configuration."""
    state_path = Path(state_path)
    if not (state_path.is_file() and KEPT_PROXY_CONFIG.is_file()):
        return []
    return [node for node in json.loads(state_path.read_text()).get("nodes", [])
            if node.get("enabled", True)]


def reconcile_removed_nodes(prefix, installed, *, state_path=NODE_STATE_PATH,
                            lock_path=Path("/etc/vps-server-node.lock")):
    """Discard inventory entries left by a previously removed node module.

    Preserve the original inventory before changing it. Configurations of
    still-installed modules remain protected by the normal inventory checks.
    """
    state_path = Path(state_path)
    if KEPT_PROXY_CONFIG.is_file():
        return  # An uninstall kept the nodes together with their configuration.
    with Path(lock_path).open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        inventory = read_inventory(state_path=state_path, check_installed=False)
        if inventory is None:
            return
        kept = [node for node in inventory["nodes"] if "proxy" in installed]
        if len(kept) == len(inventory["nodes"]):
            return
        backup = state_data_dir() / f"node-inventory-before-reinstall-{time.time_ns()}.json"
        backup.write_bytes(state_path.read_bytes())
        os.chmod(backup, 0o600)
        inventory["nodes"] = kept
        write_inventory(inventory, state_path=state_path)
        print(f"Preserved removed node inventory: {backup}", flush=True)


def run_install(prefix, module):
    if module == "ipcert":
        return install_ipcert(prefix)
    # Stop before anything is changed; the console names each unmet need.
    def unmet():
        return [code for level, code in host_check(module, source=Path(prefix) / "installer-source",
                                                   prefix=prefix) if level == "error"]
    errors = unmet()
    if errors and set(errors) <= set(NFT_CODES):
        # Install the distribution's nftables instead of asking for a terminal.
        print("Installing nftables with apt ...", flush=True)
        if install_nft():
            errors = unmet()
    if errors:
        raise HostCheckFailed(errors)
    if module == "frpc":
        return install_frpc(prefix)
    if module == "iperf3":
        return install_iperf3(prefix)
    if module == "frps":
        return install_frps(prefix)
    requested = {"proxy"} if module == "proxy_nodes" else {module}
    source = Path(prefix) / "installer-source" / "deploy" / "install.sh"
    if not source.is_file():
        raise RuntimeError("installer payload unavailable; upgrade from a full checkout first")
    installed = installed_modules(prefix)
    if "web" not in installed:
        raise RuntimeError("the console module is unavailable")
    if requested <= installed:
        raise RuntimeError("module already installed")
    if requested & {"proxy"}:
        if Path("/etc/vps-server-anytls/config.json").is_file():
            raise RuntimeError("legacy AnyTLS service must be migrated by the full installer")
        if "proxy" not in installed:
            subprocess.run(["systemctl", "stop", "vps-server-node-meter.service"],
                           check=False, timeout=60)
        reconcile_removed_nodes(prefix, installed)
    # Only the requested module: Web and the other modules keep running as they are.
    selected = [item for item in MODULES if item in requested]
    disabled = [item for item in installed if item in UNITS and
                subprocess.run(["systemctl", "is-enabled", "--quiet", UNITS[item]],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode != 0]
    env = dict(os.environ, PREFIX=str(prefix), VPSSRV_MODULES=','.join(selected), VPSSRV_MODULE_ONLY="1",
               TERM="dumb", NO_COLOR="1", DEBIAN_FRONTEND="noninteractive", VPSSRV_INSTALL_WORKER="1")
    env.pop("VPSSRV_INSTALL_JOB_DIR", None)
    env.pop("VPSSRV_SETUP_PUBLIC", None)
    # The installer owns package dependencies, node inventory, service units,
    # preservation of all prior credentials, and the installed-module record.
    restored = kept_nodes() if "proxy" in requested and "proxy" not in installed else []
    registered = []
    if restored:
        from node_control import NodeControlError, _node_port_row
        current = None
        try:
            for current in restored:
                if _node_port_row(current["port"], current["id"], True):
                    registered.append(current)
        except NodeControlError as exc:
            for node in reversed(registered):
                _node_port_row(node["port"], node["id"], False)
            # Name the port instead of the internal error, so the console can show it.
            raise PublicPortOccupied(current["port"]) from exc
        except BaseException:
            for node in reversed(registered):
                _node_port_row(node["port"], node["id"], False)
            raise
    try:
        run_logged(["/usr/bin/bash", str(source)], env=env, timeout=900)
        if restored:
            from node_control import HostBackend
            backend = HostBackend()
            for node in restored:
                backend.firewall(node["port"], True, node["protocol"])
            print(f"Restored {len(restored)} node(s) kept by the earlier uninstall.", flush=True)
    except BaseException:
        if registered:
            from node_control import _node_port_row
            for node in reversed(registered):
                _node_port_row(node["port"], node["id"], False)
        raise
    finally:
        # A module install must not silently re-enable a prior module.
        for item in disabled:
            subprocess.run(["systemctl", "disable", "--now", UNITS[item]], check=True, timeout=60)
        # The installer may have stopped Web while checking listeners.
        if subprocess.run(["systemctl", "is-active", "--quiet", "vps-server-web.service"],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
            subprocess.run(["systemctl", "start", "vps-server-web.service"], check=True, timeout=60)
    if not requested <= installed_modules(prefix):
        raise RuntimeError("module was not recorded as installed")


def install_ipcert(prefix):
    """Install Caddy for the IP certificate alone: domain forwarding stays off."""
    run_install(prefix, "caddy")
    sites = _caddy_sites()
    sites.set_domains_enabled(False)
    try:
        switch_ipcert(prefix, True)
    except BaseException:
        sync_caddy(prefix)  # Nothing needs Caddy then; let the public page have 80/443 back.
        raise


def install_iperf3(prefix):
    """Install the verified offline binary without touching existing nodes."""
    prefix = Path(prefix)
    if "web" not in installed_modules(prefix):
        raise RuntimeError("the console module is unavailable")
    if "iperf3" in installed_modules(prefix):
        raise RuntimeError("module already installed")
    state = install_state_file()
    if not state.is_file():
        raise RuntimeError("installed-module record is unavailable")
    lines = state.read_text(encoding="utf-8").splitlines(keepends=True)
    for index, line in enumerate(lines):
        if line.startswith("modules="):
            modules = line.removeprefix("modules=").strip().split(",")
            if "iperf3" not in modules:
                modules.append("iperf3")
            lines[index] = "modules=" + ",".join(modules) + "\n"
            break
    else:
        raise RuntimeError("installed-module record has no modules field")
    source = prefix / "installer-source" / "third_party" / "iperf3" / "iperf3"
    if not source.is_file() or hashlib.sha256(source.read_bytes()).hexdigest() != IPERF_SHA256:
        raise RuntimeError("verified bundled iperf3 is unavailable")
    destination = prefix / "vendor" / "iperf3" / "iperf3"
    destination.parent.mkdir(parents=True, exist_ok=True)
    staged = destination.with_suffix(".tmp")
    try:
        shutil.copyfile(source, staged)
        os.chmod(staged, 0o755)
        os.replace(staged, destination)
    finally:
        staged.unlink(missing_ok=True)
    switch_web_setting(state_data_dir() / "iperf3-enabled", True)
    temp = state.with_suffix(".tmp")
    temp.write_text("".join(lines), encoding="utf-8")
    os.chmod(temp, state.stat().st_mode & 0o777)
    os.replace(temp, state)


def install_frps(prefix):
    """Install FRPS without touching unrelated node services or credentials."""
    prefix = Path(prefix)
    if "web" not in installed_modules(prefix):
        raise RuntimeError("the console module is unavailable")
    if "frps" in installed_modules(prefix):
        raise RuntimeError("module already installed")
    source = prefix / "installer-source" / "deploy" / "frps" / "setup-frps.sh"
    if not source.is_file():
        raise RuntimeError("installer payload unavailable; upgrade from a full checkout first")
    from console_port import reserve_owned_port, release_owned_port
    config = Path("/etc/vps-server-frps/frps.toml")
    if config.is_file():
        listener = managed_listener("frps")
    else:
        requested = os.environ.get("FRPS_BIND_PORT", "")
        if requested and (not requested.isascii() or not requested.isdecimal()):
            raise ValueError("invalid FRPS bind port")
        listener = (int(requested or "7000"), "vps-server frps")
    reserve_owned_port(prefix, *listener)
    env = dict(os.environ, PREFIX=str(prefix), TERM="dumb", NO_COLOR="1")
    state = install_state_file()
    original_state = state.read_bytes()
    try:
        run_logged(["/usr/bin/bash", str(source)], env=env, timeout=300)
        if managed_listener("frps") != listener:
            raise RuntimeError("FRPS bind port changed during module installation")
        lines = original_state.decode("utf-8").splitlines(keepends=True)
        for index, line in enumerate(lines):
            if line.startswith("modules="):
                selected = set(line.removeprefix("modules=").strip().split(",")) | {"frps"}
                lines[index] = "modules=" + ",".join(item for item in MODULES if item in selected) + "\n"
                break
        else:
            raise RuntimeError("installed-module record has no modules field")
        staged = state.with_suffix(".tmp")
        staged.write_text("".join(lines), encoding="utf-8")
        os.chmod(staged, state.stat().st_mode & 0o777)
        os.replace(staged, state)
        if "frps" not in installed_modules(prefix):
            raise RuntimeError("FRPS service was not recorded as installed")
    except BaseException:
        if state.read_bytes() != original_state:
            staged = state.with_suffix(".tmp")
            staged.write_bytes(original_state)
            os.chmod(staged, 0o600)
            os.replace(staged, state)
        subprocess.run(["systemctl", "disable", "--now", UNITS["frps"]], check=False, timeout=60)
        release_owned_port(prefix, *listener)
        raise


def _frpc_source(prefix):
    source = Path(prefix) / "vendor" / "frp" / "frpc"
    bundled = Path(prefix) / "installer-source" / "third_party" / "frp" / "frpc"
    if not source.is_file():
        source = bundled
    if not source.is_file():
        # The online package ships without the binary; fetch the pinned one.
        try:
            online_assets.ensure(Path(prefix) / "installer-source", ["frp"])
        except (OSError, RuntimeError, tarfile.TarError):
            pass
    return source


def refresh_frpc(prefix):
    """Replace an older pinned client this project installed with the current one.

    A client this project did not install, or one changed since, is left alone.
    Returns True when the binary was replaced.
    """
    owned = state_data_dir() / "frpc-binary-owned"
    if not owned.is_file() or FRPC_BINARY.is_symlink() or not FRPC_BINARY.is_file():
        return False
    marker = owned.read_text().strip()
    current = hashlib.sha256(FRPC_BINARY.read_bytes()).hexdigest()
    if marker not in PREVIOUS_FRPC_SHA256:
        return False
    if current == FRPC_SHA256:
        # An earlier run replaced the binary but stopped before the marker.
        owned.write_text(FRPC_SHA256 + "\n")
        return False
    if current != marker:
        return False
    source = _frpc_source(prefix)
    if not source.is_file() or hashlib.sha256(source.read_bytes()).hexdigest() != FRPC_SHA256:
        raise RuntimeError("FRPC binary checksum mismatch")
    staged = FRPC_BINARY.with_suffix(".tmp")
    try:
        shutil.copyfile(source, staged)
        os.chmod(staged, 0o755)
        os.replace(staged, FRPC_BINARY)
    finally:
        staged.unlink(missing_ok=True)
    owned.write_text(FRPC_SHA256 + "\n")
    os.chmod(owned, 0o600)
    subprocess.run(["systemctl", "try-restart", "frpc@*.service"], check=False, timeout=120)
    return True


def install_frpc(prefix):
    """Install the pinned client and service template without creating a connection."""
    if frpc_installed():
        raise RuntimeError("FRPC is already installed")
    template = Path(prefix) / "installer-source" / "deploy" / "systemd" / "frpc@.service"
    if not template.is_file():
        raise RuntimeError("FRPC service template is unavailable")
    source = _frpc_source(prefix)
    if not source.is_file():
        raise RuntimeError("bundled FRPC binary is unavailable")
    if hashlib.sha256(source.read_bytes()).hexdigest() != FRPC_SHA256:
        raise RuntimeError("FRPC binary checksum mismatch")
    if FRPC_BINARY.exists() and hashlib.sha256(FRPC_BINARY.read_bytes()).hexdigest() != FRPC_SHA256:
        raise RuntimeError("An existing FRPC binary differs from the bundled version")
    if FRPC_UNIT.exists() and FRPC_UNIT.read_bytes() != template.read_bytes():
        raise RuntimeError("An existing FRPC service template differs from the bundled version")
    created_binary = not FRPC_BINARY.exists()
    created_unit = not FRPC_UNIT.exists()
    owned = state_data_dir() / "frpc-binary-owned"
    try:
        if created_binary:
            staged = FRPC_BINARY.with_suffix(".tmp")
            shutil.copyfile(source, staged)
            os.chmod(staged, 0o755)
            os.replace(staged, FRPC_BINARY)
        if created_unit:
            staged = FRPC_UNIT.with_suffix(".tmp")
            shutil.copyfile(template, staged)
            os.chmod(staged, 0o644)
            os.replace(staged, FRPC_UNIT)
        FRPC_CONFIG_DIR.mkdir(mode=0o700, exist_ok=True)
        subprocess.run(["systemctl", "daemon-reload"], check=True, timeout=30)
        if created_binary:
            owned.write_text(FRPC_SHA256 + "\n")
            os.chmod(owned, 0o600)
    except BaseException:
        if created_binary:
            owned.unlink(missing_ok=True)
        FRPC_UNIT.with_suffix(".tmp").unlink(missing_ok=True)
        FRPC_BINARY.with_suffix(".tmp").unlink(missing_ok=True)
        if created_unit:
            FRPC_UNIT.unlink(missing_ok=True)
        if created_binary:
            FRPC_BINARY.unlink(missing_ok=True)
        raise
    remembered = state_data_dir() / "frpc-uninstall-enabled.json"
    if remembered.is_file():
        try:
            saved = json.loads(remembered.read_text())
        except ValueError:
            saved = []
        if frpc_group_enabled(prefix):
            for name in frpc_names(FRPC_CONFIG_DIR):
                if name in saved:
                    result = subprocess.run(["systemctl", "enable", "--now", frpc_unit(name)],
                                            check=False, timeout=60)
                    print(f"Instance {name}: {'restored' if result.returncode == 0 else 'could not be started'}.",
                          flush=True)
        remembered.unlink(missing_ok=True)
    print("FRPC installed.", flush=True)


def run_toggle(prefix, module, enabled):
    if module in PUBLIC_LISTENERS + (PUBLIC_PAGE,):
        if "web" not in installed_modules(prefix):
            raise RuntimeError("the console module is unavailable")
        listeners = PUBLIC_LISTENERS if module == PUBLIC_PAGE else (module,)
        if caddy_enabled():
            # Caddy holds 80/443 and answers the page itself: only its config changes.
            time.sleep(2)
            for listener in listeners:
                flag = state_data_dir() / f"{listener.replace('_', '-')}-enabled"
                flag.write_text("1\n" if enabled else "0\n")
                os.chmod(flag, 0o600)
            sites = _caddy_sites()
            sites.render()
            sites.reload_caddy()
            return
        # Let the console return its redirect before the Web unit restarts.
        time.sleep(2)
        switch_public_listener(prefix, listeners, enabled)
        return
    if module == "frpc":
        if not frpc_installed():
            raise RuntimeError("FRPC is not installed")
        names = frpc_names(FRPC_CONFIG_DIR)
        state = state_data_dir() / "frpc-group-active.json"
        flag = state_data_dir() / "frpc-group-enabled"
        if enabled:
            saved = json.loads(state.read_text()) if state.is_file() else []
            for name in names:
                if name in saved:
                    subprocess.run(["systemctl", "enable", "--now", frpc_unit(name)], check=True, timeout=60)
            state.unlink(missing_ok=True)
            flag.write_text("1\n")
            os.chmod(flag, 0o600)
        else:
            active = [name for name in names if subprocess.run(
                ["systemctl", "is-active", "--quiet", frpc_unit(name)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0]
            state.write_text(json.dumps(active) + "\n")
            os.chmod(state, 0o600)
            for name in names:
                subprocess.run(["systemctl", "disable", "--now", frpc_unit(name)], check=True, timeout=60)
            flag.write_text("0\n")
            os.chmod(flag, 0o600)
        return
    if module == "proxy_nodes":
        if "proxy" not in installed_modules(prefix):
            raise RuntimeError("proxy nodes are not installed")
        return run_toggle(prefix, "proxy", enabled)
    if module in FEATURES:
        set_feature(prefix, module, enabled)
        return
    if module == "ipcert":
        if "caddy" not in installed_modules(prefix):
            raise RuntimeError("caddy is not installed")
        return switch_ipcert(prefix, enabled)
    if module not in installed_modules(prefix):
        raise RuntimeError("module is not installed")
    if module == "iperf3":
        target = state_data_dir() / "iperf3-enabled"
        switch_web_setting(target, enabled)
        return
    if module == "caddy":
        return switch_caddy(prefix, enabled)
    unit = UNITS[module]
    nodes = []
    if module == "proxy":
        state = Path("/etc/vps-server-nodes/state.json")
        if state.is_file():
            nodes = [node for node in json.loads(state.read_text()).get("nodes", [])
                     if node.get("enabled", True)]
    registered = []
    optional_registered = []
    listener = managed_listener(module) if module in ("frps", "tailscale") else None
    listener_registered = False
    if enabled:
        if listener:
            from console_port import reserve_owned_port
            listener_registered = reserve_owned_port(prefix, *listener)
        if module == "tailscale":
            try:
                optional_registered = reserve_saved_tailscale_ports(prefix)
            except BaseException:
                if listener_registered:
                    from console_port import release_owned_port
                    release_owned_port(prefix, *listener)
                raise
        if nodes:
            from node_control import _node_port_row
            try:
                for node in nodes:
                    if _node_port_row(node["port"], node["id"], True):
                        registered.append(node)
            except BaseException:
                for node in reversed(registered):
                    _node_port_row(node["port"], node["id"], False)
                if optional_registered:
                    from console_port import release_owned_port
                    for port, owner in reversed(optional_registered):
                        release_owned_port(prefix, port, owner)
                if listener_registered:
                    from console_port import release_owned_port
                    release_owned_port(prefix, *listener)
                raise
        try:
            subprocess.run(["systemctl", "enable", unit], check=True, timeout=30)
            if module != "proxy" or nodes:
                subprocess.run(["systemctl", "start", unit], check=True, timeout=60)
            if module == "tailscale":
                sync_tailscale_ports(prefix)
            if nodes:
                from node_control import HostBackend
                backend = HostBackend()
                for node in nodes:
                    backend.firewall(node["port"], True, node["protocol"])
        except BaseException:
            subprocess.run(["systemctl", "disable", "--now", unit], check=False, timeout=60)
            if listener:
                from console_port import release_owned_port
                release_owned_port(prefix, *listener)
            if optional_registered:
                from console_port import release_owned_port
                for port, owner in reversed(optional_registered):
                    release_owned_port(prefix, port, owner)
            if registered:
                from node_control import _node_port_row
                for node in reversed(registered):
                    _node_port_row(node["port"], node["id"], False)
            raise
    else:
        if module == "tailscale":
            try:
                snapshot_tailscale_ports()
            except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
                pass  # The last saved listener snapshot remains available.
        subprocess.run(["systemctl", "disable", "--now", unit], check=True, timeout=60)
        if module == "tailscale":
            release_tailscale_ports(prefix)
        if listener:
            from console_port import release_owned_port
            release_owned_port(prefix, *listener)
        if nodes:
            from node_control import HostBackend
            backend = HostBackend()
            for node in nodes:
                backend.firewall(node["port"], False, node["protocol"])
            from node_control import _node_port_row
            for node in nodes:
                _node_port_row(node["port"], node["id"], False)


def claim_caddy_ports(prefix):
    """Move the 80/443 rows in PORTS.md from the public page to Caddy."""
    from console_port import reserve_owned_port, release_owned_port
    for port, owner, _listener, web_owner in CADDY_PORTS:
        try:
            release_owned_port(prefix, port, web_owner)
        except ValueError:
            pass  # Another owner; reserving below names the conflict.
        reserve_owned_port(prefix, port, owner, probe=False)


def release_caddy_ports(prefix):
    """Give 80/443 in PORTS.md back to the public page where it is switched on."""
    from console_port import reserve_owned_port, release_owned_port
    for port, owner, listener, web_owner in CADDY_PORTS:
        try:
            release_owned_port(prefix, port, owner)
        except ValueError:
            continue
        if "web" in installed_modules(prefix) and public_listener_enabled(prefix, listener, own_setting=True):
            try:
                reserve_owned_port(prefix, port, web_owner, probe=False)
            except ValueError:
                pass


def _caddy_sites():
    try:
        from . import caddy_sites
    except ImportError:
        import caddy_sites
    return caddy_sites


def switch_caddy(prefix, enabled):
    """Domain forwarding's switch. Caddy keeps running while the IP certificate is on."""
    time.sleep(2)  # Let the console return its redirect before Web restarts.
    sites = _caddy_sites()
    sites.set_domains_enabled(enabled)
    sync_caddy(prefix)


def switch_ipcert(prefix, enabled):
    """The certificate for this host's public IPv4, for the console's own port."""
    time.sleep(2)
    sites = _caddy_sites()
    # Fix domain forwarding's state before Caddy's own state changes under it.
    sites.set_domains_enabled(sites.domains_enabled())
    reply = sites.apply({"action": "ip", "enable": enabled})
    if not reply.get("ok"):
        raise RuntimeError("IP certificate change failed")
    sync_caddy(prefix)


def sync_caddy(prefix):
    """Run Caddy while domain forwarding or the IP certificate needs it."""
    sites = _caddy_sites()
    want = sites.domains_enabled() or sites.ip_enabled()
    running = caddy_enabled()
    sites.render()
    if want and not running:
        start_caddy(prefix, True)
    elif running and not want:
        start_caddy(prefix, False)
    elif running:
        sites.reload_caddy()


def start_caddy(prefix, enabled):
    """Caddy and the public page take turns on 80/443; Web restarts to follow."""
    unit = UNITS["caddy"]
    if enabled:
        subprocess.run(["systemctl", "enable", unit], check=True, timeout=30)
        try:
            subprocess.run(["systemctl", "restart", "vps-server-web.service"], check=True, timeout=60)
            subprocess.run(["systemctl", "start", unit], check=True, timeout=60)
            subprocess.run(["systemctl", "enable", "--now", CADDY_TIMER], check=True, timeout=30)
            claim_caddy_ports(prefix)
        except BaseException:
            subprocess.run(["systemctl", "disable", "--now", unit, CADDY_TIMER], check=False, timeout=60)
            subprocess.run(["systemctl", "restart", "vps-server-web.service"], check=False, timeout=60)
            raise
    else:
        subprocess.run(["systemctl", "disable", "--now", unit, CADDY_TIMER], check=True, timeout=60)
        release_caddy_ports(prefix)
        subprocess.run(["systemctl", "restart", "vps-server-web.service"], check=True, timeout=60)


LUCKY_DIR = Path("/etc/vps-server-lucky")
LUCKY_UNIT = Path("/etc/systemd/system/vps-server-lucky.service")


def remove_legacy_lucky(prefix):
    """Remove the Lucky module, which this project no longer ships.

    Its settings are archived to the state directory first. Returns True when
    anything was removed.
    """
    if not (LUCKY_UNIT.exists() or LUCKY_DIR.exists() or Path("/usr/local/bin/lucky-vps-server").exists()):
        return False
    subprocess.run(["systemctl", "disable", "--now", "vps-server-lucky.service"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=60)
    try:
        from nft_runtime import command
        binary, env = command()
        subprocess.run([binary, "delete", "table", "inet", "vps_server_lucky"],
                       capture_output=True, env=env, check=False, timeout=20)
    except (ImportError, OSError, subprocess.SubprocessError):
        pass
    if LUCKY_DIR.is_dir():
        archive = state_data_dir() / f"module-backup-lucky-{int(time.time())}.tar.gz"
        with tarfile.open(archive, "w:gz") as output:
            output.add(LUCKY_DIR, arcname=f"etc/{LUCKY_DIR.name}")
        os.chmod(archive, 0o600)
        print(f"Lucky settings archived: {archive}", flush=True)
        try:
            remove_owned_firewall_rule(LUCKY_DIR / "firewall-owned")
        except (OSError, subprocess.SubprocessError):
            pass
        shutil.rmtree(LUCKY_DIR, ignore_errors=True)
    from console_port import read_rows, write_rows
    registry = Path(prefix).parent / "PORTS.md"
    if registry.is_file():
        with (Path(prefix).parent / ".ports.lock").open("a+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            rows, _ = read_rows(registry)
            kept = [row for row in rows if row[1] != "vps-server Lucky"]
            if len(kept) != len(rows):
                write_rows(registry, kept)
    for path in (LUCKY_UNIT, Path("/usr/local/bin/lucky-vps-server")):
        path.unlink(missing_ok=True)
    for path in (Path(prefix) / "lucky", Path(prefix) / "vendor" / "lucky"):
        shutil.rmtree(path, ignore_errors=True)
    web = Path(prefix) / "src" / "web"
    for path in (web / "lucky_proxy.py", web / "lucky_guard.py", web / "features" / "lucky.py",
                 web / "static" / "lucky.js", web / "static" / "favicon-lucky.svg"):
        path.unlink(missing_ok=True)
    subprocess.run(["systemctl", "daemon-reload"], check=False, timeout=30)
    print("Lucky removed.", flush=True)
    return True


def remove_owned_firewall_rule(owner):
    if not owner.is_file():
        return
    parts = owner.read_text().split()
    if len(parts) != 2 or not parts[1].isascii() or not parts[1].isdigit() or not 1 <= int(parts[1]) <= 65535:
        return
    backend, port = parts
    if backend == "ufw":
        subprocess.run(["ufw", "--force", "delete", "allow", f"{port}/tcp"], check=True, timeout=30)
    elif backend == "firewalld":
        subprocess.run(["firewall-cmd", "--permanent", f"--remove-port={port}/tcp"], check=True, timeout=30)
        subprocess.run(["firewall-cmd", "--reload"], check=True, timeout=30)
    else:
        return
    owner.unlink()


def managed_listener(module):
    """Return the main host listener managed by an optional service."""
    if module == "tailscale":
        return 41641, "vps-server / Tailscale"
    if module == "frps":
        import re
        content = Path("/etc/vps-server-frps/frps.toml").read_text()
        match = re.search(r"^bindPort\s*=\s*(\d+)\s*$", content, re.M)
        if match is None:
            raise ValueError("invalid FRPS bind port")
        return int(match.group(1)), "vps-server frps"
    return None


def sync_tailscale_ports(prefix):
    """Reserve persisted optional Tailscale listeners after its daemon starts."""
    from console_port import reserve_owned_port, release_owned_port
    from tailscale_control import prefs
    last_error = None
    for _ in range(15):
        try:
            settings = prefs()
            break
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
            last_error = exc
            time.sleep(0.2)
    else:
        raise RuntimeError("Tailscale preferences unavailable") from last_error
    choices = []
    if settings.get("webclient") is True:
        choices.append((5252, "vps-server Tailscale Web"))
    relay = str(settings.get("relay-server-port") or "")
    if relay:
        if not relay.isascii() or not relay.isdecimal() or not 1 <= int(relay) <= 65535:
            raise ValueError("invalid persisted peer relay port")
        choices.append((int(relay), "vps-server Tailscale Relay"))
    added = []
    try:
        for port, owner in choices:
            if reserve_owned_port(prefix, port, owner, probe=False):
                added.append((port, owner))
    except BaseException:
        for port, owner in reversed(added):
            release_owned_port(prefix, port, owner)
        raise
    snapshot_tailscale_ports(settings)


def snapshot_tailscale_ports(settings=None):
    from tailscale_control import prefs
    settings = prefs() if settings is None else settings
    relay = str(settings.get("relay-server-port") or "")
    if relay and (not relay.isascii() or not relay.isdecimal() or not 1 <= int(relay) <= 65535):
        raise ValueError("invalid persisted peer relay port")
    path = state_data_dir() / "tailscale-listeners.json"
    data = {"webclient": settings.get("webclient") is True, "relay_port": int(relay) if relay else None}
    staged = path.with_suffix(".tmp")
    staged.write_text(json.dumps(data) + "\n")
    os.chmod(staged, 0o600)
    os.replace(staged, path)


def reserve_saved_tailscale_ports(prefix):
    from console_port import reserve_owned_port, release_owned_port
    path = state_data_dir() / "tailscale-listeners.json"
    if not path.is_file():
        return []
    data = json.loads(path.read_text())
    if type(data.get("webclient")) is not bool or (data.get("relay_port") is not None and
            (type(data["relay_port"]) is not int or not 1 <= data["relay_port"] <= 65535)):
        raise ValueError("invalid Tailscale listener snapshot")
    choices = []
    if data["webclient"]:
        choices.append((5252, "vps-server Tailscale Web"))
    if data["relay_port"] is not None:
        choices.append((data["relay_port"], "vps-server Tailscale Relay"))
    added = []
    try:
        for port, owner in choices:
            if reserve_owned_port(prefix, port, owner):
                added.append((port, owner))
    except BaseException:
        for port, owner in reversed(added):
            release_owned_port(prefix, port, owner)
        raise
    return added


def release_tailscale_ports(prefix):
    from console_port import read_rows, write_rows
    root = Path(prefix).parent
    registry = root / "PORTS.md"
    with (root / ".ports.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        rows, _ = read_rows(registry)
        kept = [row for row in rows if row[1] not in
                ("vps-server Tailscale Web", "vps-server Tailscale Relay")]
        if len(kept) != len(rows):
            write_rows(registry, kept)


def run_uninstall(prefix, module):
    """Remove an optional module after retaining its configuration locally."""
    if module == "frpc":
        return uninstall_frpc(prefix)
    if module not in ("iperf3", "proxy_nodes", "frps", "tailscale", "caddy"):
        raise ValueError("module cannot be uninstalled separately")
    present = installed_modules(prefix)
    targets = ({"proxy"} & present) if module == "proxy_nodes" else {module} & present
    if not targets:
        raise RuntimeError("module is not installed")
    archive = state_data_dir() / f"module-backup-{module}-{int(time.time())}.tar.gz"
    with tarfile.open(archive, "w:gz") as output:
        paths = {"proxy": "/etc/vps-server-proxy",
                 "frps": "/etc/vps-server-frps",
                 "caddy": "/etc/vps-server-caddy",
                 "tailscale": str(state_dir() / "tailscale")}
        for item in targets:
            path = Path(paths[item]) if item in paths else None
            if path and path.exists():
                output.add(path, arcname=f"etc/{path.name}")
        if module == "tailscale":
            memory = Path("/etc/systemd/system/vps-server-tailscale.service.d/30-memory.conf")
            if memory.is_file() and not memory.is_symlink():
                output.add(memory, arcname="etc/systemd/system/vps-server-tailscale.service.d/30-memory.conf")
        if module == "proxy_nodes":
            state_path = Path("/etc/vps-server-nodes/state.json")
            if state_path.is_file():
                output.add(state_path, arcname="etc/vps-server-nodes/state.json")
    os.chmod(archive, 0o600)
    print(f"Configuration backup: {archive}", flush=True)
    if module == "iperf3":
        switch_web_setting(state_data_dir() / "iperf3-enabled", False)
        bundled = Path(prefix) / "vendor" / "iperf3" / "iperf3"
        if bundled.is_file() and hashlib.sha256(bundled.read_bytes()).hexdigest() == IPERF_SHA256:
            bundled.unlink()
    elif module == "proxy_nodes":
        subprocess.run(["systemctl", "stop", "vps-server-node-meter.service"],
                       check=False, timeout=60)
        node_state = Path("/etc/vps-server-nodes/state.json")
        proxy_nodes = json.loads(node_state.read_text()).get("nodes", []) if node_state.is_file() else []
        script = Path(prefix) / "proxy" / "setup-proxy.sh"
        # Keep the sing-box configuration and the node inventory, like the other
        # modules keep theirs: a later reinstall restores the nodes. Only the
        # service, firewall rules and port registrations are removed.
        run_logged(["/usr/bin/bash", str(script), "uninstall"],
                   env=dict(os.environ, VPSSRV_KEEP_CONFIG="1"), timeout=180)
        from node_control import _node_port_row
        for node in proxy_nodes:
            _node_port_row(node["port"], node["id"], False)
        if "proxy" not in (present - targets):
            subprocess.run(["systemctl", "disable", "--now", "vps-server-node-meter.service"],
                           check=False, timeout=60)
            subprocess.run([sys.executable, str(Path(prefix) / "src" / "web" / "nft_runtime.py"),
                            "delete-table"], check=False, timeout=20)
    elif module == "frps":
        subprocess.run(["systemctl", "disable", "--now", UNITS["frps"]], check=True, timeout=60)
        # Like the node meter: stop metering and drop the table, keep the ledger
        # beside frps.toml so a reinstall continues the same counters.
        subprocess.run(["systemctl", "disable", "--now", "vps-server-frps-meter.service"],
                       check=False, timeout=60)
        subprocess.run([sys.executable, str(Path(prefix) / "src" / "web" / "frps_meter.py"),
                        "delete-table"], check=False, timeout=20)
        Path("/etc/systemd/system/vps-server-frps-meter.service").unlink(missing_ok=True)
        from console_port import release_owned_port
        release_owned_port(prefix, *managed_listener("frps"))
        remove_owned_firewall_rule(Path("/etc/vps-server-frps/firewall-owned"))
        Path(f"/etc/systemd/system/{UNITS['frps']}").unlink(missing_ok=True)
        subprocess.run(["systemctl", "daemon-reload"], check=True, timeout=30)
        # Keep bind port and token so a later reinstall can restore clients.
        Path("/usr/local/bin/frps-vps-server").unlink(missing_ok=True)
    elif module == "caddy":
        subprocess.run(["systemctl", "disable", "--now", UNITS["caddy"], CADDY_TIMER], check=True, timeout=60)
        release_caddy_ports(prefix)
        for port in (80, 443):
            remove_owned_firewall_rule(Path(f"/etc/vps-server-caddy/firewall-owned-{port}"))
        for name in (UNITS["caddy"], "vps-server-caddy-dns.service", CADDY_TIMER):
            Path(f"/etc/systemd/system/{name}").unlink(missing_ok=True)
        subprocess.run(["systemctl", "daemon-reload"], check=True, timeout=30)
        # Sites, the Cloudflare token and certificates stay for a reinstall.
        Path("/usr/local/bin/caddy-vps-server").unlink(missing_ok=True)
        subprocess.run(["systemctl", "restart", "vps-server-web.service"], check=True, timeout=60)
    elif module == "tailscale":
        try:
            snapshot_tailscale_ports()
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
            pass
        subprocess.run(["systemctl", "disable", "--now", UNITS["tailscale"]], check=True, timeout=60)
        release_tailscale_ports(prefix)
        from console_port import release_owned_port
        release_owned_port(prefix, *managed_listener("tailscale"))
        Path(f"/etc/systemd/system/{UNITS['tailscale']}").unlink(missing_ok=True)
        subprocess.run(["systemctl", "daemon-reload"], check=True, timeout=30)
        # Keep device identity and tailnet settings for a later reinstall.
        Path("/usr/local/bin/tailscale-vps-server").unlink(missing_ok=True)
        Path("/usr/local/bin/tailscaled-vps-server").unlink(missing_ok=True)
        # Forwarding stays on until the next boot; a reinstall's first start brings the file back.
        Path("/etc/sysctl.d/90-vps-server-tailscale.conf").unlink(missing_ok=True)
    state = install_state_file()
    lines = state.read_text().splitlines()
    kept = present - targets
    next_state = "\n".join("modules=" + ",".join(item for item in MODULES if item in kept)
                           if line.startswith("modules=") else line for line in lines) + "\n"
    staged = state.with_suffix(".tmp")
    staged.write_text(next_state)
    os.chmod(staged, 0o600)
    os.replace(staged, state)


def uninstall_frpc(prefix):
    """Remove the local client service; preserve every server configuration."""
    if not frpc_installed():
        raise RuntimeError("FRPC is not installed")
    template = Path(prefix) / "installer-source" / "deploy" / "systemd" / "frpc@.service"
    if not template.is_file() or FRPC_UNIT.read_bytes() != template.read_bytes():
        raise RuntimeError("FRPC service template changed; refusing to remove it")
    configs = sorted(FRPC_CONFIG_DIR.glob("frpc-*.toml"))
    names = frpc_names(FRPC_CONFIG_DIR)
    archive = state_data_dir() / f"module-backup-frpc-{int(time.time())}.tar.gz"
    with tarfile.open(archive, "w:gz") as output:
        for config in configs:
            if config.is_file() and not config.is_symlink():
                output.add(config, arcname=f"etc/frp/{config.name}")
    os.chmod(archive, 0o600)
    print(f"Configuration backup: {archive}", flush=True)
    remembered = state_data_dir() / "frpc-uninstall-enabled.json"
    if frpc_group_enabled(prefix):
        # Remember the enabled instances, so a reinstall brings their tunnels back.
        enabled = [name for name in names if subprocess.run(
            ["systemctl", "is-enabled", "--quiet", frpc_unit(name)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0]
        remembered.write_text(json.dumps(enabled) + "\n")
        os.chmod(remembered, 0o600)
    for name in names:
        subprocess.run(["systemctl", "disable", "--now", frpc_unit(name)], check=True, timeout=60)
    FRPC_UNIT.unlink()
    try:
        subprocess.run(["systemctl", "daemon-reload"], check=True, timeout=30)
    except BaseException:
        shutil.copyfile(template, FRPC_UNIT)
        os.chmod(FRPC_UNIT, 0o644)
        subprocess.run(["systemctl", "daemon-reload"], check=False, timeout=30)
        raise
    owned = state_data_dir() / "frpc-binary-owned"
    marker = owned.read_text().strip() if owned.is_file() else ""
    if marker in (FRPC_SHA256, *PREVIOUS_FRPC_SHA256) and FRPC_BINARY.is_file():
        if hashlib.sha256(FRPC_BINARY.read_bytes()).hexdigest() == marker:
            FRPC_BINARY.unlink()
            owned.unlink()
    print("FRPC service removed; server configurations retained.", flush=True)


def main(argv=None):
    argv = argv or sys.argv[1:]
    if len(argv) != 3 or argv[0] not in ("install", "enable", "disable", "uninstall") or argv[1] not in MODULES + STANDALONE_MODULES + FEATURES + GROUPS + PUBLIC_LISTENERS + (PUBLIC_PAGE,) + CADDY_FEATURES:
        raise SystemExit("invalid module action")
    action, module, prefix = argv
    if module in PUBLIC_LISTENERS + (PUBLIC_PAGE,) + CADDY_FEATURES and action not in ("enable", "disable") and \
            (module, action) != ("ipcert", "install"):
        raise SystemExit("invalid public listener action")
    prefix = str(Path(prefix).resolve(strict=True))
    if os.geteuid() != 0 or not (install_state_file()).is_file():
        raise SystemExit("root and an installed console are required")
    lock_path = state_data_dir() / "module-job.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        log = log_path(prefix)
        history = history_path(prefix)
        with log.open("w", encoding="utf-8", buffering=1) as current, \
                history.open("a", encoding="utf-8", buffering=1) as archive:
            os.chmod(log, 0o600)
            os.chmod(history, 0o600)
            output = JobOutput(current, archive)
            with redirect_stdout(output), redirect_stderr(output):
                print(f"=== {datetime.now(timezone.utc).isoformat(timespec='seconds')} {action} {module} ===", flush=True)
                save_status(prefix, module, "running", action=action)
                try:
                    if action == "install":
                        run_install(prefix, module)
                    elif action == "uninstall":
                        run_uninstall(prefix, module)
                    else:
                        run_toggle(prefix, module, action == "enable")
                except PublicPortOccupied as exc:
                    print(f"Error: {exc}", flush=True)
                    save_status(prefix, module, "failed", action=action,
                                reason="port_occupied", port=exc.port)
                    raise SystemExit(1)
                except HostCheckFailed as exc:
                    print(f"Error: {exc}", flush=True)
                    save_status(prefix, module, "failed", action=action,
                                reason="host_check", codes=exc.codes)
                    raise SystemExit(1)
                except Exception as exc:
                    print(f"Error: {type(exc).__name__}", flush=True)
                    save_status(prefix, module, "failed", action=action)
                    raise SystemExit(1)
                save_status(prefix, module, "done", action=action)
                print(f"Completed: {action} {module}", flush=True)


if __name__ == "__main__":
    main()
