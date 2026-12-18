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

# SHA-256 of each released app's managed.sha256, oldest first. Installer-only
# releases reuse the same entry. These identify our programs, never K4 firmware.
BUILDS = (
    "79b725df7f70f9499cf653c9b61841da6e261c81e208adefc855008398f86492",  # 0.1.0
    "7abf89045590580f7901e309b3ed62480fd7ac64e1c22a9113887d61fd06ad01",  # 0.1.1 / 0.1.2
    "f61c3233ae50973dc7a2c1a520babc2207a989b1cac35dc0335ea31852376cd0",  # Pre-release offline clock fix
    "81b1435717eb8419fb3abb9c86c03ebe96cecaa7e825307313538456b4cd706b",  # 0.1.3
    "ad488250d2faccab09538603cc815c70fb2df7e3602a34431c40b375d5ae1ca8",  # On-radio ribbon preview
    "d7f8572381d165d003faf713adf77901644e414f645eb2400c48f7e1cc85fc41",  # 0.1.4
    "18fb8f208b53a2b1e25ec15622299b06ddf7ea5a86b0932de18e15df74b70397",  # 0.1.5
    "9e7a99b778afb300678884f5306754161a21919336cf300c6cff53324c07fc67",  # 0.1.6
)
LEGACY = BUILDS[:3]


def legacy_install(model):
    """Only known programs from before the USB updater may omit updates.py."""
    if model.exists(model.APP / "updates.py"):
        return False
    mark = model.APP / model.MARK
    model.parent(mark)
    model.trusted(mark)
    model.require(model.sha(mark.read_bytes()) in LEGACY, "Unrecognized legacy installation.")
    return True


def update(model, payload, verify_boot):
    model.require(set(payload) == model.FILES | {"libk4fnrow.so"}, "Invalid program inventory.")
    identity = account.lookup_account()
    model.require(identity is not None, "Missing restricted account. Update stopped.")
    app = model.APP
    model.require(not os.path.ismount(app), "Unexpected mount at the program directory.")

    def verify(legacy=False):
        model.check_install(legacy=legacy)
        verify_boot()
        model.require(model.exists(model.DATA) and model.exists(model.PANEL / "uninstall.pending"),
                      "Incomplete FT8/FT4 data directories. Update stopped.")
        return model.state(identity.pw_uid)  # Metadata only, including any SQLite sidecars.

    before = verify(legacy_install(model))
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
        model.stage_program(stage, payload, desired)
        # Never let an interruption remove the only backup. After exchange the
        # old directory stays at 'stage' until the new installation checks out.
        cleanup = False
        try:
            model.exchange(app, stage)
        except (OSError, RuntimeError):
            cleanup = True
            raise
        try:
            model.sync_dir(app.parent)
            model.checked_text(app / model.MARK, desired)
            model.require(verify() == before, "FT8/FT4 data changed during update.")
        except BaseException:
            try:
                model.exchange(app, stage)
                model.sync_dir(app.parent)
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
            model.sync_dir(app.parent)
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


def remove(model, uninstall):
    if not model.exists(model.APP):
        if model.host() and not model.exists(model.REG) and not uninstall.fn_consumers(model.REG):
            model.erase_row()
            print("Empty custom Fn row removed.")
        else:
            print("No installed FT8/FT4 package. Other apps were left in place.")
        return

    identity = account.lookup_account()
    model.require(identity is not None, "Missing restricted account.")
    legacy = legacy_install(model)
    model.check_install(legacy=legacy)
    uid, gid = identity.pw_uid, identity.pw_gid
    data = model.state(uid)
    consumers = uninstall.fn_consumers(model.REG)
    remove_user = False
    if consumers:
        print("Other apps use the custom Fn row: " + ", ".join(uninstall.fn_app_names(consumers)))
        print("Uninstall FT8/FT4 and its private data, removing only its button from the Fn row?")
        print("The shared Fn row, other apps and the k4user account will stay installed.")
        try:
            answer = input("Type REMOVE FT8 ONLY to continue, or press Enter to cancel: ")
        except EOFError:
            answer = ""
        model.require(answer == "REMOVE FT8 ONLY", "Uninstall cancelled.")
    else:
        reason = uninstall.account_removal_reason(model.REG, uid, gid, offline=True)
        if reason:
            print("Keeping k4user. " + reason)
        else:
            try:
                answer = input("Also remove the unused k4user account and its private group? [y/N] ").strip().lower()
            except EOFError:
                raise RuntimeError("Uninstall cancelled.")
            model.require(answer in ("", "n", "no", "y", "yes"), "Uninstall cancelled.")
            remove_user = answer in ("y", "yes")
    model.require(uninstall.fn_consumers(model.REG) == consumers,
                  "Custom Fn apps changed. Run the uninstaller again.")
    if remove_user:
        reason = uninstall.account_removal_reason(model.REG, uid, gid, offline=True, full=True)
        model.require(not reason, "Account removal is no longer available. " + reason)
    model.require(model.state(uid) == data, "FT8/FT4 data changed. Run the uninstaller again.")
    model.erase(uid, data, not consumers, legacy=legacy)
    print("FT8/FT4 removed.")
    if remove_user:
        reason = uninstall.remove_account(model.REG, uid, gid, offline=True)
        print(reason or "The unused k4user account and its private group were removed.")
    else:
        print("The shared k4user account was preserved.")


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
        # Stage only named modules from the verified USB payload.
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
        else:
            Path(temp, "uninstall.py").write_bytes(payload["uninstall.py"])
            import uninstall
            remove(model, uninstall)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError, tarfile.TarError, subprocess.SubprocessError) as error:
        sys.exit("K4 FT8/FT4 installer stopped: " + str(error))
