"""Export verified ADI snapshots or read an installer from the K4 front USB port."""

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
UPDATE_NAME = "K4-FT8-Install.zip"
MAX_UPDATE = 8 * 1024 * 1024
_busy = threading.Lock()


class UsbExportError(RuntimeError):
    pass


def _mounts():
    # Self-created mountpoint names contain no mountinfo escape characters.
    for line in MOUNTINFO.read_text(errors="replace").splitlines():
        fields = line.split()
        yield fields[4], (fields[2], fields[fields.index("-") + 1], fields[5].split(","))


def _drive(*, for_update=False):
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
    front_drives = [drive for drive in drives if drive[2]]
    if for_update:
        if len(front_drives) != 1:
            raise UsbExportError("Insert one FAT32 flash drive in the front USB port.")
        return front_drives[0]
    # Logbook exports can still use a single rear drive.
    candidates = front_drives or drives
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


def _identify(own_mount=None, *, for_update=False):
    disk, usb, front = _drive(for_update=for_update)
    partitions = [p for p in disk.glob(disk.name + "*") if (p / "partition").exists()]
    if len(partitions) > 1:
        raise UsbExportError("Use a flash drive with a single FAT32 volume")
    volume = partitions[0] if partitions else disk
    occupied = {m[0] for path, m in _mounts() if path != own_mount}
    for block in [disk] + partitions:
        if (block / "dev").read_text().strip() in occupied or any((block / "holders").iterdir()):
            if for_update:
                raise UsbExportError("Front USB is busy. Wait a few seconds, then tap Check Again.")
            raise UsbExportError("USB drive in use · retry when idle")
        if not for_update and (block / "ro").read_text().strip() != "0":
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


def _probe(*, for_update=False):
    dev, number, token, front = _identify(for_update=for_update)
    try:
        filesystem = _run(["/sbin/blkid", "-p", "-s", "TYPE", "-o", "value", dev]).strip()
    except subprocess.CalledProcessError:
        filesystem = b""
    if filesystem != b"vfat":
        if for_update:
            raise UsbExportError("Use a FAT32 flash drive in the front USB port.")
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
def _mounted(dev, number, token, *, for_update=False):
    # Keep media outside the trial directory, which is removed recursively on rollback.
    # Never use TemporaryDirectory/rmtree on a directory that could still be mounted.
    mode = "ro" if for_update else "rw"
    path = tempfile.mkdtemp(prefix="k4-ft8-update-" if for_update else "k4-ft8-export-", dir="/run")
    try:
        try:
            _run(["/bin/mount", "-n", "-i", "-t", "vfat", "-o",
                  mode + ",nodev,nosuid,noexec,umask=0077", dev, path])
        except (OSError, subprocess.SubprocessError) as error:
            if for_update:
                raise UsbExportError("Could not mount the front USB drive read-only.") from error
            raise UsbExportError("Could not mount USB drive for writing") from error
        actual, filesystem, opts = dict(_mounts()).get(path, (None, None, []))
        if actual != number or filesystem != "vfat" or mode not in opts:
            raise UsbExportError("USB drive unavailable or mounted in the wrong mode")
        if for_update and ("rw" in opts or not {"nodev", "nosuid", "noexec"}.issubset(opts)):
            raise UsbExportError("Could not verify the read-only USB mount.")
        if _identify(path, for_update=for_update)[2] != token:
            raise UsbExportError("USB drive changed · select the drive again")
        # Pin this exact filesystem. An unplug must never redirect a write to /run.
        directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            device = os.fstat(directory).st_dev
            if number != "%d:%d" % (os.major(device), os.minor(device)):
                raise UsbExportError("USB mount changed · retry")
            yield directory
            if _identify(path, for_update=for_update)[2] != token:
                raise UsbExportError("USB drive changed · try again")
        finally:
            os.close(directory)
    finally:
        try:
            if path in dict(_mounts()):
                _run(["/bin/umount", "-n", "-i", path])
            os.rmdir(path)
        except (OSError, subprocess.SubprocessError) as error:
            raise UsbExportError("USB release failed · leave drive connected") from error


def _read_installer(directory):
    # Open only the named file relative to the pinned USB volume. O_NONBLOCK
    # lets us reject a non-regular file even if opening it would normally wait.
    def opener(name, flags):
        return os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)

    try:
        source = open(UPDATE_NAME, "rb", opener=opener)
    except FileNotFoundError as error:
        raise UsbExportError("Copy K4-FT8-Install.zip to the root of the front USB drive.") from error
    with source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
                info.st_dev != os.fstat(directory).st_dev or not 0 < info.st_size <= MAX_UPDATE):
            raise UsbExportError("Use a complete K4-FT8-Install.zip up to 8 MiB.")
        data = source.read(info.st_size + 1)
        after = os.stat(UPDATE_NAME, dir_fd=directory, follow_symlinks=False)
        if (len(data) != info.st_size or not os.path.samestat(info, after) or
                info.st_size != after.st_size or info.st_ctime_ns != after.st_ctime_ns or
                info.st_mtime_ns != after.st_mtime_ns):
            raise UsbExportError("The USB file changed. Check the drive and retry.")
        return data


def read_update():
    """Read in the admin helper's private mount namespace. Caller verifies the signature."""
    if not _busy.acquire(blocking=False):
        raise UsbExportError("USB busy · retry in a moment")
    try:
        dev, number, token, _ = _probe(for_update=True)
        with _mounted(dev, number, token, for_update=True) as directory:
            return token, _read_installer(directory)
    except (OSError, subprocess.SubprocessError) as error:
        raise UsbExportError("Could not read K4-FT8-Install.zip from the front USB drive.") from error
    finally:
        _busy.release()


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
