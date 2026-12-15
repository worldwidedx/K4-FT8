"""Front USB update reader using a simulated removable disk and Linux file descriptors."""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "receiver"))
import usb_export as usb
import verify_usb_export as fixtures


@unittest.skipUnless(sys.platform.startswith("linux"), "requires Linux directory FDs")
class FrontReader(unittest.TestCase):
    def setUp(self):
        # Reuse the export fixture's fake sysfs, device nodes and unmount.
        self.media = fixtures.USB()
        self.addCleanup(self.media.doCleanups)
        self.media.setUp()
        self.media.flags = "ro,nosuid,nodev,noexec,relatime"
        self.package = self.media.output / "K4-FT8-Install.zip"
        self.enterContext(patch.object(usb, "_run", self.command))

    def command(self, args):
        disk = self.media
        if args[0] != "/bin/mount":
            return disk.command(args)
        self.assertEqual(args, ["/bin/mount", "-n", "-i", "-t", "vfat", "-o",
                                "ro,nodev,nosuid,noexec,umask=0077", "/dev/sdb1", str(disk.target)])
        disk.commands.append(args[0])
        disk.mountinfo.write_text(fixtures.AUTOFS + "42 1 %s / %s %s - vfat /dev/sdb1 ro\n"
                                  % (disk.number, disk.target, disk.flags))
        for child in disk.output.iterdir():
            child.rename(disk.target / child.name)
        return b""

    def test_readonly_front_drive_and_insertion_token(self):
        self.media.drive(name="sdc", port="1-3.3")
        disk = self.media.drive()
        (disk / "ro").write_text("1")
        (disk / "sdb1/ro").write_text("1")
        self.assertFalse(usb.detect()["ready"])  # ADIF exports still require writable media.
        self.package.write_bytes(b"installer")
        token, data = usb.read_update()
        self.assertRegex(token, r"^[0-9a-f]{64}$")
        self.assertEqual(data, b"installer")
        self.assertEqual(self.media.commands, ["/sbin/blkid", "/bin/mount", "/bin/umount"])
        self.assertEqual(self.package.read_bytes(), data)
        self.assertFalse(self.media.target.exists())
        self.assertEqual(usb.read_update(), (token, data))
        (self.media.root / usb.FRONT_PORT / "devnum").write_text("9")
        self.assertNotEqual(usb.read_update()[0], token)

    def test_never_probes_rear_drive(self):
        self.media.drive(port="1-3.3")
        with self.assertRaisesRegex(usb.UsbExportError, "front USB"):
            usb.read_update()
        self.assertEqual(self.media.commands, [])

    def test_front_port_prompt_with_no_drive_or_multiple_rear_drives(self):
        with self.assertRaisesRegex(usb.UsbExportError, "front USB port"):
            usb.read_update()
        self.media.drive(port="1-3.3")
        self.media.drive(name="sdc", port="1-3.2")
        with self.assertRaisesRegex(usb.UsbExportError, "front USB port"):
            usb.read_update()
        self.assertEqual(self.media.commands, [])

    def test_busy_front_drive_does_not_fall_back_to_rear(self):
        self.media.drive()
        self.media.drive(name="sdc", port="1-3.2")
        self.media.mountinfo.write_text("2 1 %s / /run/k4mapperusb ro - vfat /dev/sdb1 ro\n"
                                        % self.media.number + fixtures.AUTOFS)
        with self.assertRaisesRegex(usb.UsbExportError, "Front USB is busy.*Check Again"):
            usb.read_update()
        self.assertEqual(self.media.commands, [])

    def test_busy_and_nonfat(self):
        self.media.drive()
        with usb._busy, self.assertRaisesRegex(usb.UsbExportError, "busy"):
            usb.read_update()
        self.media.filesystem = b"ext4"
        with self.assertRaisesRegex(usb.UsbExportError, "FAT32"):
            usb.read_update()
        self.assertEqual(self.media.commands, ["/sbin/blkid"])

    def test_fixed_name_only_and_release_after_errors(self):
        self.media.drive()
        self.package.with_name("other.zip").write_bytes(b"unrelated")
        with self.assertRaisesRegex(usb.UsbExportError, "K4-FT8-Install.zip"):
            usb.read_update()
        outside = self.media.root / "outside"
        outside.write_bytes(b"other filesystem")
        self.package.symlink_to(outside)
        with self.assertRaises(usb.UsbExportError):
            usb.read_update()
        self.package.unlink()
        os.mkfifo(self.package)
        with self.assertRaises(usb.UsbExportError):
            usb.read_update()
        self.assertEqual(self.media.commands.count("/bin/umount"), 3)
        self.assertFalse(self.media.target.exists())

    def test_size_limits(self):
        self.media.drive()
        for size in (0, 8 * 1024 * 1024 + 1):
            with self.package.open("wb") as output:
                output.truncate(size)
            with self.assertRaisesRegex(usb.UsbExportError, "8 MiB"):
                usb.read_update()
        with self.package.open("wb") as output:
            output.truncate(8 * 1024 * 1024)
        self.assertEqual(len(usb.read_update()[1]), 8 * 1024 * 1024)

    def test_unverified_mount(self):
        self.media.drive()
        self.package.write_bytes(b"installer")
        for flags in ("rw,nodev,nosuid,noexec", "ro,nodev,nosuid"):
            self.media.flags = flags
            with self.assertRaises(usb.UsbExportError):
                usb.read_update()
            self.assertFalse(self.media.target.exists())

    def test_media_changed_during_read(self):
        self.media.drive()
        self.package.write_bytes(b"installer")
        read = usb._read_installer

        def changed(directory):
            data = read(directory)
            (self.media.root / usb.FRONT_PORT / "devnum").write_text("42")
            return data

        with patch.object(usb, "_read_installer", changed), self.assertRaisesRegex(usb.UsbExportError, "changed"):
            usb.read_update()
        self.assertFalse(self.media.target.exists())

    def test_unmount_failure_withholds_data(self):
        self.media.drive()
        self.package.write_bytes(b"installer")
        self.media.fail = "/bin/umount"
        with self.assertRaisesRegex(usb.UsbExportError, "leave drive connected"):
            usb.read_update()
        self.assertTrue((self.media.target / self.package.name).is_file())


if __name__ == "__main__":
    unittest.main()
