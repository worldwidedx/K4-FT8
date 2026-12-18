"""Account removal uses a disposable root and simulated passwd tools."""
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "receiver"))
import uninstall


@unittest.skipUnless(sys.platform == "linux" and os.geteuid() == 0, "run under unshare -Ur")
class AccountRemoval(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.registration = self.root / "opt/k4-fn-row/apps.d/10-ft8.app"
        self.registration.parent.mkdir(parents=True)
        self.registration.touch()
        (self.root / "proc").mkdir()
        for name in ("userdel", "groupdel"):
            file = self.file("usr/sbin/" + name, "fixture")
            file.chmod(0o700)
        self.user = SimpleNamespace(pw_name="k4user", pw_uid=422, pw_gid=423,
                                    pw_dir="/nonexistent", pw_shell="/sbin/nologin")
        self.group = SimpleNamespace(gr_name="k4user", gr_gid=423, gr_mem=[])
        self.users = [self.user]
        self.groups = [self.group]

        def get(entries):
            if not entries:
                raise KeyError("k4user")
            return entries[0]

        self.enterContext(patch.object(uninstall.pwd, "getpwnam", side_effect=lambda _: get(self.users)))
        self.enterContext(patch.object(uninstall.grp, "getgrnam", side_effect=lambda _: get(self.groups)))
        self.enterContext(patch.object(uninstall.pwd, "getpwall", side_effect=lambda: self.users))
        self.enterContext(patch.object(uninstall.grp, "getgrall", side_effect=lambda: self.groups))
        self.enterContext(patch.object(uninstall.os, "getgrouplist", return_value=[423]))
        self.locked = b"k4user L"
        self.foreign_files = b""
        self.delete_calls = []
        self.enterContext(patch.object(uninstall.subprocess, "run", side_effect=self.simulate))

    def simulate(self, args, **kwargs):
        # Never invoke a real account tool, regardless of a failing assertion.
        if args[0] == "/usr/bin/passwd":
            self.assertEqual(args[1:], ["-S", "k4user"])
            return SimpleNamespace(stdout=self.locked)
        if args[0] == "/usr/bin/find":
            self.assertEqual(args[1], str(self.root))
            self.assertIn("-xdev", args)
            self.assertIn("-gid", args)
            return SimpleNamespace(stdout=self.foreign_files)
        self.assertEqual(Path(args[0]).parent, self.root / "usr/sbin")
        self.assertEqual(args[1:], ["k4user"])
        tool = Path(args[0]).name
        self.delete_calls.append(tool)
        if tool == "userdel":
            self.users.clear()
        elif tool == "groupdel":
            self.groups.clear()
        else:
            self.fail("Unexpected tool " + tool)

    def file(self, path, text):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        return file

    def reason(self, **kwargs):
        return uninstall.account_removal_reason(self.registration, 422, 423, **kwargs)

    def remove(self, **kwargs):
        return uninstall.remove_account(self.registration, 422, 423, **kwargs)

    def test_partial_installs_protect_account(self):
        for marker in ("opt/k4-user-mapper", "var/lib/systemd/linger/k4user",
                       "etc/systemd/system/run-k4mapperusb.mount", "opt/k4-pat",
                       "var/local/k4-pat", "etc/systemd/system/run-k4patdisk.automount",
                       "opt/k4-fn-row/apps.d/21-other.app"):
            with self.subTest(marker=marker):
                path = self.file(marker, "")
                self.assertTrue(self.reason())
                self.assertTrue(self.remove())
                path.unlink()
        self.assertEqual(self.delete_calls, [])

    def test_identity_home_lock_and_other_group_member(self):
        self.user.pw_dir = "/opt/k4-user-mapper/home"
        self.assertTrue(self.reason())
        self.user.pw_dir = "/nonexistent"
        home = self.file("nonexistent", "")
        self.assertTrue(self.reason())
        home.unlink()
        self.locked = b"k4user P"
        self.assertTrue(self.reason())
        self.locked = b"k4user L"
        self.users.append(SimpleNamespace(pw_name="other", pw_uid=987, pw_gid=423))
        self.assertTrue(self.reason())
        self.users.pop()
        self.group.gr_mem = ["other"]
        self.assertTrue(self.remove())
        self.assertEqual(self.delete_calls, [])

    def test_foreign_files_and_dormant_services_block_deletion(self):
        self.file("etc/systemd/system/k4-ft8-tx.service", "User=k4user")
        self.file("etc/systemd/system/k4-ft8-usb.socket", "SocketGroup=k4user")
        self.assertEqual(self.reason(full=True), "")
        for name, text in (("lib/systemd/system/other.socket", "SocketGroup=423"),
                           ("etc/systemd/system/k4-ft8-tx.service.d/other.conf", "SupplementaryGroups=104 423"),
                           ("etc/init.d/other", "su -s /bin/sh k4user"),
                           ("etc/cron.d/other", "* * * * * k4user /opt/other"),
                           ("etc/crontab", "* * * * * k4user /usr/bin/report"),
                           ("etc/fstab", "LABEL=APP /mnt/other vfat defaults,gid=423 0 0"),
                           ("etc/udev/rules.d/70-other.rules", 'GROUP="k4user"'),
                           ("etc/systemd/system/other.mount", "Options=vfat,uid=422,nosuid")):
            with self.subTest(name=name):
                file = self.file(name, text)
                self.assertTrue(self.reason(full=True))
                self.assertTrue(self.remove())
                file.unlink()
        self.foreign_files = b"/var/lib/other/state"
        self.assertTrue(self.remove())
        self.assertEqual(self.delete_calls, [])

    def test_live_process_use_and_rescue_proc_isolation(self):
        self.file("proc/15/status", "Uid:\t0\t0\t0\t0\nGid:\t0\t0\t0\t0\nGroups:\t0 423\n")
        cgroup = self.file("proc/15/cgroup", "0::/system.slice/k4-ft8-rx.service\n")
        self.assertEqual(self.reason(full=True), "")
        self.assertTrue(self.remove())  # No process exemptions after stopping FT8.
        cgroup.write_text("0::/system.slice/other.service\n")
        self.assertTrue(self.reason(full=True))
        self.assertEqual(self.reason(full=True, offline=True), "")
        self.assertEqual(self.delete_calls, [])

    def test_verified_deletion_after_last_row_removed(self):
        self.registration.unlink()
        self.registration.parent.rmdir()
        self.registration.parent.parent.rmdir()
        self.assertEqual(self.remove(), "")
        self.assertEqual(self.delete_calls, ["userdel", "groupdel"])
        self.assertEqual(self.users, [])
        self.assertEqual(self.groups, [])

    def test_inconclusive_check_and_replaced_identity_fail_closed(self):
        with patch.object(uninstall, "_owns_other_files", side_effect=PermissionError()):
            self.assertTrue(self.remove())
        self.user.pw_uid = 999
        self.assertTrue(self.remove())
        self.assertEqual(self.delete_calls, [])
