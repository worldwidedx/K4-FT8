"""Offline Linux tests. All sysfs, mount, and USB access uses temporary fixtures."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import usb_export as usb


SAMPLE = b"<ADIF_VER:5>3.1.4<EOH>\r\n<CALL:5>W1AWX<MODE:3>FT8<EOR>\r\n"
AUTOFS = "31 24 0:44 / /run/k4mapperusb rw - autofs systemd-1 rw\n"


@unittest.skipUnless(sys.platform.startswith("linux"), "requires Linux directory FDs (WSL works)")
class USB(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.blocks = self.root / "sys"
        self.blocks.mkdir()
        self.mountinfo = self.root / "mountinfo"
        self.mountinfo.write_text(AUTOFS)
        self.output = self.root / "stick"
        self.output.mkdir()
        self.target = self.root / "target"
        dev = self.root.stat().st_dev
        self.number = "%d:%d" % (os.major(dev), os.minor(dev))
        self.filesystem = b"vfat\n"
        self.flags = "rw"
        self.fail = None
        self.swap = False
        self.commands = []
        self.check_node = usb._node_identity
        for name, value in (("BLOCKS", self.blocks), ("MOUNTINFO", self.mountinfo),
                            ("_run", self.command), ("_node_identity", lambda *_: (13, 914))):
            self.override(usb, name, value)
        self.override(usb.tempfile, "mkdtemp", self.mountpoint)

    def override(self, obj, key, value):
        mock = patch.object(obj, key, value)
        mock.start()
        self.addCleanup(mock.stop)

    def mountpoint(self, prefix, dir):
        self.assertEqual(dir, "/run")
        self.assertTrue(prefix.startswith("k4-ft8-"))
        self.target.mkdir()
        return str(self.target)

    def command(self, args):
        self.commands.append(args[0])
        if args[0] == self.fail:
            raise subprocess.CalledProcessError(1, args)
        if args[0] == "/sbin/blkid":
            self.assertEqual(args[1:-1], ["-p", "-s", "TYPE", "-o", "value"])
            return self.filesystem
        self.assertEqual(args[-1], str(self.target))
        self.assertIn("-n", args)
        if args[0] == "/bin/mount":
            self.assertEqual(args[-2], "/dev/sdb1")
            self.assertIn("vfat", args)
            self.assertIn("rw,nodev,nosuid,noexec,umask=0077", args)
            self.mountinfo.write_text(AUTOFS + "42 1 %s / %s %s - vfat /dev/sdb1 rw\n"
                                      % (self.number, self.target, self.flags))
            if self.swap:
                (self.root / usb.FRONT_PORT / "devnum").write_text("99")
            # Simulate contents appearing at the mountpoint.
            for child in self.output.iterdir():
                child.rename(self.target / child.name)
        else:
            self.assertEqual(args[0], "/bin/umount")
            for child in self.target.iterdir():
                child.rename(self.output / child.name)
            self.mountinfo.write_text(AUTOFS)
        return b""

    def drive(self, name="sdb", port=usb.FRONT_PORT, parts=1, removable="1", interface="08"):
        device = self.root / port
        iface = device / (port + ":1.0")
        disk = iface / "host2" / "block" / name
        disk.mkdir(parents=True)
        (self.blocks / name).symlink_to(disk)
        (device / "devnum").write_text("8")
        (iface / "bInterfaceClass").write_text(interface)
        (disk / "removable").write_text(removable)
        for n in range(parts + 1):
            block = disk
            if n:
                block = disk / (name + str(n))
                block.mkdir()
                (block / "partition").write_text(str(n))
            (block / "holders").mkdir()
            (block / "size").write_text("4096")
            (block / "ro").write_text("0")
            (block / "dev").write_text(self.number if n == parts else "8:16")
        return disk

    def test_no_internal_disk_hid_or_fixed_disk(self):
        self.drive(name="sda", port="internal")
        self.drive(name="sdb", interface="03")
        self.drive(name="sdc", port="1-3.3", removable="0")
        (self.blocks / "sdd").mkdir()
        self.assertFalse(usb.detect()["ready"])
        self.assertEqual(self.commands, [])

    def test_reject_regular_file_or_link_in_place_of_device(self):
        link = self.root / "sdb1"
        link.symlink_to(self.mountinfo)
        for node in [self.mountinfo, link]:
            with self.assertRaises(usb.UsbExportError):
                self.check_node(node, self.number)

    def test_front_preference_and_ambiguity(self):
        self.drive(name="sdc", port="1-3.2")
        self.assertTrue(usb.detect()["ready"])
        self.drive(name="sdd", port="1-3.3")
        self.assertFalse(usb.detect()["ready"])
        self.drive()
        status = usb.detect()
        self.assertTrue(status["ready"])
        self.assertIn("Front", status["text"])
        self.assertEqual(usb._identify()[0], "/dev/sdb1")

    def test_no_fallback_when_front_is_occupied(self):
        self.drive()
        self.drive(name="sdc", port="1-3.2")
        self.mountinfo.write_text("2 1 %s / /run/k4mapperusb ro - vfat /dev/sdb1 ro\n"
                                  % self.number + AUTOFS)
        self.assertIn("in use", usb.detect()["text"])
        self.assertEqual(self.commands, [])

    def test_reject_partitioned_or_busy_or_readonly(self):
        disk = self.drive(parts=2)
        self.assertFalse(usb.detect()["ready"])
        (disk / "sdb2" / "partition").unlink()
        holder = disk / "holders" / "dm-1"
        holder.touch()
        self.assertIn("in use", usb.detect()["text"])
        holder.unlink()
        (disk / "sdb1" / "ro").write_text("1")
        self.assertIn("read-only", usb.detect()["text"])
        self.assertEqual(self.commands, [])

    def test_wrong_format_or_missing_signature(self):
        self.drive(parts=0)
        self.filesystem = b"exfat\n"
        self.assertFalse(usb.detect()["ready"])
        self.fail = "/sbin/blkid"
        self.assertFalse(usb.detect()["ready"])
        self.assertEqual(self.commands, ["/sbin/blkid"] * 2)

    def test_refuse_token_reuse_and_arbitrary_paths(self):
        self.drive()
        token = usb.detect()["token"]
        (self.root / usb.FRONT_PORT / "devnum").write_text("12")
        for invalid in [token, "/dev/sda4", "../bad", ""]:
            with self.assertRaises(usb.UsbExportError):
                usb.export(SAMPLE, invalid)
        self.assertNotIn("/bin/mount", self.commands)

    def test_prevent_concurrent_operations(self):
        with usb._busy:
            self.assertFalse(usb.detect()["ready"])
            with self.assertRaises(usb.UsbExportError):
                usb.export(SAMPLE, "token")
        self.assertEqual(self.commands, [])

    def test_verified_snapshot_and_no_overwrite(self):
        self.drive()
        outside = self.root / "other"
        outside.write_bytes(b"outside")
        (self.output / "K4FT8_20261213_120000Z.adi").write_bytes(b"old")
        (self.output / "K4FT8_20261213_120000Z_1.adi").symlink_to(outside)
        with patch.object(usb, "datetime") as clock:
            clock.datetime.now.return_value.strftime.return_value = "K4FT8_20261213_120000Z"
            name = usb.export(SAMPLE, usb.detect()["token"])
        self.assertEqual(name, "K4FT8_20261213_120000Z_2.adi")
        self.assertEqual((self.output / name).read_bytes(), SAMPLE)
        self.assertEqual((self.output / "K4FT8_20261213_120000Z.adi").read_bytes(), b"old")
        self.assertEqual(outside.read_bytes(), b"outside")
        self.assertFalse(list(self.output.glob("*.part")))
        self.assertEqual(self.commands[-2:], ["/bin/mount", "/bin/umount"])
        self.assertFalse(self.target.exists())
        self.assertEqual(self.mountinfo.read_text(), AUTOFS)

    def test_mount_failure_does_not_write_under_run(self):
        self.drive()
        self.fail = "/bin/mount"
        with self.assertRaisesRegex(usb.UsbExportError, "mount"):
            usb.export(SAMPLE, usb.detect()["token"])
        self.assertFalse(self.target.exists())
        self.assertNotIn("/bin/umount", self.commands)

    def test_readonly_or_swapped_during_mount(self):
        self.drive()
        for self.flags, self.swap in [("ro", False), ("rw", True)]:
            with self.assertRaises(usb.UsbExportError):
                usb.export(SAMPLE, usb.detect()["token"])
            self.assertEqual(self.commands[-1], "/bin/umount")
            self.assertFalse(list(self.output.iterdir()))

    def test_mount_replaced_before_directory_open(self):
        self.number = "99:201"
        self.drive()
        with self.assertRaisesRegex(usb.UsbExportError, "mount changed"):
            usb.export(SAMPLE, usb.detect()["token"])
        self.assertFalse(list(self.output.iterdir()))
        self.assertEqual(self.commands[-1], "/bin/umount")

    def test_readback_mismatch(self):
        self.drive()
        def corrupt(_fd):
            next(self.target.glob("*.part")).write_bytes(b"bad data")
        with patch.object(os, "fsync", side_effect=corrupt):
            with self.assertRaisesRegex(usb.UsbExportError, "verification failed"):
                usb.export(SAMPLE, usb.detect()["token"])
        self.assertFalse(list(self.output.iterdir()))
        self.assertEqual(self.commands[-1], "/bin/umount")

    def test_failure_before_commit_does_not_leave_partial_adi(self):
        self.drive()
        for action in ["fsync", "replace"]:
            with patch.object(os, action, side_effect=OSError("no space")):
                with self.assertRaises(usb.UsbExportError):
                    usb.export(SAMPLE, usb.detect()["token"])
            self.assertFalse(list(self.output.iterdir()))
            self.assertEqual(self.commands[-1], "/bin/umount")

    def test_no_success_or_recursive_removal_on_unmount_failure(self):
        self.drive()
        self.fail = "/bin/umount"
        (self.output / "other.txt").write_bytes(b"external")
        with self.assertRaisesRegex(usb.UsbExportError, "leave drive connected"):
            usb.export(SAMPLE, usb.detect()["token"])
        self.assertEqual((self.target / "other.txt").read_bytes(), b"external")
        self.assertFalse(usb.detect()["ready"])


if __name__ == "__main__":
    unittest.main()
