"""Exercise front-panel removal against a disposable installation and a real local socket."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import json
import socket
import sys
from types import SimpleNamespace
from unittest.mock import patch

import test_upgrade

ROOT = test_upgrade.HERE.parent
sys.path[:0] = [str(ROOT), str(ROOT / "receiver")]
import admin
import layout


class Uninstall(test_upgrade.Installation):
    def setUp(self):
        super().setUp()
        layout.PENDING.parent.mkdir()
        self.other = layout.ROW / "apps.d/20-other.app"
        self.winlink = layout.ROW / "apps.d/20-pat.app"
        self.winlink.write_bytes(b"/opt/k4-pat/plugins/generic/libk4pat.so k4pat\n")
        self.account = self.enterContext(patch.object(admin.pwd, "getpwnam",
                                            return_value=SimpleNamespace(pw_uid=0, pw_gid=0)))
        self.delete_account = self.enterContext(patch.object(admin.uninstall, "remove_account", return_value=""))
        self.enterContext(patch.object(admin.uninstall, "lease", side_effect=lambda *a, **k: nullcontext()))
        self.enterContext(patch.object(admin.time, "sleep"))
        self.enterContext(patch.object(admin.trial, "ensure_receive"))
        self.enterContext(patch.object(admin.trial, "restart_ui"))
        self.enterContext(patch.object(admin, "idle"))
        self.enterContext(patch.object(admin, "check_panels"))
        self.stop = self.enterContext(patch.object(admin, "stop_app"))
        self.control = self.enterContext(patch.object(admin, "control"))
        self.launch = self.enterContext(patch.object(admin.subprocess, "run"))

    def request(self, remove=None, after_prepare=None, remove_user=None):
        client, server = socket.socketpair()
        with client, server, ThreadPoolExecutor(max_workers=1) as pool:
            client.settimeout(3)
            pending = pool.submit(admin.serve, server)
            try:
                with client.makefile("rb") as replies:
                    client.sendall(b'{"op":"prepare"}\n')
                    ready = json.loads(replies.readline())
                    self.assertTrue(ready["ok"], ready)
                    if after_prepare:
                        after_prepare()
                    if remove is None:
                        return ready, None
                    command = {"op": "restore", "token": ready["token"], "remove_row": remove}
                    if remove_user is not None:
                        command["remove_user"] = remove_user
                    client.sendall(json.dumps(command).encode() + b"\n")
                    return ready, json.loads(replies.readline())
            finally:
                client.shutdown(socket.SHUT_WR)
                pending.result(timeout=3)

    def assert_cancelled(self):
        self.launch.assert_not_called()
        self.delete_account.assert_not_called()
        self.stop.assert_not_called()
        self.assertFalse(layout.PENDING.exists())
        self.assert_intact()

    def test_uninstall_preserves_winlink_unknown_registration_and_account(self):
        paths = [self.winlink, self.other, layout.ROW_DROP, layout.ROW / layout.HOST]
        # Winlink owns the contents of these directories even when no session is active.
        for path in (layout.APP.parent / "k4-pat/plugins/generic/libk4pat.so",
                     layout.DATA.parent / "k4-pat/engine/winlink.key",
                     layout.APP.parent / "k4-user-mapper/home/settings"):
            path.parent.mkdir(parents=True)
            path.write_bytes(b"foreign fixture")
            paths.append(path)
        previous = {p: (p.stat().st_ino, p.read_bytes()) for p in paths}
        ready, reply = self.request(False)
        self.assertTrue(ready["shared"])
        self.assertIn("Winlink", ready["apps"])
        self.assertTrue(reply["ok"], reply)
        admin.restore()
        self.delete_account.assert_not_called()
        self.assertTrue(layout.host())
        self.assertEqual(previous, {p: (p.stat().st_ino, p.read_bytes()) for p in paths})
        for path in (layout.APP, layout.REG, layout.DROP, layout.DATA, layout.PANEL, layout.PENDING):
            self.assertFalse(layout.exists(path), path)
        # The only external command is the confirmed removal worker. Neither
        # the account nor its group may be removed on the radio.
        self.launch.assert_called_once()
        self.assertEqual(self.launch.call_args.args[0][0], "/usr/bin/systemd-run")
        self.assertEqual(self.launch.call_args.args[0][-2:], ["/opt/k4-ft8/admin.py", "--confirmed"])
        self.assertTrue(all(call.args == ("daemon-reload",) for call in self.control.call_args_list))

    def test_cancel_and_forged_whole_row_removal(self):
        ready, _ = self.request()
        self.assertTrue(ready["shared"])
        self.assert_cancelled()
        _, reply = self.request(True)
        self.assertFalse(reply["ok"])
        self.assert_cancelled()

    def test_installed_winlink_with_missing_button_still_needs_shared_host(self):
        self.other.unlink()
        self.winlink.unlink()
        plugin = layout.APP.parent / "k4-pat/plugins/generic/libk4pat.so"
        plugin.parent.mkdir(parents=True)
        plugin.write_bytes(b"installed Winlink")
        ready, reply = self.request(True)
        self.assertTrue(ready["shared"])
        self.assertIn("Winlink", ready["apps"])
        self.assertFalse(reply["ok"])
        self.assert_cancelled()
        self.assertEqual(plugin.read_bytes(), b"installed Winlink")

    def test_unknown_registration_alone_still_protects_row(self):
        self.winlink.unlink()
        ready, reply = self.request(True)
        self.assertTrue(ready["shared"])
        self.assertFalse(reply["ok"])
        self.assert_cancelled()

    def test_changed_registrations_require_fresh_confirmation_even_when_still_shared(self):
        _, reply = self.request(False, after_prepare=lambda: self.other.rename(self.other.with_name("30-new.app")))
        self.assertFalse(reply["ok"])
        self.assert_cancelled()
        self.assertTrue(self.winlink.is_file())

    def test_worker_rechecks_solo_removal_after_winlink_appears(self):
        self.other.unlink()
        self.winlink.unlink()
        ready, reply = self.request(True)
        self.assertFalse(ready["shared"])
        self.assertTrue(reply["ok"], reply)
        self.winlink.write_bytes(b"/opt/k4-pat/plugins/generic/libk4pat.so k4pat\n")
        with self.assertRaises(RuntimeError):
            admin.restore()
        self.stop.assert_not_called()
        self.assertFalse(layout.PENDING.exists())
        self.assert_intact()

    def test_sole_fn_app_can_remove_row_when_mapper_uses_account(self):
        self.other.unlink()
        self.winlink.unlink()
        settings = layout.APP.parent / "k4-user-mapper/home/settings"
        settings.parent.mkdir(parents=True)
        settings.write_bytes(b"active mapper")
        ready, reply = self.request(True)
        self.assertFalse(ready["shared"])
        self.assertTrue(reply["ok"], reply)
        admin.restore()
        self.assertFalse(layout.exists(layout.ROW))
        self.assertFalse(layout.exists(layout.ROW_DROP))
        self.assertEqual(settings.read_bytes(), b"active mapper")
        self.launch.assert_called_once()
        self.assertEqual(self.launch.call_args.args[0][0], "/usr/bin/systemd-run")

    def test_eligible_account_kept_by_default(self):
        self.winlink.unlink()
        self.other.unlink()
        with patch.object(admin.uninstall, "account_removal_reason", return_value=""):
            ready, reply = self.request(True)
            self.assertTrue(ready["account_removable"])
            self.assertTrue(reply["ok"], reply)
            admin.restore()
        self.delete_account.assert_not_called()

    def test_opt_in_removes_account_after_ft8_even_if_row_kept(self):
        self.winlink.unlink()
        self.other.unlink()
        def delete(registration, uid, gid):
            self.assertEqual((registration, uid, gid), (layout.REG, 0, 0))
            self.assertFalse(layout.APP.exists())
            self.assertFalse(layout.DATA.exists())
            self.assertTrue(layout.host())
            return ""
        self.delete_account.side_effect = delete
        with patch.object(admin.uninstall, "account_removal_reason", return_value=""):
            _, reply = self.request(False, remove_user=True)
            self.assertTrue(reply["ok"], reply)
            admin.restore()
        self.delete_account.assert_called_once()

    def test_forged_or_stale_account_choice_cannot_authorize_deletion(self):
        self.winlink.unlink()
        self.other.unlink()
        for checks, choice in ((["Winlink uses k4user."], True), (["", "Mapper installed."], True),
                               ([""], "yes")):
            with self.subTest(checks=checks), patch.object(admin.uninstall, "account_removal_reason",
                                                           side_effect=checks):
                ready, reply = self.request(False, remove_user=choice)
                self.assertEqual(ready["account_removable"], not checks[0])
                self.assertFalse(reply["ok"], reply)
                self.assert_cancelled()

    def test_worker_rejects_changed_account_before_erasing_ft8(self):
        self.winlink.unlink()
        self.other.unlink()
        with patch.object(admin.uninstall, "account_removal_reason", return_value=""):
            _, reply = self.request(True, remove_user=True)
            self.assertTrue(reply["ok"], reply)
            self.account.return_value = SimpleNamespace(pw_uid=123, pw_gid=456)
            with self.assertRaisesRegex(RuntimeError, "account changed"):
                admin.restore()
        self.stop.assert_not_called()
        self.delete_account.assert_not_called()
        self.assertFalse(layout.PENDING.exists())
        self.assert_intact()
