"""Install only on the selected, inactive K4 root from SystemRescue."""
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
            model.require(not install, "Custom Fn row disabled. Use --enable-ui to restore it.")
            # Offline removal must still work without loading a broken display.
            model.ROW_DROP = disabled
        if install:
            def verify_boot():
                for path in model.LINKS:
                    subprocess.run(["systemctl", "--root=/", "is-enabled", path.name], check=True)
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
