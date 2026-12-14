"""No target, host identity lookup or real account commands are used."""
from contextlib import ExitStack
import importlib.util
from pathlib import Path
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


src = Path(__file__).resolve().parents[1] / "K4-FT8" / "account.py"
spec = importlib.util.spec_from_file_location("ft8_account", str(src))
account = importlib.util.module_from_spec(spec)
spec.loader.exec_module(account)


def identity(**changes):
    fields = dict(pw_name="k4user", pw_uid=990, pw_gid=986,
                  pw_dir="/opt/k4-user-mapper/home", pw_shell="/sbin/nologin")
    fields.update(changes)
    return SimpleNamespace(**fields)


class AccountTest(unittest.TestCase):
    def setUp(self):
        mocks = ExitStack()
        self.addCleanup(mocks.close)
        self.existing = identity()
        self.group = SimpleNamespace(gr_name="k4user", gr_gid=986)
        self.pwd = Mock()
        self.pwd.getpwnam.return_value = self.existing
        self.pwd.getpwuid.return_value = self.existing
        self.grp = Mock()
        self.grp.getgrgid.return_value = self.grp.getgrnam.return_value = self.group
        self.os = Mock(environ={}, X_OK=1)
        self.os.getgrouplist.return_value = [986]
        self.os.access.side_effect = lambda path, mode: path == "/sbin/nologin"
        self.tools = {"passwd": "/usr/bin/passwd", "useradd": "/usr/sbin/useradd"}
        self.command = Mock(return_value=SimpleNamespace(returncode=0, stdout="k4user L 12/13/2026 0 99999 7 -1\n"))
        self.offline = Mock(return_value=True)
        mocks.enter_context(patch.multiple(account, pwd=self.pwd, grp=self.grp, os=self.os,
                                           shutil=Mock(which=self.tools.get), _offline=self.offline,
                                           subprocess=Mock(run=self.command)))

    def test_reuse_mapper_without_modification(self):
        self.assertIs(account.ensure_account(), self.existing)
        self.assertEqual(self.existing.pw_dir, "/opt/k4-user-mapper/home")
        self.offline.assert_not_called()
        self.assertEqual(self.command.call_count, 1)
        self.assertEqual(self.command.call_args.args[0], ["/usr/bin/passwd", "-S", "k4user"])

    def test_lookup_only_when_missing(self):
        self.pwd.getpwnam.side_effect = KeyError
        self.assertIsNone(account.lookup_account())
        self.command.assert_not_called()

    def test_create_then_reuse(self):
        new = identity(pw_dir="/nonexistent")
        self.pwd.getpwnam.side_effect = [KeyError, new, new]
        self.grp.getgrnam.side_effect = [KeyError, self.group, self.group]
        self.assertIs(account.ensure_account(), new)
        self.assertIs(account.ensure_account(), new)
        commands = [call.args[0] for call in self.command.call_args_list]
        self.assertEqual(commands[0], ["/usr/sbin/useradd", "--system", "--user-group", "--no-create-home",
                                       "--home-dir", "/nonexistent", "--shell", "/sbin/nologin",
                                       "--password", "!", "k4user"])
        self.assertEqual(commands[1:], [["/usr/bin/passwd", "-S", "k4user"]]*2)

    def test_reject_unrelated_or_privileged_identity(self):
        for changes in (dict(pw_uid=0), dict(pw_gid=0), dict(pw_name="other"),
                        dict(pw_shell="/bin/bash"), dict(pw_shell="/opt/fake/nologin"),
                        dict(pw_dir="/home/k4user")):
            with self.subTest(changes=changes):
                self.pwd.getpwnam.return_value = identity(**changes)
                with self.assertRaises(RuntimeError):
                    account.ensure_account()
        self.command.assert_not_called()

    def test_reject_extra_groups_missing_group_and_shared_uid(self):
        self.os.getgrouplist.return_value = [986, 27]
        with self.assertRaises(RuntimeError):
            account.ensure_account()
        self.os.getgrouplist.return_value = [986]
        self.grp.getgrnam.side_effect = KeyError
        with self.assertRaises(RuntimeError):
            account.ensure_account()
        self.grp.getgrnam.side_effect = None
        self.pwd.getpwuid.return_value = identity(pw_name="unrelated")
        with self.assertRaises(RuntimeError):
            account.ensure_account()
        self.command.assert_not_called()

    def test_unverified_or_unlocked_status(self):
        for code, status in ((1, "k4user L"), (0, ""), (0, "other L"), (0, "k4user P"), (0, "k4user NP")):
            self.command.return_value = SimpleNamespace(returncode=code, stdout=status)
            with self.assertRaises(RuntimeError):
                account.ensure_account()
        self.assertTrue(all(call.args[0][1] == "-S" for call in self.command.call_args_list))

    def test_no_creation_on_host_or_group_collision_or_missing_verifier(self):
        self.pwd.getpwnam.side_effect = KeyError
        self.offline.return_value = False
        with self.assertRaises(RuntimeError):
            account.ensure_account()
        self.offline.return_value = True
        with self.assertRaises(RuntimeError):
            account.ensure_account()
        self.grp.getgrnam.side_effect = KeyError
        del self.tools["passwd"]
        with self.assertRaises(RuntimeError):
            account.ensure_account()
        self.command.assert_not_called()

    def test_failed_creation_never_adopts_other_identity(self):
        self.pwd.getpwnam.side_effect = KeyError
        self.grp.getgrnam.side_effect = KeyError
        self.command.side_effect = subprocess.CalledProcessError(1, "mock useradd")
        with self.assertRaises(subprocess.CalledProcessError):
            account.ensure_account()
        self.assertEqual(self.command.call_count, 1)
        self.command.side_effect = None
        with self.assertRaises(RuntimeError):
            account.ensure_account()


if __name__ == "__main__":
    unittest.main()
