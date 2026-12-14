"""Detect a K4 USB flash drive and export a verified ADI snapshot on demand."""

import contextlib
import datetime
import hashlib
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import tempfile
import threading


BLOCKS = Path("/sys/class/block")
MOUNTINFO = Path("/proc/self/mountinfo")
FRONT_PORT = "1-3.1"
_busy = threading.Lock()


class UsbExportError(RuntimeError):
    pass


def _mounts():
    # Self-created mountpoint names contain no mountinfo escape characters.
    for line in MOUNTINFO.read_text(errors="replace").splitlines():
        fields = line.split()
        yield fields[4], (fields[2], fields[fields.index("-") + 1], fields[5].split(","))


def _drive():
    drives = []
    for block in BLOCKS.glob("sd*"):
        if not re.fullmatch(r"sd[a-z]+", block.name) or block.name == "sda":
            continue
        disk = block.resolve(strict=True)
        interface = next((p for p in disk.parents if (p / "bInterfaceClass").is_file()), None)
        if not interface or (interface / "bInterfaceClass").read_text().strip() != "08":
            continue
        if (disk / "removable").read_text().strip() != "1":
            continue
        front = any(p.name == FRONT_PORT for p in disk.parents)
        drives.append((disk, interface.parent, front))
    candidates = [drive for drive in drives if drive[2]] or drives
    if not candidates:
        raise UsbExportError("Insert a FAT32 USB flash drive")
    if len(candidates) != 1:
        raise UsbExportError("Connect one USB flash drive or use the front port")
    return candidates[0]


def _node_identity(dev, number):
    node = dev.lstat()
    if not stat.S_ISBLK(node.st_mode) or number != "%d:%d" % (os.major(node.st_rdev), os.minor(node.st_rdev)):
        raise UsbExportError("USB drive changed · retry")
    return node.st_ino, node.st_ctime_ns


def _identify(own_mount=None):
    disk, usb, front = _drive()
    partitions = [p for p in disk.glob(disk.name + "*") if (p / "partition").exists()]
    if len(partitions) > 1:
        raise UsbExportError("Use a flash drive with a single FAT32 volume")
    volume = partitions[0] if partitions else disk
    occupied = {m[0] for path, m in _mounts() if path != own_mount}
    for block in [disk] + partitions:
        if (block / "dev").read_text().strip() in occupied or any((block / "holders").iterdir()):
            raise UsbExportError("USB drive in use · retry when idle")
        if (block / "ro").read_text().strip() != "0":
            raise UsbExportError("USB drive is read-only")
    dev = Path("/dev") / volume.name
    number = (volume / "dev").read_text().strip()
    # Bind the chosen drive to this insertion, even when Linux reuses /dev/sdb1.
    identity = (str(volume), number, _node_identity(dev, number),
                (usb / "devnum").read_text().strip(), (volume / "size").read_text().strip())
    token = hashlib.sha256(repr(identity).encode()).hexdigest()
    return str(dev), number, token, front


def _run(args):
    return subprocess.run(args, check=True, timeout=10, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout


def _probe():
    dev, number, token, front = _identify()
    try:
        filesystem = _run(["/sbin/blkid", "-p", "-s", "TYPE", "-o", "value", dev]).strip()
    except subprocess.CalledProcessError:
        filesystem = b""
    if filesystem != b"vfat":
        raise UsbExportError("Use a writable FAT32 USB drive")
    return dev, number, token, front


def detect():
    if not _busy.acquire(blocking=False):
        return dict(ready=False, text="USB export in progress", token="")
    try:
        _, _, token, front = _probe()
        return dict(ready=True, text=("Front USB" if front else "USB") + " · FAT drive ready", token=token)
    except UsbExportError as error:
        return dict(ready=False, text=str(error), token="")
    except (OSError, subprocess.SubprocessError):
        return dict(ready=False, text="USB drive unavailable · check drive and retry", token="")
    finally:
        _busy.release()


@contextlib.contextmanager
def _mounted(dev, number, token):
    # Keep media outside the trial directory, which is removed recursively on rollback.
    # Never use TemporaryDirectory/rmtree on a directory that could still be mounted.
    path = tempfile.mkdtemp(prefix="k4-ft8-export-", dir="/run")
    try:
        try:
            _run(["/bin/mount", "-n", "-i", "-t", "vfat", "-o", "rw,nodev,nosuid,noexec,umask=0077", dev, path])
        except (OSError, subprocess.SubprocessError) as error:
            raise UsbExportError("Could not mount USB drive for writing") from error
        actual, filesystem, opts = dict(_mounts()).get(path, (None, None, []))
        if actual != number or filesystem != "vfat" or "rw" not in opts:
            raise UsbExportError("USB drive unavailable or read-only")
        if _identify(path)[2] != token:
            raise UsbExportError("USB drive changed · select the drive again")
        # Pin this exact filesystem. An unplug must never redirect a write to /run.
        directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            device = os.fstat(directory).st_dev
            if number != "%d:%d" % (os.major(device), os.minor(device)):
                raise UsbExportError("USB mount changed · retry")
            yield directory
            if _identify(path)[2] != token:
                raise UsbExportError("USB drive changed during export")
        finally:
            os.close(directory)
    finally:
        try:
            if path in dict(_mounts()):
                _run(["/bin/umount", "-n", "-i", path])
            os.rmdir(path)
        except (OSError, subprocess.SubprocessError) as error:
            raise UsbExportError("USB release failed · leave drive connected") from error


def _write_snapshot(directory, data):
    # Stage with a non-ADI extension so an interrupted write cannot be mistaken
    # for a finished contact log. The final name is also reserved exclusively.
    part = "K4FT8_" + secrets.token_hex(8) + ".part"
    create = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(part, create, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        with os.fdopen(os.open(part, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory), "rb") as check:
            if check.read(len(data) + 1) != data:
                raise UsbExportError("USB verification failed · contacts retained")
        stem = datetime.datetime.now(datetime.timezone.utc).strftime("K4FT8_%Y%m%d_%H%M%SZ")
        for index in range(100):
            name = (stem if index == 0 else stem + "_" + str(index)) + ".adi"
            try:
                placeholder = os.open(name, create, 0o600, dir_fd=directory)
            except FileExistsError:
                continue
            os.close(placeholder)
            try:
                os.replace(part, name, src_dir_fd=directory, dst_dir_fd=directory)
            except OSError:
                os.unlink(name, dir_fd=directory)
                raise
            os.fsync(directory)
            return name
        raise UsbExportError("No unused export filename · retry in a moment")
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(part, dir_fd=directory)


def export(data, token):
    """Return a basename only after the file is verified and the drive released."""
    if not isinstance(data, bytes) or not data or not token:
        raise UsbExportError("Select contacts and a ready USB drive")
    if not _busy.acquire(blocking=False):
        raise UsbExportError("USB busy · retry in a moment")
    try:
        dev, number, current, _ = _probe()
        if current != token:
            raise UsbExportError("USB drive changed · retry with the current drive")
        with _mounted(dev, number, token) as directory:
            return _write_snapshot(directory, data)
    except (OSError, subprocess.SubprocessError) as error:
        raise UsbExportError("USB export failed · check drive and free space") from error
    finally:
        _busy.release()
