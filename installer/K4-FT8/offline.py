"""Install only on the selected, inactive K4 root from SystemRescue."""
import contextlib
import ctypes
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile

import account

STAGE = Path("/run/k4-ft8-installer")

# SHA-256 of each released app's managed.sha256, oldest first. Installer-only
# releases reuse the same entry. These identify our programs, never K4 firmware.
BUILDS = (
    "79b725df7f70f9499cf653c9b61841da6e261c81e208adefc855008398f86492",  # 0.1.0
    "7abf89045590580f7901e309b3ed62480fd7ac64e1c22a9113887d61fd06ad01",  # 0.1.1 / 0.1.2
)


def exchange(left, right):
    """Atomically exchange two nonempty directories on the offline Linux disk."""
    libc = ctypes.CDLL(None, use_errno=True)
    rename = getattr(libc, "renameat2", None)
    if rename is None:
        raise RuntimeError("This system cannot safely exchange program directories.")
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    at_fdcwd, rename_exchange = -100, 2
    if rename(at_fdcwd, os.fsencode(left), at_fdcwd, os.fsencode(right), rename_exchange):
        error = ctypes.get_errno()
        raise OSError(error, "Cannot exchange program directories: " + os.strerror(error))


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def stage_program(model, stage, payload, manifest):
    # Match the fresh install's permissions. mkdtemp alone excludes k4user.
    stage.chmod(0o755)
    with contextlib.ExitStack() as undo:
        for folder in (stage / "plugins", stage / "plugins/generic"):
            model.make_dir(folder, undo)
        for name in sorted(model.FILES):
            mode = 0o755 if name.startswith("k4-ft8-") else 0o644
            model.put(stage / name, payload[name], undo, mode)
        model.put(stage / model.MARK, manifest, undo)
        model.checked_text(stage / model.MARK, manifest)
        actual = model.manifest({k: (stage / k).read_bytes() for k in model.FILES})
        model.require(actual == manifest, "Staged program verification failed.")
        for directory in (stage / "plugins/generic", stage / "plugins", stage, stage.parent):
            sync_dir(directory)
        undo.pop_all()


def update(model, payload, verify_boot):
    model.require(set(payload) == model.FILES | {"libk4fnrow.so"}, "Invalid program inventory.")
    identity = account.lookup_account()
    model.require(identity is not None, "Missing restricted account. Update stopped.")
    app = model.APP
    model.require(not os.path.ismount(app), "Unexpected mount at the program directory.")

    def verify():
        model.check_install()
        verify_boot()
        model.require(model.exists(model.DATA) and model.exists(model.PANEL / "uninstall.pending"),
                      "Incomplete FT8/FT4 data directories. Update stopped.")
        return model.state(identity.pw_uid)  # Metadata only, including any SQLite sidecars.

    before = verify()
    current = (app / model.MARK).read_bytes()
    desired = model.manifest(payload)
    if current == desired.encode("ascii"):
        print("FT8/FT4 is already current. Installation verified. No files changed.")
        return
    old, new = model.sha(current), model.sha(desired.encode("ascii"))
    model.require(old in BUILDS and new in BUILDS and BUILDS.index(old) < BUILDS.index(new),
                  "Unrecognized app version or downgrade. Existing installation left intact.")

    stage = Path(tempfile.mkdtemp(prefix=".k4-ft8-update-", dir=str(app.parent)))
    cleanup = True
    try:
        stage_program(model, stage, payload, desired)
        # Never let an interruption remove the only backup. After exchange the
        # old directory stays at 'stage' until the new installation checks out.
        cleanup = False
        try:
            exchange(app, stage)
        except (OSError, RuntimeError):
            cleanup = True
            raise
        try:
            sync_dir(app.parent)
            model.checked_text(app / model.MARK, desired)
            model.require(verify() == before, "FT8/FT4 data changed during update.")
        except BaseException:
            try:
                exchange(app, stage)
                sync_dir(app.parent)
            except BaseException as error:
                raise RuntimeError("Rollback could not be confirmed. Keep both directories "
                                   "for recovery: " + str(app) + " and " + str(stage)) from error
            cleanup = True
            print("Update verification failed. Previous program restored.")
            raise
        cleanup = True
    finally:
        if cleanup:
            shutil.rmtree(stage)
            sync_dir(app.parent)
    print("Updated FT8/FT4. Logbook, saved login, settings and per-band calibration preserved.")


def check_executables():
    # Both plugins and both codecs are built for the K4's x86-64 Linux ABI.
    # Inspect the headers without executing either factory program.
    for name in ("/usr/sbin/kui", "/usr/sbin/ksrv"):
        path = Path(name)
        if not path.is_file() or not os.access(path, os.X_OK):
            raise RuntimeError("Missing K4 executable: " + name)
        with path.open("rb") as file:
            header = file.read(64)
        if (len(header) < 64 or header[:7] != b"\x7fELF\x02\x01\x01" or
                struct.unpack_from("<HHI", header, 16) not in ((2, 62, 1), (3, 62, 1))):
            raise RuntimeError("Expected an x86-64 K4 executable: " + name + ". Nothing installed.")
    print("K4 executable architecture verified. No firmware release restriction.")


def change_ui(model, disabled, enable):
    # An explicit rescue operation on the inactive disk. A non-.conf suffix
    # removes only the shared Qt loader from the K4 service's startup.
    active = model.ROW_DROP
    source, dest = (disabled, active) if enable else (active, disabled)
    model.require(not model.exists(dest), "Requested UI state already set or destination occupied.")
    model.checked_text(source, model.ROW_CONFIG)
    if enable:
        model.ROW_DROP = disabled
        try:
            model.require(model.host(), "Custom Fn host is missing.")
        finally:
            model.ROW_DROP = active
    source.rename(dest)
    print("Custom Fn row " + ("enabled." if enable else "disabled. Stock Fn menu on next boot."))
    print("All app registrations, settings, saved login and logbook were preserved.")


def bundle():
    payload = {}
    with tarfile.open(str(STAGE / "payload.tar.gz"), "r:gz") as source:
        for member in source:
            if (member.name in payload or len(payload) >= 40 or not member.isfile()
                    or member.size > 8_000_000):
                raise RuntimeError("Unexpected program archive.")
            payload[member.name] = source.extractfile(member).read()
    return payload


def main():
    os.umask(0o022)
    if (not account._offline() or Path(__file__).resolve().parent != STAGE or
            sys.argv[1:] not in (["install"], ["uninstall"], ["disable-ui"], ["enable-ui"])):
        raise RuntimeError("Use Install-K4-FT8 from the SystemRescue USB.")
    install = sys.argv[1] == "install"
    if install:
        check_executables()
        if not any(Path(base, "ksrv.service").is_file() for base in
                   ("/lib/systemd/system", "/usr/lib/systemd/system")):
            raise RuntimeError("Missing K4 system service.")
        for program in ("systemd-run", "systemctl", "findmnt", "passwd"):
            if not shutil.which(program):
                raise RuntimeError("Missing K4 program: " + program)
    payload = bundle()
    for name, data in payload.items():
        if name.endswith(".py"):
            compile(data, name, "exec")
    with tempfile.TemporaryDirectory(dir=str(STAGE)) as temp:
        # Only the manifest-checked layout module is staged, never extracted
        # using a path from the archive.
        Path(temp, "layout.py").write_bytes(payload["layout.py"])
        sys.path.insert(0, temp)
        import layout as model
        disabled = model.ROW_DROP.with_suffix(".conf.disabled")
        if sys.argv[1] in ("disable-ui", "enable-ui"):
            change_ui(model, disabled, sys.argv[1] == "enable-ui")
            return
        if model.exists(disabled):
            model.require(not model.exists(model.ROW_DROP), "Conflicting Fn startup entries.")
            model.require(not install or model.exists(model.APP),
                          "Custom Fn row disabled. Use --enable-ui to restore it.")
            # An update or removal must never re-enable a bypassed display.
            model.ROW_DROP = disabled
        if install:
            def verify_boot():
                for path in model.LINKS:
                    subprocess.run(["systemctl", "--root=/", "is-enabled", path.name], check=True)
            if model.exists(model.APP):
                update(model, payload, verify_boot)
                if model.ROW_DROP == disabled:
                    print("The custom Fn row remains disabled. Use --enable-ui to restore it.")
            else:
                model.install(payload, account.ensure_account, verify_boot)
        elif model.exists(model.APP):
            identity = account.lookup_account()
            model.require(identity is not None, "Missing restricted account.")
            model.check_install()
            model.erase(identity.pw_uid, model.state(identity.pw_uid), not model.shared())
            print("FT8/FT4 removed. The shared k4user account was preserved.")
        elif model.host() and not model.shared() and not model.exists(model.REG):
            model.erase_row()
            print("Empty custom Fn row removed.")
        else:
            print("No installed FT8/FT4 package. Other apps were left in place.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError, tarfile.TarError, subprocess.SubprocessError) as error:
        sys.exit("K4 FT8/FT4 installer stopped: " + str(error))
