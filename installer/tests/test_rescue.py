"""Installer checks. Only synthetic lsblk data and disposable shell fixtures.

Run the shell fixtures as UID 0 in an isolated Linux test environment. Their
PATH contains only the listed harmless tools and fakes for all disk operations.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1] / "K4-FT8"
ENTRY = "Install-K4-FT8"
MODULE = importlib.util.spec_from_file_location("ft8_targets", SOURCE / "target_partitions.py")
targets = importlib.util.module_from_spec(MODULE)
MODULE.loader.exec_module(targets)


def part(path, size, **changes):
    return dict(dict(type="part", path=path, size=size, fstype="ext4",
                     ro=False, mountpoints=[None]), **changes)


def disk(*children, **changes):
    return dict(dict(type="disk", tran="sata", rm=False, ro=False,
                     mountpoints=[None], children=list(children)), **changes)


RADIO = disk(part("/dev/fake2", 8), part("/dev/fake4", 80))
USB = disk(part("/dev/usb1", 500), tran="usb")
RESCUE = disk(part("/dev/boot1", 40, mountpoints=["/run/archiso/bootmnt"]),
              part("/dev/boot2", 500), tran=None)


def make_package(path):
    manifest = []
    for name in ("offline.py", "account.py", "payload.tar.gz"):
        data = ("fixture " + name).encode()
        (path / name).write_bytes(data)
        manifest.append(hashlib.sha256(data).hexdigest() + "  " + name)
    (path / "SHA256SUMS").write_bytes(("\n".join(manifest) + "\n").encode())


class RescueMedia(unittest.TestCase):
    def test_filter_and_rank(self):
        self.assertEqual(targets.partitions([USB, RADIO, RESCUE]),
                         [(80, "/dev/fake4"), (8, "/dev/fake2")])

    def test_ineligible(self):
        item = part("/dev/fake2", 8)
        self.assertEqual(targets.partitions([disk(item, rm=True), disk(item, ro=True),
            disk(dict(item, mountpoints=["/mnt"]), dict(item, ro=True), dict(item, rm=True),
                 dict(item, children=[item]), dict(item, path="relative"),
                 dict(item, fstype="vfat"))]), [])

    def test_verify_all_three_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            for name in ("offline.py", "account.py", "payload.tar.gz", "SHA256SUMS"):
                make_package(path)
                targets.verify(path)
                (path / name).write_bytes(b"damaged")
                with self.assertRaises(SystemExit):
                    targets.verify(path)
            make_package(path)
            manifest = path / "SHA256SUMS"
            manifest.write_bytes(manifest.read_bytes() * 2)
            with self.assertRaises(SystemExit):
                targets.verify(path)


FAKE_COMMAND = r'''#!/bin/bash
set -eu
name=${0##*/}
printf '%s %s\n' "$name" "$*" >> "$TMPDIR/trace"
case "$name" in
    unshare) shift 3; exec "$@";;
    lsblk) if [[ $1 == --json ]]; then echo "$DEVICES"; else echo "test devices"; fi;;
    readlink) echo "${!#}";;
    mountpoint) [[ -f $TMPDIR/mounted ]];;
    mount)
        dest=${!#}
        [[ $dest == "$TMPDIR"/*/root* ]] || exit 93
        if [[ $1 == -t && $2 == ext4 ]]; then
            : > "$TMPDIR/mounted"
            if [[ $* == *"/dev/fake4 "* ]]; then
                for entry in etc dev run proc sys var usr/sbin; do mkdir -p "$dest/$entry"; done
                touch "$dest/etc/passwd" "$dest/usr/sbin/kui" "$dest/usr/sbin/ksrv"
                chmod +x "$dest/usr/sbin/kui" "$dest/usr/sbin/ksrv"
                echo K4-TEST > "$dest/etc/hostname"
                echo "$FSTAB" > "$dest/etc/fstab"
                app="$dest/opt/k4-ft8"
                state=$FT8_STATE
                if [[ $3 != -o && -n $FT8_AFTER_CONFIRM ]]; then state=$FT8_AFTER_CONFIRM; fi
                case "$state" in
                    installed) mkdir -p "$app"; echo fixture > "$app/managed.sha256";;
                    unknown) mkdir -p "$app";;
                    absent) if [[ -d $app ]]; then mv "$app" "$TMPDIR/previous-app"; fi;;
                    *) exit 95;;
                esac
            fi
        fi;;
    umount) if [[ -f $TMPDIR/mounted ]]; then mv "$TMPDIR/mounted" "$TMPDIR/detached"; fi;;
    rmdir|sync) :;;  # Python cleans up the entire fixture
    chroot)
        [[ $1 == "$TMPDIR"/*/root && $2 == /usr/bin/python3 && $3 == -B ]]
        [[ $4 == /run/k4-ft8-installer/offline.py && $# == 5 ]]
        for file in account.py offline.py payload.tar.gz SHA256SUMS; do
            [[ -s $1/run/k4-ft8-installer/$file ]]
        done
        echo "Staged and called offline.py $5"
        exit "$CHROOT_RC";;
    systemctl) echo 'Simulated reboot';;
    *) exit 94;;
esac
'''


@unittest.skipUnless(os.name == "posix" and os.geteuid() == 0, "Linux shell fixtures require UID 0")
class RescueShell(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.package = self.tmp / "K4-FT8"
        self.package.mkdir()
        for script in (ENTRY, "install.sh", "target_partitions.py"):
            shutil.copyfile(SOURCE / script, self.package / script)
        make_package(self.package)
        commands = self.tmp / "commands"
        commands.mkdir()
        for tool in ("bash", "dirname", "date", "mktemp", "realpath", "tee", "python3",
                     "mkdir", "awk", "touch", "chmod", "cat", "mv", "grep", "cut", "install"):
            (commands / tool).symlink_to(shutil.which(tool))
        for tool in ("unshare", "lsblk", "readlink", "mountpoint", "mount", "umount",
                     "rmdir", "sync", "chroot", "systemctl"):
            path = commands / tool
            path.write_text(FAKE_COMMAND)
            path.chmod(0o700)
        self.env = dict(PATH=str(commands), TMPDIR=str(self.tmp), CHROOT_RC="0",
                        FT8_STATE="absent", FT8_AFTER_CONFIRM="",
                        DEVICES=json.dumps({"blockdevices": [RADIO, RESCUE, USB]}),
                        FSTAB="tmpfs /var/volatile tmpfs defaults 0 0\n/dev/fake1 /boot vfat defaults 0 0")

    def run_fixture(self, text, *args, success=False):
        run = subprocess.run(["bash", str(self.package / ENTRY), *args], text=True, input=text,
                             env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             cwd=self.tmp, timeout=10)
        self.assertEqual(run.returncode == 0, success, run.stdout)
        self.assertTrue(list(self.package.glob("install-*.log")))
        log = self.tmp / "trace"
        trace = log.read_text() if log.exists() else ""
        self.assertFalse((self.tmp / "mounted").exists(), trace)
        return run.stdout, trace

    def test_install_retry_target(self):
        out, trace = self.run_fixture("/dev/fake2\n/dev/fake4\nINSTALL /dev/fake4\n",
                                      "--no-reboot", success=True)
        self.assertIn("Likely K4 root: /dev/fake4", out)
        self.assertIn("Missing Elecraft K4 files", out)
        self.assertIn("K4-TEST", out)
        self.assertIn("Type INSTALL /dev/fake4", out)
        self.assertIn("Staged and called offline.py install", out)
        self.assertIn("mount -t ext4 -o ro,noload", trace)
        self.assertEqual(trace.count("mount -t ext4 /dev/fake4 "), 1)
        self.assertNotIn("systemctl", trace)

    def test_existing_install_updates_through_default_command(self):
        self.env["FT8_STATE"] = "installed"
        out, trace = self.run_fixture("/dev/fake4\nUPDATE /dev/fake4\n", "--no-reboot", success=True)
        self.assertIn("Type UPDATE /dev/fake4", out)
        self.assertIn("verify the installation if it is already current", out)
        self.assertIn("logbook, saved app login, settings and per-band calibration", out)
        self.assertIn("Staged and called offline.py install", out)
        self.assertIn("FT8/FT4 update completed", out)
        self.assertNotIn("uninstall", trace)
        self.assertEqual(trace.count("mount -t ext4 /dev/fake4 "), 1)

    def test_update_rejects_fresh_install_confirmation(self):
        self.env["FT8_STATE"] = "installed"
        out, trace = self.run_fixture("INSTALL /dev/fake4\n", "--target", "/dev/fake4")
        self.assertIn("Type UPDATE /dev/fake4", out)
        self.assertIn("Cancelled before writing", out)
        self.assertNotIn("mount -t ext4 /dev/", trace)
        self.assertNotIn("chroot", trace)

    def test_unrecognized_directory_stops_read_only(self):
        self.env["FT8_STATE"] = "unknown"
        out, trace = self.run_fixture("UPDATE /dev/fake4\n", "--target", "/dev/fake4")
        self.assertIn("invalid FT8/FT4 installation manifest", out)
        self.assertNotIn("mount -t ext4 /dev/", trace)
        self.assertNotIn("chroot", trace)

    def test_remount_cannot_switch_install_and_update(self):
        for before, after, word in (("installed", "absent", "UPDATE"), ("absent", "installed", "INSTALL")):
            with self.subTest(before=before):
                self.env.update(FT8_STATE=before, FT8_AFTER_CONFIRM=after)
                out, trace = self.run_fixture(word+" /dev/fake4\n", "--target", "/dev/fake4")
                self.assertIn("changed since confirmation", out)
                self.assertNotIn("chroot", trace)
                self.assertNotIn("systemctl", trace)

    def test_recovery(self):
        out, trace = self.run_fixture("UNINSTALL FT8/FT4 /dev/fake4\nstay\n",
                                      "--uninstall", "--target", "/dev/fake4", success=True)
        self.assertIn("WARNING", out)
        self.assertIn("ALLCALL", out)
        self.assertIn("Staged and called offline.py uninstall", out)
        self.assertNotIn("systemctl", trace)

    def test_recovery_requires_distinct_confirmation(self):
        out, trace = self.run_fixture("INSTALL /dev/fake4\n", "--uninstall", "--target", "/dev/fake4")
        self.assertIn("Cancelled before writing", out)
        self.assertNotIn("mount -t ext4 /dev/", trace)
        self.assertNotIn("chroot", trace)

    def test_ui_recovery(self):
        for action, word in (("disable-ui", "DISABLE"), ("enable-ui", "ENABLE")):
            with self.subTest(action=action):
                out, _ = self.run_fixture(word+" UI /dev/fake4\n", "--"+action,
                                          "--target", "/dev/fake4", "--no-reboot", success=True)
                self.assertIn("ALL apps", out)
                self.assertIn("Staged and called offline.py "+action, out)

    def test_ui_cancellation(self):
        out, trace = self.run_fixture("INSTALL /dev/fake4\n", "--disable-ui", "--target", "/dev/fake4")
        self.assertIn("Cancelled before writing", out)
        self.assertNotIn("chroot", trace)

    def test_ambiguous_recovery(self):
        out, trace = self.run_fixture("", "--uninstall", "--disable-ui")
        self.assertIn("Choose one recovery action", out)
        self.assertNotIn("mount -t ext4", trace)

    def test_usb_target(self):
        _, trace = self.run_fixture("", "--target", "/dev/usb1")
        self.assertNotIn("mount -t", trace)

    def test_separate_data_mount(self):
        self.env["FSTAB"] += "\n/dev/fake8 /var/local ext4 rw 0 0"
        out, trace = self.run_fixture("", "--target", "/dev/fake4")
        self.assertIn("unsupported partition layout", out)
        self.assertNotIn("mount -t ext4 /dev/", trace)

    def test_corrupt_package(self):
        (self.package / "payload.tar.gz").write_bytes(b"corrupt")
        out, trace = self.run_fixture("")
        self.assertIn("damaged", out)
        self.assertNotIn("lsblk", trace)

    def test_failure_keeps_console(self):
        self.env["CHROOT_RC"] = "8"
        out, trace = self.run_fixture("/dev/fake4\nINSTALL /dev/fake4\n\n")
        self.assertIn("Installer stopped", out)
        self.assertIn("umount -R", trace)
        self.assertNotIn("systemctl", trace)


if __name__ == "__main__":
    unittest.main()
