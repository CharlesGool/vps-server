"""Tailscale exit node / subnet routes: the console turns IP forwarding on (and keeps it at boot)."""
import os
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "web"))
import tailscale_control as control  # noqa: E402
from features import tailscale as feature  # noqa: E402


def fake_proc(root, ipv4="0", interfaces=None, ipv6=True):
    """A /proc/sys with the forwarding and accept_ra files."""
    (root / "net/ipv4").mkdir(parents=True)
    (root / "net/ipv4/ip_forward").write_text(ipv4 + "\n")
    if ipv6:
        for name, accept_ra in {"all": "1", "default": "1", "lo": "1", **(interfaces or {})}.items():
            folder = root / "net/ipv6/conf" / name
            folder.mkdir(parents=True)
            (folder / "accept_ra").write_text(accept_ra + "\n")
            (folder / "forwarding").write_text("0\n")
    return root


class ForwardingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.conf = self.tmp / "sysctl.d" / "90-vps-server-tailscale.conf"
        patcher = mock.patch.object(os, "geteuid", return_value=0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_wanted(self):
        self.assertTrue(control.forwarding_wanted({"advertise-exit-node": True, "advertise-routes": ""}))
        self.assertTrue(control.forwarding_wanted({"advertise-exit-node": False, "advertise-routes": "10.0.0.0/24"}))
        self.assertFalse(control.forwarding_wanted({"advertise-exit-node": False, "advertise-routes": ""}))
        self.assertFalse(control.forwarding_wanted({}))

    def test_on_keeps_router_advertisements_and_writes_the_boot_file(self):
        proc = fake_proc(self.tmp / "proc", interfaces={"eth0": "1", "eth0.100": "1", "ens3": "0", "ens4": "2"})
        self.assertFalse(control.forwarding_active(proc))
        control.set_forwarding(True, proc, self.conf)
        self.assertTrue(control.forwarding_active(proc))
        self.assertEqual((proc / "net/ipv6/conf/eth0/accept_ra").read_text().strip(), "2")
        self.assertEqual((proc / "net/ipv6/conf/eth0.100/accept_ra").read_text().strip(), "2")
        self.assertEqual((proc / "net/ipv6/conf/ens3/accept_ra").read_text().strip(), "0")  # static: left alone
        self.assertEqual((proc / "net/ipv6/conf/lo/accept_ra").read_text().strip(), "1")
        lines = [line for line in self.conf.read_text().splitlines() if not line.startswith("#")]
        self.assertEqual(lines, ["net.ipv4.ip_forward = 1", "net.ipv6.conf.default.accept_ra = 2",
                                 "net.ipv6.conf.ens4.accept_ra = 2", "net.ipv6.conf.eth0.accept_ra = 2",
                                 "net.ipv6.conf.eth0/100.accept_ra = 2", "net.ipv6.conf.all.forwarding = 1"])
        self.assertEqual(self.conf.stat().st_mode & 0o777, 0o644)
        # Off: no longer kept at boot, but forwarding itself stays on (other software may use it).
        control.set_forwarding(False, proc, self.conf)
        self.assertFalse(self.conf.exists())
        self.assertTrue(control.forwarding_active(proc))

    def test_a_second_run_keeps_accept_ra_in_the_boot_file(self):
        # Off keeps accept_ra at 2, so turning the switch on again writes the file with it already 2.
        proc = fake_proc(self.tmp / "proc", interfaces={"eth0": "1", "eth1": "0"})
        control.set_forwarding(True, proc, self.conf)
        first = self.conf.read_text()
        control.set_forwarding(True, proc, self.conf)
        self.assertEqual(self.conf.read_text(), first)
        self.assertIn("net.ipv6.conf.eth0.accept_ra = 2", first)
        self.assertIn("net.ipv6.conf.default.accept_ra = 2", first)
        self.assertNotIn("eth1", first)

    def test_virtual_links_are_skipped_and_vanished_ones_tolerated(self):
        proc = fake_proc(self.tmp / "proc", interfaces={"eth0": "1", "veth12ab": "1", "docker0": "1", "gone0": "1"})
        real_write = Path.write_text

        def write(path, text, *args, **kwargs):
            if "gone0" in str(path):
                raise FileNotFoundError(path)
            return real_write(path, text, *args, **kwargs)
        with mock.patch.object(Path, "write_text", write):
            control.set_forwarding(True, proc, self.conf)
        text = self.conf.read_text()
        self.assertIn("net.ipv6.conf.eth0.accept_ra = 2", text)
        self.assertNotIn("veth", text)
        self.assertNotIn("docker0", text)
        self.assertTrue(control.forwarding_active(proc))

    def test_kernel_without_ipv6(self):
        proc = fake_proc(self.tmp / "proc", ipv6=False)
        control.set_forwarding(True, proc, self.conf)
        self.assertTrue(control.forwarding_active(proc))
        self.assertEqual([line for line in self.conf.read_text().splitlines() if not line.startswith("#")],
                         ["net.ipv4.ip_forward = 1"])

    def test_refuses_without_root_or_a_symlink(self):
        proc = fake_proc(self.tmp / "proc")
        with mock.patch.object(os, "geteuid", return_value=1000), self.assertRaises(PermissionError):
            control.set_forwarding(True, proc, self.conf)
        self.conf.parent.mkdir()
        self.conf.symlink_to(self.tmp / "elsewhere")
        with self.assertRaises(ValueError):
            control.set_forwarding(True, proc, self.conf)


class BatchTest(unittest.TestCase):
    """apply_tailscale_batch turns forwarding on before Tailscale advertises, and stops keeping it after."""

    def setUp(self):
        self.calls = []
        self.prefs = {"advertise-exit-node": False, "advertise-routes": "", "accept-dns": True}
        self.conf = mock.Mock()
        self.conf.is_file.return_value = False
        self.conf.exists.return_value = False
        for name, value in (("prefs", lambda: dict(self.prefs)),
                            ("status", lambda: {"BackendState": "Running"}),
                            ("memory_mode", lambda: False),
                            ("set_many", lambda changes: self.calls.append(("set", changes))),
                            ("forwarding_active", lambda: False),
                            ("FORWARD_CONF", self.conf)):
            patcher = mock.patch.object(control, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(feature, "root_helper",
                                    lambda context, action, enabled: self.calls.append((action, enabled)))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.handler = feature.TailscaleMixin()
        self.handler.context = types.SimpleNamespace(snapshot_tailscale_ports=lambda: None)

    def form(self, **bools):
        form = {"routes_value": [""], "exit_value": [""], "relay_value": [""]}
        for name, value in bools.items():
            name = name.replace("_", "-")
            form["available_" + name] = ["1"]
            if value:
                form["enabled_" + name] = ["1"]
        return form

    def test_exit_node_on_turns_forwarding_on_first(self):
        self.handler.apply_tailscale_batch(self.form(advertise_exit_node=True))
        self.assertEqual(self.calls, [("forwarding", True), ("set", {"advertise-exit-node": True})])

    def test_already_advertising_without_forwarding_is_repaired_on_save(self):
        self.prefs["advertise-exit-node"] = True
        self.handler.apply_tailscale_batch(self.form(advertise_exit_node=True, accept_dns=False))
        self.assertEqual(self.calls, [("forwarding", True), ("set", {"accept-dns": False})])

    def test_forwarding_already_on_is_left_alone(self):
        self.conf.is_file.return_value = True
        with mock.patch.object(control, "forwarding_active", lambda: True):
            self.handler.apply_tailscale_batch(self.form(advertise_exit_node=True))
        self.assertEqual(self.calls, [("set", {"advertise-exit-node": True})])

    def test_exit_node_off_stops_keeping_it_at_boot(self):
        self.prefs["advertise-exit-node"] = True
        self.conf.exists.return_value = True
        self.handler.apply_tailscale_batch(self.form(advertise_exit_node=False))
        self.assertEqual(self.calls, [("set", {"advertise-exit-node": False}), ("forwarding", False)])

    def test_failure_when_already_advertising_does_not_block_other_settings(self):
        self.prefs["advertise-exit-node"] = True

        def fail(context, action, enabled):
            raise RuntimeError("Tailscale forwarding setting failed")
        with mock.patch.object(feature, "root_helper", fail):
            self.handler.apply_tailscale_batch(self.form(advertise_exit_node=True, accept_dns=False))
        self.assertEqual(self.calls, [("set", {"accept-dns": False})])

    def test_failed_forwarding_stops_the_save(self):
        def fail(context, action, enabled):
            raise RuntimeError("Tailscale forwarding setting failed")
        with mock.patch.object(feature, "root_helper", fail), self.assertRaises(RuntimeError):
            self.handler.apply_tailscale_batch(self.form(advertise_exit_node=True))
        self.assertEqual(self.calls, [])

    def test_startup_reconcile(self):
        self.prefs["advertise-exit-node"] = True
        context = types.SimpleNamespace(BASE_DIR="/x", installed_modules=lambda base: {"web", "tailscale"})
        feature.reconcile_forwarding(context, attempts=1, delay=0)
        self.assertEqual(self.calls, [("forwarding", True)])
        self.calls.clear()
        feature.reconcile_forwarding(types.SimpleNamespace(BASE_DIR="/x", installed_modules=lambda base: {"web"}),
                                     attempts=1, delay=0)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
