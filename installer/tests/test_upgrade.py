"""Exercise the real installer with synthetic files in an isolated Linux tree."""
from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import zipfile


HERE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(HERE / "K4-FT8"), str(HERE / "runtime"), str(HERE.parent / "receiver")]
import layout
import offline
import uninstall


class Distribution(unittest.TestCase):
    def test_packaged_program_is_in_release_order(self):
        with zipfile.ZipFile(HERE.parent / "dist/K4-FT8-Install.zip") as package:
            with tempfile.TemporaryDirectory() as temp, patch.object(offline, "STAGE", Path(temp)):
                data = package.read("K4-FT8/payload.tar.gz")
                (offline.STAGE / "payload.tar.gz").write_bytes(data)
                payload = offline.bundle()
        self.assertEqual(set(payload), layout.FILES | {"libk4fnrow.so"})
        digest = layout.sha(layout.manifest(payload).encode("ascii"))
        self.assertEqual(digest, offline.BUILDS[-1])
        self.assertEqual(len(set(offline.BUILDS)), len(offline.BUILDS))


@unittest.skipUnless(sys.platform == "linux" and os.geteuid() == 0, "run under unshare -Ur")
class Installation(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.enterContext(redirect_stdout(io.StringIO()))

        def local(path):
            return self.root / path.relative_to("/")

        def parent(path):
            # Check ownership starting at our fake root, excluding the host's /tmp.
            path.relative_to(self.root)
            for entry in reversed(path.parents):
                if entry == self.root or self.root in entry.parents:
                    layout.trusted(entry, True)

        fields = {key: local(getattr(layout, key)) for key in
                  ("APP", "ROW", "REG", "UNITS", "DROP", "ROW_DROP", "DATA", "PANEL", "PENDING")}
        fields["CONFIG"] = {local(k): v for k, v in layout.CONFIG.items()}
        fields["LINKS"] = {local(k): v for k, v in layout.LINKS.items()}
        self.enterContext(patch.multiple(layout, **fields, parent=parent))
        for path in (layout.APP.parent, layout.UNITS, layout.DATA.parent):
            path.mkdir(parents=True)
        identity = SimpleNamespace(pw_uid=0, pw_gid=0)
        self.lookup = self.enterContext(patch.object(offline.account, "lookup_account", return_value=identity))
        self.old = {name: name.encode() for name in layout.FILES | {"libk4fnrow.so"}}
        self.new = dict(self.old, **{layout.PLUG: b"updated program"})
        builds = tuple(layout.sha(layout.manifest(p).encode()) for p in (self.old, self.new))
        self.enterContext(patch.object(offline, "BUILDS", builds))
        layout.install(self.old, lambda: identity, lambda: None)
        for folder, names in ((layout.DATA, layout.STATE), (layout.PANEL, layout.SETTINGS)):
            for name in names:
                path = folder / name
                path.write_bytes(b"private fixture")
                path.chmod(0o600)
        (layout.ROW / "apps.d/20-other.app").write_bytes(b"other")
        self.before = layout.state(0)
        self.old_inode = layout.APP.stat().st_ino

    def assert_intact(self):
        self.assertEqual(self.old_inode, layout.APP.stat().st_ino)
        self.assertEqual(layout.state(0), self.before)
        self.assertEqual(list(layout.APP.parent.glob(".k4-ft8-update-*")), [])
        layout.check_install()


class RescueUninstall(Installation):
    def setUp(self):
        super().setUp()
        self.account_reason = self.enterContext(patch.object(uninstall, "account_removal_reason", autospec=True, return_value=""))
        self.remove_user = self.enterContext(patch.object(uninstall, "remove_account", autospec=True, return_value=""))

    def test_rescue_shared_uninstall_can_cancel_or_expire(self):
        for answer in ("", "UNINSTALL", EOFError()):
            with self.subTest(answer=answer), patch("builtins.input", side_effect=[answer]), \
                    self.assertRaisesRegex(RuntimeError, "cancelled"):
                offline.remove(layout, uninstall)
            self.assert_intact()

    def test_rescue_refuses_changed_apps_after_confirmation(self):
        def changed(_):
            (layout.REG.parent / "30-test.app").touch()
            return "REMOVE FT8 ONLY"

        with patch("builtins.input", side_effect=changed), self.assertRaisesRegex(RuntimeError, "apps changed"):
            offline.remove(layout, uninstall)
        self.assert_intact()

    def test_rescue_preserves_disabled_row_and_partially_registered_winlink(self):
        (layout.REG.parent / "20-other.app").unlink()
        pat = layout.ROW.parent / "k4-pat/plugins/generic/libk4pat.so"
        pat.parent.mkdir(parents=True)
        pat.write_bytes(b"Winlink")
        disabled = layout.ROW_DROP.with_suffix(".conf.disabled")
        layout.ROW_DROP.rename(disabled)
        answer = self.enterContext(patch("builtins.input", return_value="REMOVE FT8 ONLY"))
        with patch.object(layout, "ROW_DROP", disabled), redirect_stdout(io.StringIO()) as output:
            offline.remove(layout, uninstall)
            answer.assert_called_once()
            self.assertIn("Winlink", output.getvalue())
            # Run again after FT8 removal. The disabled row still belongs to Winlink.
            offline.remove(layout, uninstall)
            answer.assert_called_once()
        self.assertFalse(layout.REG.exists())
        self.assertFalse(layout.APP.exists())
        self.assertFalse(layout.DATA.exists())
        self.assertFalse(layout.ROW_DROP.exists())
        self.assertTrue(disabled.exists())
        self.assertEqual(pat.read_bytes(), b"Winlink")
        self.assertTrue((layout.ROW / layout.HOST).is_file())

    def test_rescue_preserves_registered_app_and_shared_row(self):
        registration = layout.REG.parent / "20-other.app"
        with patch("builtins.input", return_value="REMOVE FT8 ONLY") as answer:
            offline.remove(layout, uninstall)
            answer.assert_called_once()
        self.assertEqual(registration.read_bytes(), b"other")
        self.assertFalse(layout.REG.exists())
        self.assertFalse(layout.APP.exists())
        self.assertTrue(layout.host())
        self.account_reason.assert_not_called()
        self.remove_user.assert_not_called()

    def test_rescue_removes_unused_row_and_keeps_account_by_default(self):
        (layout.REG.parent / "20-other.app").unlink()
        with patch("builtins.input", return_value="") as prompt:
            offline.remove(layout, uninstall)
        self.assertIn("[y/N]", prompt.call_args.args[0])
        self.assertFalse(layout.APP.exists())
        self.assertFalse(layout.ROW.exists())
        self.assertFalse(layout.ROW_DROP.exists())
        self.remove_user.assert_not_called()

    def test_rescue_account_removal_requires_opt_in_and_runs_after_app_erasure(self):
        (layout.REG.parent / "20-other.app").unlink()

        def remove(registration, uid, gid, *, offline):
            self.assertFalse(layout.APP.exists())
            self.assertFalse(layout.DATA.exists())
            return ""

        self.remove_user.side_effect = remove
        with patch("builtins.input", return_value="Yes"):
            offline.remove(layout, uninstall)
        self.account_reason.assert_called_with(layout.REG, 0, 0, offline=True, full=True)
        self.remove_user.assert_called_once_with(layout.REG, 0, 0, offline=True)

    def test_rescue_interrupted_account_prompt_cancels_before_erasure(self):
        (layout.REG.parent / "20-other.app").unlink()
        for answer in (EOFError(), "maybe"):
            with self.subTest(answer=answer), patch("builtins.input", side_effect=[answer]), \
                    self.assertRaisesRegex(RuntimeError, "cancelled"):
                offline.remove(layout, uninstall)
            self.assert_intact()
            self.remove_user.assert_not_called()

    def test_rescue_blocked_account_does_not_offer_removal(self):
        (layout.REG.parent / "20-other.app").unlink()
        self.account_reason.return_value = "The keyboard mapper uses k4user."
        with patch("builtins.input", side_effect=AssertionError("Unexpected account prompt")), \
                redirect_stdout(io.StringIO()) as output:
            offline.remove(layout, uninstall)
        self.assertIn("keyboard mapper", output.getvalue())
        self.assertFalse(layout.APP.exists())
        self.remove_user.assert_not_called()

    def test_rescue_new_account_dependency_invalidates_opt_in(self):
        (layout.REG.parent / "20-other.app").unlink()
        self.account_reason.side_effect = ["", "A new service uses k4user."]
        with patch("builtins.input", return_value="y"), self.assertRaisesRegex(RuntimeError, "new service"):
            offline.remove(layout, uninstall)
        self.assert_intact()
        self.remove_user.assert_not_called()

    def test_rescue_reports_account_retained_after_last_recheck(self):
        (layout.REG.parent / "20-other.app").unlink()
        self.remove_user.return_value = "A new service uses k4user."
        with patch("builtins.input", return_value="y"), redirect_stdout(io.StringIO()) as output:
            offline.remove(layout, uninstall)
        self.assertFalse(layout.APP.exists())
        self.assertIn("A new service uses k4user.", output.getvalue())
        self.assertNotIn("group were removed", output.getvalue())


class Upgrade(Installation):
    def test_upgrade_then_verify_only(self):
        read = Path.open

        def guard(path, *args, **kwargs):
            if layout.DATA in path.parents or layout.PANEL in path.parents:
                self.fail("Opened private file during update")
            return read(path, *args, **kwargs)

        row = {p: p.lstat().st_ctime_ns for p in layout.ROW.rglob("*")}
        with patch.object(Path, "open", guard):
            offline.update(layout, self.new, lambda: None)
            inode = layout.APP.stat().st_ino
            self.assertNotEqual(inode, self.old_inode)
            offline.update(layout, self.new, lambda: None)
        self.assertEqual(inode, layout.APP.stat().st_ino)
        self.assertEqual(layout.state(0), self.before)
        self.assertEqual(row, {p: p.lstat().st_ctime_ns for p in layout.ROW.rglob("*")})
        self.assertEqual((layout.APP / layout.PLUG).read_bytes(), b"updated program")
        for path in (layout.APP, layout.APP / "plugins/generic", layout.APP / "k4-ft8-decode"):
            self.assertEqual(path.stat().st_mode & 0o777, 0o755)
        with self.assertRaisesRegex(RuntimeError, "downgrade"):
            offline.update(layout, self.old, lambda: None)
        self.assertEqual(inode, layout.APP.stat().st_ino)

    def test_bad_inventory_or_unknown_version(self):
        with self.assertRaisesRegex(RuntimeError, "inventory"):
            offline.update(layout, {}, lambda: None)
        with patch.object(offline, "BUILDS", offline.BUILDS[1:]):
            with self.assertRaisesRegex(RuntimeError, "Unrecognized"):
                offline.update(layout, self.new, lambda: None)
        self.assert_intact()

    def test_modified_installation(self):
        path = layout.APP / layout.PLUG
        path.write_bytes(b"modified")
        with self.assertRaisesRegex(RuntimeError, "Unexpected contents"):
            offline.update(layout, self.new, lambda: None)
        self.assertEqual(path.read_bytes(), b"modified")
        self.assertEqual(layout.state(0), self.before)

    def test_missing_account_or_removal_marker(self):
        self.lookup.return_value = None
        with self.assertRaisesRegex(RuntimeError, "account"):
            offline.update(layout, self.new, lambda: None)
        self.lookup.return_value = SimpleNamespace(pw_uid=0)
        (layout.PANEL / "uninstall.pending").unlink()
        with self.assertRaisesRegex(RuntimeError, "Incomplete"):
            offline.update(layout, self.new, lambda: None)
        self.assert_intact()

    def test_staging_or_exchange_failure(self):
        for module, function in ((layout, "put"), (layout, "exchange")):
            with self.subTest(function=function), patch.object(module, function, side_effect=OSError):
                with self.assertRaises(OSError):
                    offline.update(layout, self.new, lambda: None)
                self.assert_intact()

    def test_failed_verification_restores_original(self):
        verify = Mock(side_effect=[None, RuntimeError("boot failed")])
        with self.assertRaisesRegex(RuntimeError, "boot failed"):
            offline.update(layout, self.new, verify)
        self.assert_intact()

    def test_failed_rollback_retains_original(self):
        original = layout.exchange
        verify = Mock(side_effect=[None, RuntimeError("boot failed")])

        def fail_on_rollback(app, stage):
            if app.stat().st_ino != self.old_inode:
                raise OSError("simulated failure")
            original(app, stage)

        with patch.object(layout, "exchange", fail_on_rollback):
            with self.assertRaisesRegex(RuntimeError, "Rollback could not be confirmed"):
                offline.update(layout, self.new, verify)
        backup, = layout.APP.parent.glob(".k4-ft8-update-*")
        self.assertEqual(backup.stat().st_ino, self.old_inode)
        self.assertEqual((backup / layout.PLUG).read_bytes(), self.old[layout.PLUG])
        self.assertEqual(layout.state(0), self.before)
