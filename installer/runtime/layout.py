"""Managed paths shared by the offline installer and the installed uninstall service."""
import contextlib
import ctypes
import hashlib
import os
from pathlib import Path
import re
import stat

APP = Path("/opt/k4-ft8")
ROW = Path("/opt/k4-fn-row")
PLUG = "plugins/generic/libk4ft8.so"
HOST = "plugins/generic/libk4fnrow.so"
ROW_MARKER = ".k4-fn-api-v1"
REG = ROW / "apps.d/10-ft8.app"
ENTRY = "/opt/k4-ft8/plugins/generic/libk4ft8.so k4ft8\n"
UNITS = Path("/etc/systemd/system")
DROP = UNITS / "ksrv.service.d/90-k4-ft8.conf"
ROW_DROP = DROP.with_name("90-k4-fn-row.conf")
DATA = Path("/var/local/k4-ft8")
PANEL = Path("/var/local/k4-ft8-panel")
RUN = Path("/run/k4-ft8-test")
PENDING = Path("/run/k4-ft8-removing")
MARK = "managed.sha256"
FILES = {
    PLUG, "k4-ft8-encode", "k4-ft8-decode", "live_tx.py", "stream.py", "trial.py", "credentials.py",
    "logbook.py", "shared_audio.py", "stationdata.py", "stationupdates.py", "locations.py",
    "ALLCALL7.TXT", "grid.dat", "cty.dat", "usb_bridge.py", "usb_export.py", "uninstall.py",
    "admin.py", "layout.py", "updates.py",
}
STATE = {"remote-auth", "logbook.sqlite", "logbook.sqlite-shm", "logbook.sqlite-journal",
         "logbook.sqlite-wal", "ALLCALL7.current.txt", "live-calibrations.json", "digital-mode.json"}
SETTINGS = {"practice-settings.json"}
ROW_CONFIG = """# K4 custom Fn row API 1
[Service]
Environment="QT_PLUGIN_PATH=/opt/k4-fn-row/plugins"
Environment="QT_QPA_GENERIC_PLUGINS=k4fnrow"
"""
UI_CONFIG = """# K4 FT8/FT4 application
[Service]
Environment="K4_FT8_PRACTICE_SETTINGS=/var/local/k4-ft8-panel/practice-settings.json"
Environment="K4_FT8_STOCK_SOCKET=/run/k4-ft8-uninstall.sock"
"""
COMMON = """User=k4user
Group=k4user
WorkingDirectory=/opt/k4-ft8
Environment=HOME=/run/k4-ft8-test TMPDIR=/run/k4-ft8-test
UMask=0077
NoNewPrivileges=yes
CapabilityBoundingSet=
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ReadWritePaths=/var/local/k4-ft8 /run/k4-ft8-test
Restart=on-failure
RestartSec=3
LimitCORE=0
[Install]
WantedBy=multi-user.target
"""
TX = """[Unit]
Description=K4 FT8/FT4 shared audio controller
[Service]
Type=notify
RuntimeDirectory=k4-ft8-test
RuntimeDirectoryMode=0700
RuntimeDirectoryPreserve=restart
WatchdogSec=3s
WatchdogSignal=SIGKILL
TimeoutStopSec=5s
ExecStart=/usr/bin/python3 -E -s -B /opt/k4-ft8/live_tx.py
ExecStopPost=/usr/bin/python3 -E -s -B /opt/k4-ft8/live_tx.py --recover
""" + COMMON
RX = """[Unit]
Description=K4 FT8/FT4 receiver and logbook
Requires=k4-ft8-tx.service
PartOf=k4-ft8-tx.service
After=k4-ft8-tx.service
[Service]
ExecStart=/usr/bin/python3 -E -s -B /opt/k4-ft8/stream.py --shared --decoder /opt/k4-ft8/k4-ft8-decode
""" + COMMON


def helpers(name, program, usb):
    stem = "k4-ft8-" + name
    group, mode, limit = ("k4user", "0660", 1) if usb else ("root", "0600", 2)
    return {
        UNITS / (stem + ".socket"): f"""[Unit]
Description=K4 FT8/FT4 {name} requests
[Socket]
ListenStream=/run/{stem}.sock
SocketMode={mode}
SocketUser=root
SocketGroup={group}
Accept=yes
MaxConnections={limit}
RemoveOnStop=yes
[Install]
WantedBy=sockets.target
""",
        UNITS / (stem + "@.service"): f"""[Unit]
Description=K4 FT8/FT4 {name} request
[Service]
Type=simple
ExecStart=/usr/bin/python3 -I -B /opt/k4-ft8/{program}.py
StandardInput=socket
StandardOutput=null
StandardError=null
NoNewPrivileges=yes
UMask=0077
LimitCORE=0
RuntimeMaxSec=180
""" + ("PrivateMounts=yes\nProtectHome=yes\n" if usb else "")
    }


CONFIG = {DROP: UI_CONFIG, UNITS / "k4-ft8-rx.service": RX, UNITS / "k4-ft8-tx.service": TX,
          **helpers("usb", "usb_bridge", True), **helpers("uninstall", "admin", False)}
LINKS = {UNITS / ("sockets.target.wants" if p.suffix == ".socket" else "multi-user.target.wants") / p.name:
         "../" + p.name for p in CONFIG if p.suffix in (".socket", ".service") and "@" not in p.name}


def require(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def exists(path):
    return os.path.lexists(str(path))


def trusted(path, directory=False):
    s = path.lstat()
    valid = stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode) and s.st_nlink == 1
    require(path.resolve() == path and s.st_uid == 0 and valid and not s.st_mode & 0o022,
            "Expected a root-controlled path: " + str(path))
    return s


def parent(path):
    for entry in reversed(path.parents):
        trusted(entry, True)


def make_dir(path, undo, mode=0o755):
    if not exists(path):
        parent(path)
        path.mkdir(mode=mode)
        undo.callback(path.rmdir)
        path.chmod(mode)
    trusted(path, True)


def put(path, data, undo, mode=0o644):
    parent(path)
    with path.open("xb") as f:
        undo.callback(path.unlink)
        f.write(data if isinstance(data, bytes) else data.encode("ascii"))
        f.flush()
        os.fchmod(f.fileno(), mode)
        os.fsync(f.fileno())


def sha(data):
    return hashlib.sha256(data).hexdigest()


def manifest(payload, legacy=False):
    files = FILES - {"updates.py"} if legacy else FILES
    return "".join(sha(payload[k]) + "  " + k + "\n" for k in sorted(files))


def checked_text(path, expected):
    parent(path)
    trusted(path)
    require(path.read_bytes() == expected.encode("ascii"), "Unexpected contents: " + str(path))


def exchange(left, right):
    """Atomically exchange two nonempty directories on the same Linux disk."""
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


def stage_program(stage, payload, expected):
    # Match the fresh install's permissions. mkdtemp alone excludes k4user.
    stage.chmod(0o755)
    with contextlib.ExitStack() as undo:
        for folder in (stage / "plugins", stage / "plugins/generic"):
            make_dir(folder, undo)
        for name in sorted(FILES):
            mode = 0o755 if name.startswith("k4-ft8-") else 0o644
            put(stage / name, payload[name], undo, mode)
        put(stage / MARK, expected, undo)
        checked_text(stage / MARK, expected)
        actual = manifest({k: (stage / k).read_bytes() for k in FILES})
        require(actual == expected, "Staged program verification failed.")
        for directory in (stage / "plugins/generic", stage / "plugins", stage, stage.parent):
            sync_dir(directory)
        undo.pop_all()


def host():
    if not exists(ROW) and not exists(ROW_DROP):
        return False
    parent(ROW)
    for p in (ROW, ROW / "plugins", ROW / "plugins/generic", ROW / "apps.d"):
        trusted(p, True)
    trusted(ROW / HOST)
    checked_text(ROW / ROW_MARKER, "api=1\nsha256=" + sha((ROW / HOST).read_bytes()) + "\n")
    checked_text(ROW_DROP, ROW_CONFIG)
    return True


def shared():
    # Even an unknown registration is reason to preserve the host.
    return any(p != REG for p in (ROW / "apps.d").iterdir())


def check_names(path, expected):
    require({p.name for p in path.iterdir()} == expected, "Unexpected files in " + str(path))


def check_row_only():
    require(not shared(), "Other apps still use the custom Fn row.")
    check_names(ROW, {"apps.d", "plugins", ROW_MARKER})
    check_names(ROW / "plugins", {"generic"})
    check_names(ROW / "plugins/generic", {Path(HOST).name})


def check_install(detached=False, legacy=False):
    files = FILES - {"updates.py"} if legacy else FILES
    trusted(APP, True)
    parent(APP)
    trusted(APP / "plugins", True)
    trusted(APP / "plugins/generic", True)
    check_names(APP, {p.split("/")[0] for p in files} | {MARK})
    check_names(APP / "plugins", {"generic"})
    check_names(APP / "plugins/generic", {Path(PLUG).name})
    for name in files:
        trusted(APP / name)
    checked_text(APP / MARK, manifest({k:(APP / k).read_bytes() for k in files}, legacy))
    for p, value in CONFIG.items():
        if not detached or p != DROP:
            checked_text(p, value)
    for link, target in LINKS.items():
        parent(link)
        require(link.is_symlink() and os.readlink(link) == target and link.lstat().st_uid == 0,
                "Unexpected boot link: " + str(link))
    if not detached:
        require(host(), "Missing shared Fn host.")
        checked_text(REG, ENTRY)


def private_files(path, allowed, uid, allow_trial=False):
    if not exists(path):
        return {}
    parent(path)
    st = path.lstat()
    permitted = {uid, 0} if allow_trial else {uid}
    mask = 0o027 if path == PANEL else 0o077
    require(path.resolve() == path and stat.S_ISDIR(st.st_mode) and st.st_uid in permitted
            and not st.st_mode & mask and not os.path.ismount(str(path)),
            "Unexpected app data directory: " + str(path))
    snapshot = {}
    for p in path.iterdir():
        s = p.lstat()
        if path == PANEL and p.name == "uninstall.pending":
            require(p.is_symlink() and os.readlink(p) == str(PENDING) and s.st_uid == 0,
                    "Invalid removal marker.")
            continue
        # Atomic writers may leave a private draft after a power interruption.
        # Admit only their exact naming conventions, never arbitrary tmp files.
        draft = (path == DATA and re.fullmatch(
            r"(?:\.remote-auth-[a-f0-9]{20}|\.k4-ft8-(?:json|allcall)-[a-z0-9_]{8})", p.name))
        panel_tmp = (path == PANEL and re.fullmatch(
            r"(?:practice-settings\.json\.[A-Za-z0-9]{6}|practice-settings\.json\.lock|practice-tx\.lock)", p.name))
        require((p.name in allowed or draft or panel_tmp) and stat.S_ISREG(s.st_mode) and s.st_dev == st.st_dev and
                s.st_nlink == 1 and s.st_uid in permitted and not s.st_mode & (0o022 if panel_tmp else mask),
                "Unexpected data or active operation in " + str(path))
        snapshot[p.name] = (s.st_dev, s.st_ino, s.st_ctime_ns, s.st_size)
    return snapshot


def state(uid):
    return (private_files(DATA, STATE, uid), private_files(PANEL, SETTINGS, 0))


def install(payload, get_account, verify_boot):
    require(set(payload) == FILES | {"libk4fnrow.so"}, "Invalid program inventory.")
    for path in (APP.parent, UNITS, DATA.parent):
        trusted(path, True)
        parent(path)
    reuse = host()
    if reuse:
        print("Reusing the installed custom Fn row (API 1).")
    if exists(APP):
        check_install()
        checked_text(APP / MARK, manifest(payload))
        account = get_account()
        state(account.pw_uid)
        verify_boot()
        print("FT8/FT4 already installed. Boot links and files verified.")
        return
    for path in list(CONFIG) + list(LINKS) + [REG, PANEL]:
        require(not exists(path), "Will not replace existing path: " + str(path))
    for path in (DROP.parent, *(p.parent for p in LINKS)):
        if exists(path):
            trusted(path, True)
    if exists(DROP.parent):
        for p in DROP.parent.glob("*.conf"):
            trusted(p)
            if p != ROW_DROP:
                require("QT_PLUGIN_PATH" not in p.read_text() and "QT_QPA_GENERIC_PLUGINS" not in p.read_text(),
                        "Different K4 UI extension detected. No changes made.")
    if reuse:
        require(len(list((ROW / "apps.d").glob("*.app"))) < 7, "Custom Fn row is full.")
    account = get_account()
    uid, gid = account.pw_uid, account.pw_gid
    files = private_files(DATA, STATE, uid, allow_trial=True)
    with contextlib.ExitStack() as undo:
        make_dir(DROP.parent, undo)
        for base in (APP,) if reuse else (APP, ROW):
            make_dir(base, undo)
            make_dir(base / "plugins", undo)
            make_dir(base / "plugins/generic", undo)
        for name in sorted(FILES):
            put(APP / name, payload[name], undo, 0o755 if name.startswith("k4-ft8-") else 0o644)
        put(APP / MARK, manifest(payload), undo)
        if not reuse:
            make_dir(ROW / "apps.d", undo)
            put(ROW / HOST, payload["libk4fnrow.so"], undo)
            put(ROW / ROW_MARKER, "api=1\nsha256=" + sha(payload["libk4fnrow.so"]) + "\n", undo)
            put(ROW_DROP, ROW_CONFIG, undo)
        make_dir(PANEL, undo, 0o750)
        os.chown(PANEL, 0, gid)
        PANEL.chmod(0o2750)
        marker = PANEL / "uninstall.pending"
        marker.symlink_to(PENDING)
        undo.callback(marker.unlink)
        if not exists(DATA):
            make_dir(DATA, undo, 0o700)
        # The system is offline. Carry forward the private trial log and
        # login by changing ownership, without reading either one's contents.
        for p in [DATA / n for n in files] + [DATA]:
            old = p.lstat()
            if (old.st_uid, old.st_gid) != (uid, gid):
                os.chown(p, uid, gid, follow_symlinks=False)
                undo.callback(os.chown, p, old.st_uid, old.st_gid, follow_symlinks=False)
        for p, text in CONFIG.items():
            put(p, text, undo)
        for p, target in LINKS.items():
            make_dir(p.parent, undo)
            p.symlink_to(target)
            undo.callback(p.unlink)
        put(REG, ENTRY, undo)
        check_install()
        state(uid)
        verify_boot()
        undo.pop_all()
    print("Installed FT8/FT4 for k4user UID", uid, "with", "existing" if reuse else "new", "Fn row.")


def erase_private(uid, snapshot):
    require(state(uid) == snapshot, "Application files changed. Removal stopped.")
    for path, records in zip((DATA, PANEL), snapshot):
        if not exists(path):
            continue
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for name, before in records.items():
                s = os.stat(name, dir_fd=fd, follow_symlinks=False)
                require(before == (s.st_dev, s.st_ino, s.st_ctime_ns, s.st_size), "Data changed.")
                os.unlink(name, dir_fd=fd)
            if path == PANEL and exists(path / "uninstall.pending"):
                os.unlink("uninstall.pending", dir_fd=fd)
            os.fsync(fd)
        finally:
            os.close(fd)
        path.rmdir()


def erase_row(detached=False):
    check_row_only()
    if not detached:
        require(host(), "Missing Fn row.")
        ROW_DROP.unlink()
    for p in (ROW / HOST, ROW / ROW_MARKER):
        p.unlink()
    for p in (ROW / "plugins/generic", ROW / "plugins", ROW / "apps.d", ROW):
        p.rmdir()


def erase(uid, snapshot, remove_row, detached=False, legacy=False):
    check_install(detached, legacy)
    if remove_row:
        check_row_only()
    if not detached:
        REG.unlink()
        DROP.unlink()
    for p in LINKS:
        p.unlink()
    for p in CONFIG:
        if p != DROP:
            p.unlink()
    if remove_row:
        erase_row(detached)
    files = FILES - {"updates.py"} if legacy else FILES
    for name in sorted(files | {MARK}):
        (APP / name).unlink()
    for p in (APP / "plugins/generic", APP / "plugins", APP):
        p.rmdir()
    if not any(DROP.parent.iterdir()):
        DROP.parent.rmdir()
    erase_private(uid, snapshot)
