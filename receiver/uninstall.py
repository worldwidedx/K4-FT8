"""Operator-confirmed removal of this FT8/FT4 trial, separate from routine rollback.

The controller accepts confirmations on a private local socket. A transient
service outlives both app services and the display processes. Only its last
phase can remove the app's own logbook and saved login.
"""
import asyncio
import contextlib
import fcntl
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import stat
import subprocess
import sys
import time


ROOT = Path("/run/k4-ft8-test")
DATA = Path("/var/local/k4-ft8")
PENDING = "uninstall.pending"
PROGRAM = {
    "trial.py", "stream.py", "live_tx.py", "credentials.py", "shared_audio.py", "uninstall.py",
    "logbook.py", "usb_export.py", "stationdata.py", "stationupdates.py", "locations.py",
    "k4-ft8-decode", "k4-ft8-encode", "ALLCALL7.TXT", "grid.dat", "cty.dat",
    "plugins/generic/libk4ft8.so", "libk4fnrow.so",
}
DIRS = ("plugins", "plugins/generic")
SOCKETS = {"receiver.sock", "audio.sock", "log.sock", "auth.sock", "tx.sock", "stock.sock"}
GENERATED = {
    "auth", "ALLCALL7.current.txt", "practice-settings.json", "digital-mode.json",
    "live-calibration-attempts.json", "live-calibrations.json", "live-tx-history.json",
    "live-audio-transition.json", "live-rx-ready.json", "receiver.log", "transmitter.log",
}
DISK = {"remote-auth", "logbook.sqlite", "logbook.sqlite-journal", "logbook.sqlite-wal",
        "logbook.sqlite-shm"}
BUSY = ("practice-tx.lock", "live-ptt-owner.json", "practice-settings.json.lock")
WAIT = "Disable TX on both displays and finish tuning or calibration first."
CHANGED = "FT8/FT4 data or installed Fn apps changed. Check again before confirming removal."
UNSAFE = "Unexpected files or permissions. Removal blocked to protect your data."


class Unavailable(Exception):
    pass


def check(ok, message=UNSAFE):
    if not ok:
        raise Unavailable(message)


def fn_consumers(registration):
    """Snapshot other Fn entries and installed plug-ins, including staged apps."""
    row = registration.parent.parent
    try:
        entries = list(registration.parent.iterdir())
    except FileNotFoundError:
        if os.path.lexists(row):
            raise
        entries = []  # The optional empty row was removed with FT8.
    consumers = {"entry:" + entry.name for entry in entries
                 if entry != registration}
    # Winlink, for example, installs its library before publishing 20-pat.app.
    for app in row.parent.glob("k4-*"):
        if app == row or app.name == "k4-ft8":
            continue
        if any((app / "plugins/generic").glob("libk4*.so")):
            consumers.add("app:" + app.name)
    return tuple(sorted(consumers))


def fn_app_names(consumers):
    names = set()
    for consumer in consumers:
        if consumer in ("entry:20-pat.app", "app:k4-pat"):
            names.add("Winlink")
            continue
        match = re.fullmatch(r"(?:entry:[0-9]{2}-([a-z0-9-]{1,48})\.app|app:k4-([a-z0-9-]{1,48}))", consumer)
        names.add((match.group(1) or match.group(2)) if match else "another custom app")
    return sorted(names)


def _account_identity(uid, gid):
    user = pwd.getpwnam("k4user")
    group = grp.getgrnam("k4user")
    if (uid <= 0 or gid <= 0 or user.pw_name != "k4user" or group.gr_name != "k4user"
            or (user.pw_uid, user.pw_gid) != (uid, gid) or group.gr_gid != gid
            or user.pw_shell not in ("/bin/false", "/usr/bin/false", "/sbin/nologin", "/usr/sbin/nologin")
            or user.pw_dir != "/nonexistent"):
        return "k4user has a shared home or a different account configuration."
    if (group.gr_mem or set(os.getgrouplist("k4user", gid)) != {gid}
            or any(p.pw_name != "k4user" and (p.pw_uid == uid or p.pw_gid == gid) for p in pwd.getpwall())
            or any(g.gr_name != "k4user" and g.gr_gid == gid for g in grp.getgrall())):
        return "Another user or group shares the k4user identity."
    status = subprocess.run(["/usr/bin/passwd", "-S", "k4user"], env=dict(os.environ, LC_ALL="C"),
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=5)
    if status.stdout.split()[:2] not in ([b"k4user", b"L"], [b"k4user", b"LK"]):
        return "The k4user account is not locked."
    return ""


def _account_configs(root):
    for file in ("etc/crontab", "etc/fstab"):
        yield root / file
    units = root / "etc/systemd/system"
    ours = set()
    for name in ("k4-ft8-rx.service", "k4-ft8-tx.service", "k4-ft8-usb.socket"):
        ours.add(units / name)
        wants = "sockets.target.wants" if name.endswith(".socket") else "multi-user.target.wants"
        ours.add(units / wants / name)
    def failed(error):
        raise error
    visited = set()
    for base in ("etc/systemd", "run/systemd/system", "usr/local/lib/systemd/system",
                 "lib/systemd/system", "usr/lib/systemd/system", "usr/lib/systemd/user",
                 "etc/cron.d", "etc/cron.daily", "etc/cron.weekly", "etc/cron.monthly", "etc/cron.hourly",
                 "etc/init.d", "etc/udev/rules.d", "etc/tmpfiles.d", "usr/lib/tmpfiles.d",
                 "etc/sudoers.d", "etc/default"):
        folder = root / base
        if not folder.exists() or folder.resolve() in visited:
            continue
        visited.add(folder.resolve())
        for directory, _, files in os.walk(folder, onerror=failed):
            for name in files:
                file = Path(directory, name)
                if file not in ours:
                    yield file


def _unit_uses_account(root, uid, gid):
    user = str(uid).encode()
    group = str(gid).encode()
    numeric = {b"User": user, b"SocketUser": user, b"Group": group, b"SocketGroup": group,
               b"SupplementaryGroups": group}
    reference = re.compile(rb"(?<![\w-])(?:k4user|uid=" + user + rb"|gid=" + group + rb")(?![\w-])")
    for file in _account_configs(root):
        if not file.is_file():  # Includes units explicitly masked with /dev/null.
            continue
        if file.stat().st_size > 2 * 1024 * 1024:
            raise ValueError("Unrecognized system configuration file")
        for line in file.read_bytes().replace(b"\\\n", b" ").splitlines():
            line = line.strip()
            if not line or line[:1] in (b"#", b";"):
                continue
            if reference.search(line):
                return True
            key, _, value = line.partition(b"=")
            if numeric.get(key.strip()) in value.replace(b'"', b"").replace(b"'", b"").split():
                return True
    return False


def _process_uses_account(proc, uid, gid, after_uninstall):
    for child in proc.iterdir():
        if not child.name.isdecimal():
            continue
        try:
            fields = dict(line.split(":", 1) for line in (child / "status").read_text().splitlines() if ":" in line)
            if (str(uid) not in fields["Uid"].split() and str(gid) not in fields["Gid"].split()
                    and str(gid) not in fields["Groups"].split()):
                continue
            if not after_uninstall:
                # Cgroup membership also covers the codecs spawned by the services.
                paths = [s.split(":", 2)[2] for s in (child / "cgroup").read_text().splitlines()]
                if any(p in ("/system.slice/k4-ft8-rx.service", "/system.slice/k4-ft8-tx.service") for p in paths):
                    continue
            return True
        except (FileNotFoundError, ProcessLookupError):
            continue  # The process exited between enumeration and inspection.
    return False


def _owns_other_files(root, uid, gid, after_uninstall, offline):
    # Use native find to scan ownership on the K4's internal filesystem.
    # Include the volatile directories on a running K4, never the rescue OS.
    starts = [root]
    for name in ("var", "var/local", "opt", "etc", "usr", "home", "tmp", "run"):
        path = root / name
        if path.exists() and path.stat().st_dev != path.parent.stat().st_dev and not (offline and name == "run"):
            starts.append(path)
    prune = ["proc", "sys", "dev", "mnt", "media"]
    if offline:
        prune.append("run")
    if not after_uninstall:
        prune.extend(("var/local/k4-ft8", "var/local/k4-ft8-panel", "run/k4-ft8-test", "run/k4-ft8-usb.sock"))
    expression = []
    for name in prune:
        if expression:
            expression.append("-o")
        expression.extend(("-path", str(root / name)))
    result = subprocess.run(["/usr/bin/find", *map(str, starts), "-xdev", "(", *expression, ")", "-prune", "-o",
                             "(", "-uid", str(uid), "-o", "-gid", str(gid), ")", "-print", "-quit"],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=30)
    return bool(result.stdout)


def _removal_reason(registration, uid, gid, offline, full, after_uninstall):
    # Resolve all target paths from the verified installation's registration.
    root = registration.parents[3]
    consumers = fn_consumers(registration)
    units = root / "etc/systemd/system"
    if (consumers or os.path.lexists(root / "opt/k4-pat") or os.path.lexists(root / "var/local/k4-pat")
            or any(units.glob("run-k4pat*.*"))):
        apps = ", ".join(fn_app_names(consumers)) or "Winlink"
        return "Keep k4user for " + apps + "."
    if (any(units.glob("run-k4mapperusb.*")) or
            any(os.path.lexists(root / p) for p in ("opt/k4-user-mapper", "var/lib/systemd/linger/k4user",
                                                    "var/spool/cron/crontabs/k4user"))):
        return "A mapper installation, user service or scheduled task uses k4user."
    if os.path.lexists(root / "nonexistent"):
        return "The k4user home directory exists."
    reason = _account_identity(uid, gid)
    if reason:
        return reason
    for name in ("userdel", "groupdel"):
        path = root / "usr/sbin" / name
        mode = path.stat()
        if (not stat.S_ISREG(mode.st_mode) or mode.st_uid != 0 or mode.st_mode & 0o022
                or not os.access(path, os.X_OK)):
            return "The tools for removing the account are unavailable."
    if not full:
        return ""
    if _unit_uses_account(root, uid, gid):
        return "Another service uses k4user or its group."
    if not offline and _process_uses_account(root / "proc", uid, gid, after_uninstall):
        return "Another process uses k4user or its group."
    if _owns_other_files(root, uid, gid, after_uninstall, offline):
        return "Other files belong to k4user or its group."
    return ""


def account_removal_reason(registration, uid, gid, *, full=False, offline=False):
    """Empty only when this locked identity can be offered for removal."""
    try:
        return _removal_reason(registration, uid, gid, offline, full, False)
    except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError):
        return "Could not verify exclusive use of k4user."


def remove_account(registration, uid, gid, *, offline=False):
    """Called only after FT8 is uninstalled and the operator opted in."""
    try:
        reason = _removal_reason(registration, uid, gid, offline, True, True)
        if not reason:
            # A new package or replacement account could appear during the disk scan.
            reason = _removal_reason(registration, uid, gid, offline, False, True)
        if reason:
            return reason
        tools = registration.parents[3] / "usr/sbin"
        subprocess.run([str(tools / "userdel"), "k4user"], stdin=subprocess.DEVNULL, check=True, timeout=10)
        try:
            pwd.getpwnam("k4user")
        except KeyError:
            pass
        else:
            return "The k4user account is still present."
        # Debian usually removes the private group as part of userdel.
        try:
            group = grp.getgrnam("k4user")
        except KeyError:
            return ""
        if (group.gr_gid != gid or group.gr_mem or
                any(p.pw_name == "k4user" or p.pw_gid == gid for p in pwd.getpwall())):
            return "k4user removed. The shared group was kept."
        subprocess.run([str(tools / "groupdel"), "k4user"], stdin=subprocess.DEVNULL, check=True, timeout=10)
        return ""
    except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError):
        return "Could not verify k4user account removal."


@contextlib.contextmanager
def lease(root, exclusive=False):
    """Coordinate both services without creating a lock file or touching USB."""
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise Unavailable("Logbook or station data busy. Try again when finished.") from error
        from stream import removing
        check(not removing(root), "FT8/FT4 removal is in progress.")
        yield
    finally:
        os.close(fd)


def identity(meta):
    return (meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns)


def folder(path):
    meta = path.lstat()
    check(path.resolve() == path and stat.S_ISDIR(meta.st_mode) and meta.st_uid == os.geteuid()
          and not meta.st_mode & 0o077)
    return meta


def ordinary(meta, device, kind=stat.S_ISREG):
    check(meta.st_uid == os.geteuid() and meta.st_dev == device and meta.st_nlink == 1
          and kind(meta.st_mode) and not meta.st_mode & 0o022)


def disk_snapshot():
    # No contents, credentials or QSO records are read. A confirmation covers
    # only the files that existed when the warning was shown.
    if not os.path.lexists(DATA):
        return {}
    parent = folder(DATA)
    check(os.access(DATA, os.W_OK) and os.access(DATA.parent, os.W_OK),
          "FT8/FT4 storage is read-only. No files removed.")
    result = {"": identity(parent)}
    for item in DATA.iterdir():
        check(item.name in DISK or re.fullmatch(r"\.remote-auth-[a-f0-9]{20}", item.name))
        meta = item.lstat()
        ordinary(meta, parent.st_dev)
        check(not meta.st_mode & 0o077)
        result[item.name] = identity(meta)
    return result


def inventory():
    base = folder(ROOT)
    check(not any(os.path.lexists(ROOT / name) for name in BUSY), WAIT)
    # No file in either app directory may be a mount, including a bind mount.
    for line in Path("/proc/self/mountinfo").read_text(errors="replace").splitlines():
        target = Path(line.split()[4])
        check(all(target != p and p not in target.parents for p in (ROOT, DATA)))
    result = {}
    for sub in ("",) + DIRS:
        parent = ROOT / sub
        for item in parent.iterdir():
            name = str(item.relative_to(ROOT))
            meta = item.lstat()
            if name in DIRS:
                check(stat.S_ISDIR(meta.st_mode) and meta.st_dev == base.st_dev and
                      meta.st_uid == os.geteuid() and not meta.st_mode & 0o022)
                continue
            check(name in PROGRAM or name in GENERATED or name in SOCKETS
                  or name in ("SHA256SUMS", PENDING))
            ordinary(meta, base.st_dev, stat.S_ISSOCK if name in SOCKETS else stat.S_ISREG)
            result[name] = identity(meta)
    check(PROGRAM | {"SHA256SUMS"} <= result.keys())
    # Compute the expected manifest from fixed names, never consume a path
    # supplied by an archive or the display as a deletion target.
    manifest = (ROOT / "SHA256SUMS").read_text().splitlines()
    expected = {hashlib.sha256((ROOT / name).read_bytes()).hexdigest() + "  " + name for name in PROGRAM}
    check(len(manifest) == len(expected) and set(manifest) == expected)
    return result


def unit_files(app):
    return ((app.DROP, app.OVERRIDE), (app.UNIT, app.SERVICE), (app.TX_UNIT, app.TX_SERVICE))


def verify_unit(path, content):
    info = path.lstat()
    ordinary(info, path.parent.stat().st_dev)
    check(path.resolve() == path and path.read_text() == content)


class Row:
    """The optional, independent Fn tray has no app data or service."""
    def __init__(self, app):
        self.root = ROOT.with_name("k4-fn-row")
        self.plugin = self.root / "plugins/generic/libk4fnrow.so"
        self.drop = app.DROP.with_name("90-k4-fn-row.conf")
        self.override = ('[Service]\nEnvironment="QT_PLUGIN_PATH=' + str(self.root / "plugins") +
                         '"\nEnvironment="QT_QPA_GENERIC_PLUGINS=k4fnrow"\n')

    def check_free(self):
        check(not os.path.lexists(self.root) and not os.path.lexists(self.drop),
              "A separate custom Fn row is already installed. Nothing was removed.")

    def stage(self, undo):
        # Only the two newly created files are candidates for rollback.
        self.check_free()
        for path in (self.root, self.root / "plugins", self.plugin.parent):
            path.mkdir(mode=0o700)
            undo.callback(path.rmdir)
        for path, data in ((self.plugin, (ROOT / "libk4fnrow.so").read_bytes()),
                           (self.drop, self.override.encode())):
            with path.open("xb") as handle:
                undo.callback(path.unlink)
                handle.write(data)
            path.chmod(0o600)
            check(path.read_bytes() == data)

    def verify(self, panels, keep):
        if keep:
            verify_unit(self.drop, self.override)
            expected = self.plugin.stat().st_ino
        for pid, _ in panels.values():
            for _ in range(50):
                maps = Path("/proc", pid, "maps").read_text()
                found = [line.split() for line in maps.splitlines() if str(self.plugin) in line]
                if not keep or found:
                    break
                time.sleep(.1)
            check(bool(found) == keep, "Custom Fn row did not match the selection.")
            if keep:
                check(all(int(parts[4]) == expected and parts[-1] == str(self.plugin) for parts in found))


def fingerprint(files, disk):
    tracked = {n: files.get(n) for n in PROGRAM | {"SHA256SUMS", "practice-settings.json", "auth"}}
    return hashlib.sha256(json.dumps([tracked, disk], sort_keys=True).encode()).hexdigest()


def preflight(app):
    check(ROOT == app.ROOT)
    # check_runtime verifies root ownership and tmpfs. inventory also
    # requires that this process owns the same directory.
    app.check_runtime()
    Row(app).check_free()
    for path, content in unit_files(app):
        verify_unit(path, content)
    check(app.command("systemctl", "show", "ksrv.service", "-p", "DropInPaths", "--value")
          == str(app.DROP), "Another K4 display extension is present. Removal blocked.")
    panels = app.displays()
    check(set(panels) == {"LCD", "HDMI"} and all(loaded for _, loaded in panels.values()),
          "Both FT8/FT4 displays must be running.")
    try:
        app.ensure_receive()
    except (OSError, RuntimeError) as error:
        raise Unavailable("Wait for the K4 to return to receive, then try again.") from error
    return fingerprint(inventory(), disk_snapshot())


def launch():
    # Keep all arguments fixed. In particular, neither the token nor any file
    # name provided by an operator is used on a command line.
    subprocess.run(["/usr/bin/systemd-run", "--quiet", "--collect", "--property=Type=exec",
                    "--unit=k4-ft8-uninstall.service", "/usr/bin/python3", "-B",
                    str(ROOT / "uninstall.py"), "--confirmed"],
                   check=True, timeout=6, stdin=subprocess.DEVNULL)


async def confirm(root, busy, precheck, start, reader, writer):
    async def receive(seconds):
        line = await asyncio.wait_for(reader.readline(), seconds)
        if not line:
            raise EOFError
        check(line.endswith(b"\n"), "Invalid confirmation.")
        return json.loads(line.decode("ascii"))

    async def reply(**payload):
        writer.write(json.dumps(payload).encode("ascii") + b"\n")
        await writer.drain()

    pending = root / PENDING
    loop = asyncio.get_running_loop()
    try:
        check(await receive(5) == {"op": "prepare"}, "Open the confirmation page first.")
        check(not busy(), WAIT)
        before = await loop.run_in_executor(None, precheck)
        token = secrets.token_hex(24)
        await reply(ok=True, token=token)
        request = await receive(120)
        check(isinstance(request, dict) and set(request) == {"op", "token", "remove_row"}
              and request["op"] == "restore" and request["token"] == token
              and type(request["remove_row"]) is bool, "Choose whether to keep the custom Fn row.")
        choice = "remove" if request["remove_row"] else "keep"
        check(not busy(), WAIT)
        # The RX service holds a shared lease through a database write, callsign
        # update or export. Only one screen can enter this section.
        with lease(root, exclusive=True):
            check(await loop.run_in_executor(None, precheck) == before, CHANGED)
            # No await between checking the live owner and freezing new requests.
            check(not busy(), WAIT)
            fd = os.open(pending, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "w", encoding="ascii") as mark:
                    mark.write(before + " " + choice)
                check(not any(os.path.lexists(root / n) for n in BUSY), WAIT)
                await loop.run_in_executor(None, start)
            except Exception:
                with contextlib.suppress(FileNotFoundError):
                    pending.unlink()
                raise
        await reply(ok=True)
    except EOFError:
        pass  # Cancel, Back or a display that was closed before confirmation.
    except asyncio.TimeoutError:
        await reply(ok=False, text="Confirmation expired. Reopen this page.")
    except Unavailable as error:
        await reply(ok=False, text=str(error))
    except (ValueError, RecursionError, RuntimeError, OSError, subprocess.SubprocessError):
        await reply(ok=False, text="Could not start removal. Check that FT8/FT4 is idle and try again.")


@contextlib.asynccontextmanager
async def serve(root, busy):
    if Path(__file__).parent == Path("/opt/k4-ft8"):
        # In the installed edition a root-only systemd socket serves KUI.
        yield
        return
    path = root / "stock.sock"

    def prepare():
        check(root == ROOT, "Removal is available only on the K4.")
        import trial
        return preflight(trial)

    async def client(reader, writer):
        try:
            await confirm(root, busy, prepare, launch, reader, writer)
        except OSError:
            pass
        finally:
            writer.close()

    if os.path.lexists(path):
        ordinary(path.lstat(), root.stat().st_dev, stat.S_ISSOCK)
        path.unlink()
    server = await asyncio.start_unix_server(client, str(path), limit=512, start_serving=False)
    owned = path.lstat()
    try:
        path.chmod(0o600)
        async with server:
            await server.start_serving()
            yield
    finally:
        with contextlib.suppress(FileNotFoundError):
            if os.path.samestat(owned, path.lstat()):
                path.unlink()


def unlink_checked(path, expected):
    check(identity(path.lstat()) == expected, CHANGED)
    path.unlink()


def remove_disk(snapshot):
    check(snapshot == disk_snapshot(), CHANGED)
    if not snapshot:
        return
    fd = os.open(DATA, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        check(identity(os.fstat(fd)) == snapshot[""], CHANGED)
        for name in sorted(snapshot):
            if name:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                check(identity(info) == snapshot[name], CHANGED)
                os.unlink(name, dir_fd=fd)
        os.fsync(fd)
    finally:
        os.close(fd)
    DATA.rmdir()


def restore(app):
    """Run in a separate transient unit, never inside a service it stops."""
    pending = ROOT / PENDING
    mark = pending.lstat()
    ordinary(mark, ROOT.stat().st_dev)
    check(mark.st_size in (69, 71) and not mark.st_mode & 0o077)
    request = pending.read_text()
    check(re.fullmatch(r"[0-9a-f]{64} (keep|remove)", request))
    approved, choice = request.split()
    row = Row(app)
    undo = contextlib.ExitStack()
    stopped = detached = False
    try:
        check(preflight(app) == approved, CHANGED)
        stopped = True
        app.stop_transmitter()
        app.command("systemctl", "stop", app.UNIT.name)
        for unit in (app.UNIT, app.TX_UNIT):
            check(app.command("systemctl", "show", unit.name, "-p", "ActiveState", "--value")
                  == "inactive", "FT8/FT4 services are still running.")
        app.ensure_receive()
        verify_unit(app.DROP, app.OVERRIDE)
        if choice == "keep":
            row.stage(undo)
        app.DROP.unlink()
        detached = True
        app.command("systemctl", "daemon-reload")
        app.restart_ui(False)
        panels = app.displays()
        check(set(panels) == {"LCD", "HDMI"} and not any(loaded for _, loaded in panels.values()),
              "FT8/FT4 could not be detached from both displays.")
        row.verify(panels, choice == "keep")
        app.ensure_receive()
        files, disk = inventory(), disk_snapshot()
        check(fingerprint(files, disk) == approved and files[PENDING] == identity(mark), CHANGED)
        for unit, content in unit_files(app)[1:]:
            verify_unit(unit, content)
    except Exception:
        # Before this point there were no data deletions. Put the original
        # override and services back if validation or the display restart failed.
        with contextlib.suppress(FileNotFoundError):
            unlink_checked(pending, identity(mark))
        undo.close()
        if detached:
            app.own_file(app.DROP, app.OVERRIDE)
            app.command("systemctl", "daemon-reload")
        if stopped:
            app.command("systemctl", "start", app.TX_UNIT.name, app.UNIT.name)
            app.wait_services()
            panels = app.displays()
            if detached and (set(panels) != {"LCD", "HDMI"} or
                             not all(loaded for _, loaded in panels.values())):
                app.restart_ui(True)
        raise

    # Requested displays verified. No recursive deletion, no client paths, no
    # traversal of removable media, and no changes to any stock credentials.
    for unit, content in unit_files(app)[1:]:
        verify_unit(unit, content)
        unit.unlink()
    if not any(app.DROP.parent.iterdir()):
        app.DROP.parent.rmdir()
    app.command("systemctl", "daemon-reload")
    for name, expected in files.items():
        unlink_checked(ROOT / name, expected)
    for name in reversed(DIRS):
        (ROOT / name).rmdir()
    ROOT.rmdir()
    remove_disk(disk)


if __name__ == "__main__":
    if sys.argv[1:] != ["--confirmed"] or Path(__file__).resolve() != ROOT / "uninstall.py":
        sys.exit("Use the confirmation page in FT8/FT4 Setup.")
    import trial
    # Allow the controller to acknowledge the touch before stopping it.
    time.sleep(.8)
    restore(trial)
