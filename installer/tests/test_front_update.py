"""Exercise Setup, confirmation and program swaps on a disposable Linux install."""
import contextlib
import json
import mmap
from pathlib import Path
import socket
import sys
from types import SimpleNamespace
from unittest.mock import patch

import test_upgrade

ROOT = test_upgrade.HERE.parent
sys.path[:0] = [str(ROOT), str(ROOT / "receiver")]
import admin
import layout
import updates


class FrontUpdate(test_upgrade.Installation):
    def setUp(self):
        super().setUp()
        self.assertIs(admin.m, layout)
        layout.PENDING.parent.mkdir(exist_ok=True)
        self.enterContext(patch.object(layout, "RUN", layout.PENDING.parent))
        self.enterContext(patch.object(admin.pwd, "getpwnam", return_value=SimpleNamespace(pw_uid=0)))
        self.enterContext(patch.object(admin, "isolate_mounts"))
        self.enterContext(patch.object(admin.uninstall, "lease", side_effect=lambda *a, **k: contextlib.nullcontext()))
        self.enterContext(patch.object(admin.time, "sleep"))
        self.enterContext(patch.object(admin.trial, "ensure_receive"))
        self.enterContext(patch.object(admin.secrets, "token_hex", return_value="a" * 48))
        self.restart = self.enterContext(patch.object(admin.trial, "restart_ui"))
        self.launch = self.enterContext(patch.object(admin.subprocess, "run"))
        self.usb = self.enterContext(patch.object(admin.usb_export, "read_update", return_value=("front", b"zip")))
        self.real_verify = updates.verify
        self.verify = self.enterContext(patch.object(updates, "verify", return_value=("v1.0.0", self.new)))
        for name in ("idle", "check_panels", "start_app", "stop_app", "check_services", "verify_displays"):
            setattr(self, name, self.enterContext(patch.object(admin, name)))

    def request(self, token="a" * 48):
        client, server = socket.socketpair()
        with client, server:
            client.settimeout(2)
            client.sendall(b'{"op":"prepare_update"}\n')
            if token:
                client.sendall(json.dumps(dict(op="apply_update", token=token)).encode() + b"\n")
            client.shutdown(socket.SHUT_WR)
            admin.serve(server)
            server.shutdown(socket.SHUT_WR)
            with client.makefile("rb") as f:
                return [json.loads(line) for line in f]

    def unchanged(self):
        self.stop_app.assert_not_called()
        self.assertFalse(layout.PENDING.exists())
        self.assert_intact()

    def test_cancel_or_stale_confirmation(self):
        ready, = self.request(None)
        self.assertEqual(ready["token"], "a" * 48)
        self.assertEqual(ready["version"], "v1.0.0")
        self.assertFalse(self.request("b" * 48)[-1]["ok"])
        self.launch.assert_not_called()
        self.unchanged()

    def test_unprivileged_peer_cannot_start_check(self):
        with patch.object(admin, "peer_uid", return_value=1000):
            self.assertEqual(self.request(None), [])
        self.usb.assert_not_called()
        self.unchanged()

    def test_drive_or_bytes_changed(self):
        for second in (("other", b"zip"), ("front", b"changed")):
            self.usb.side_effect = [("front", b"zip"), second]
            self.assertIn("changed", self.request()[-1]["text"])
            self.unchanged()

    def test_busy_at_each_check(self):
        for calls in range(3):
            self.idle.side_effect = [None] * calls + [RuntimeError("busy")]
            self.assertEqual(self.request()[-1]["text"], "busy")
            self.unchanged()

    def test_missing_maintenance_link(self):
        (layout.PANEL / "uninstall.pending").unlink()
        self.assertFalse(self.request()[-1]["ok"])
        self.usb.assert_not_called()
        self.unchanged()

    def test_incompatible_host_or_layout(self):
        for name in ("layout.py", "libk4fnrow.so"):
            self.verify.return_value = ("v1.0.0", dict(self.new, **{name: b"changed"}))
            self.assertIn("boot USB", self.request()[-1]["text"])
            self.unchanged()

    def test_start_failure_clears_marker(self):
        self.launch.side_effect = OSError()
        self.assertFalse(self.request()[-1]["ok"])
        self.unchanged()

    def test_changed_signature_before_apply(self):
        self.assertTrue(self.request()[-1]["ok"])
        self.verify.side_effect = RuntimeError("invalid")
        with self.assertRaisesRegex(RuntimeError, "invalid"):
            admin.apply_update()
        self.unchanged()

    def test_display_failure_restores_previous(self):
        self.assertTrue(self.request()[-1]["ok"])
        self.verify_displays.side_effect = [RuntimeError("stale display"), None]
        with self.assertRaisesRegex(RuntimeError, "stale display"):
            admin.apply_update()
        self.assertEqual(self.restart.call_count, 2)
        self.assertFalse(layout.PENDING.exists())
        self.assert_intact()

    def test_service_failure_restores_previous(self):
        self.new["stream.py"] = b"changed controller and receiver"
        self.assertTrue(self.request()[-1]["ok"])
        self.start_app.side_effect = [RuntimeError("receiver failed"), None]
        with self.assertRaisesRegex(RuntimeError, "receiver failed"):
            admin.apply_update()
        self.restart.assert_not_called()
        self.assertEqual(self.start_app.call_count, 2)
        self.assertFalse(layout.PENDING.exists())
        self.assert_intact()

    def test_apply(self):
        ready, result = self.request()
        self.assertEqual(ready["restart"], "displays")
        self.assertTrue(result["ok"])
        self.launch.assert_called_once()
        self.assertEqual(layout.PENDING.stat().st_mode & 0o777, 0o600)
        admin.apply_update()
        self.assertEqual(self.verify.call_count, 2)
        self.restart.assert_called_once_with(True)
        self.stop_app.assert_not_called()
        self.start_app.assert_not_called()
        self.assertEqual((layout.APP / layout.PLUG).read_bytes(), b"updated program")
        self.assertEqual(layout.state(0), self.before)
        self.assertFalse(layout.PENDING.exists())
        layout.check_install()

    def test_individual_changes_and_combinations(self):
        # Expected groups are independent of the runtime classification.
        groups = {
            "none": ("k4-ft8-encode", "k4-ft8-decode", "admin.py", "trial.py", "updates.py", "usb_export.py"),
            "rx": ("stationdata.py", "stationupdates.py", "locations.py", "usb_bridge.py",
                   "ALLCALL7.TXT", "grid.dat", "cty.dat"),
            "audio": ("live_tx.py", "stream.py", "shared_audio.py", "credentials.py", "logbook.py", "uninstall.py"),
        }
        self.assertEqual({n for group in groups.values() for n in group} | {layout.PLUG, "layout.py"}, layout.FILES)
        for expected, files in groups.items():
            for name in files:
                with self.subTest(file=name):
                    payload = dict(self.old, **{name: b"changed"})
                    self.assertEqual(admin.restart_label(*admin.restart_plan(payload)), expected)
                    payload[layout.PLUG] = b"new display"
                    combined = "displays" if expected == "none" else expected + "_displays"
                    self.assertEqual(admin.restart_label(*admin.restart_plan(payload)), combined)
        with self.assertRaisesRegex(RuntimeError, "boot USB"):
            admin.restart_plan(dict(self.old, **{"layout.py": b"changed"}))

    def run_without_displays(self, changed, expected):
        self.new.clear()
        self.new.update(self.old)
        self.new["updates.py"] = b"version bump"
        self.new[changed] = b"new code"
        plugin = layout.APP / layout.PLUG
        inode = plugin.stat().st_ino
        # Run the worker on the first poll. The launcher alone must never
        # trigger a success message or a display restart.
        def run_worker(delay):
            if delay == .15:
                admin.time.sleep.side_effect = None
                with contextlib.suppress(RuntimeError):
                    admin.apply_update()
        admin.time.sleep.side_effect = run_worker
        with plugin.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mapped:
            ready, result = self.request()
            self.assertEqual(ready["restart"], expected)
            self.assertEqual(mapped[:], self.old[layout.PLUG])
            self.assertEqual(inode, plugin.stat().st_ino)
            maps = Path("/proc/self/maps").read_text().splitlines()
            self.assertTrue(any(line.endswith(str(plugin)) and int(line.split()[4]) == inode for line in maps))
        self.restart.assert_not_called()
        self.assertFalse(layout.PENDING.exists())
        self.assertEqual(layout.state(0), self.before)
        layout.check_install()
        return result

    def test_decoder_is_loaded_per_pass(self):
        result = self.run_without_displays("k4-ft8-decode", "none")
        self.assertEqual(result, dict(ok=True, installed="v1.0.0"))
        self.stop_app.assert_not_called()
        self.start_app.assert_not_called()
        self.check_services.assert_called_once_with(0)
        self.assertEqual((layout.APP / "k4-ft8-decode").read_bytes(), b"new code")

    def test_receiver_only(self):
        result = self.run_without_displays("stationdata.py", "rx")
        self.assertEqual(result, dict(ok=True, installed="v1.0.0"))
        self.stop_app.assert_called_once_with(admin.APPS[:1])
        self.start_app.assert_called_once_with(0, admin.APPS[:1])

    def test_controller_restarts_dependent_receiver(self):
        result = self.run_without_displays("live_tx.py", "audio")
        self.assertEqual(result, dict(ok=True, installed="v1.0.0"))
        self.stop_app.assert_called_once_with(admin.APPS)
        self.start_app.assert_called_once_with(0, admin.APPS)

    def test_no_display_rollback_reports_failure(self):
        self.start_app.side_effect = [RuntimeError("missing RX service"), None]
        result = self.run_without_displays("cty.dat", "rx")
        self.assertFalse(result["ok"])
        self.assertIn("previous version", result["text"])
        self.assertEqual(self.start_app.call_count, 2)
        self.assert_intact()

    def test_failed_plugin_directory_swap(self):
        exchange = layout.exchange
        def fail_plugin(a, b):
            if a.name == "plugins":
                raise RuntimeError("exchange failed")
            exchange(a, b)
        with patch.object(layout, "exchange", side_effect=fail_plugin):
            result = self.run_without_displays("k4-ft8-encode", "none")
        self.assertFalse(result["ok"])
        self.assert_intact()

    def test_unfinished_worker_never_reports_success(self):
        layout.PENDING.write_bytes(b"pending")
        expected = (layout.APP / layout.MARK).read_bytes()
        with layout.PENDING.open("rb") as receipt:
            with self.assertRaisesRegex(RuntimeError, "pending"):
                admin.wait_for_update(receipt, expected, "other-build", 0)
            layout.PENDING.unlink()
            with self.assertRaisesRegex(RuntimeError, "running app"):
                admin.wait_for_update(receipt, expected, "other-build", 0)

    def test_signed_distribution_in_temporary_radio(self):
        # A simulated earlier install with the same updater API, host and layout.
        data = (ROOT / "dist/K4-FT8-Install.zip").read_bytes()
        if not data[-updates.COMMENT:].startswith(updates.PREFIX):
            self.skipTest("developer build without a release signature")
        version, files = self.real_verify(data, current="v0.0.0-beta")
        for target, name in ((layout.ROW / layout.HOST, "libk4fnrow.so"),
                             (layout.APP / "layout.py", "layout.py")):
            target.write_bytes(files[name])
        (layout.ROW / layout.ROW_MARKER).write_text("api=1\nsha256=" + layout.sha(files["libk4fnrow.so"]) + "\n")
        self.old["layout.py"] = files["layout.py"]
        (layout.APP / layout.MARK).write_text(layout.manifest(self.old))
        self.usb.return_value = ("front", data)
        self.verify.side_effect = lambda raw: self.real_verify(raw, current="v0.0.0-beta")
        ready, result = self.request()
        self.assertEqual(ready["version"], version)
        self.assertTrue(result["ok"])
        admin.apply_update()
        self.assertEqual(layout.state(0), self.before)
        for name in layout.FILES:
            self.assertEqual((layout.APP / name).read_bytes(), files[name])
        layout.check_install()
        self.verify.side_effect = self.real_verify
        self.assertIn("already installed", self.request(None)[0]["text"])
