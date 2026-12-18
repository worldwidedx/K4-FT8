"""Root-only Setup endpoint for operator-confirmed application changes."""
import contextlib
import ctypes
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time

if __name__ == "__main__":
    if not sys.flags.isolated or os.geteuid() or Path(__file__).resolve() != Path("/opt/k4-ft8/admin.py"):
        sys.exit("Open FT8/FT4 Setup on the K4.")
    sys.path.insert(0, "/opt/k4-ft8")

import layout as m
import trial
import uninstall
import updates
import usb_export

trial.PLUGIN = m.APP / m.PLUG
SOCKETS = ("k4-ft8-usb.socket", "k4-ft8-uninstall.socket")
APPS = ("k4-ft8-rx.service", "k4-ft8-tx.service")

# Modules retained in memory by each service. The receiver depends on
# the controller (Requires/PartOf) and reconnects whenever it restarts.
CONTROLLER = {"live_tx.py", "stream.py", "shared_audio.py", "credentials.py",
              "logbook.py", "uninstall.py"}
RECEIVER = {"stationdata.py", "stationupdates.py", "locations.py", "usb_bridge.py",
            "ALLCALL7.TXT", "grid.dat", "cty.dat"}
# The codecs run once per request. Socket helpers start per connection.
ON_DEMAND = {"k4-ft8-encode", "k4-ft8-decode", "admin.py", "trial.py", "updates.py", "usb_export.py"}


def restart_plan(payload):
    changed = {name for name in m.FILES if (m.APP / name).read_bytes() != payload[name]}
    m.require(changed <= CONTROLLER | RECEIVER | ON_DEMAND | {m.PLUG}, updates.INCOMPATIBLE)
    services = APPS if changed & CONTROLLER else APPS[:1] if changed & RECEIVER else ()
    return services, m.PLUG in changed


def restart_label(services, displays):
    label = "audio" if services == APPS else "rx" if services else ""
    return "_".join(part for part in (label, "displays" if displays else "") if part) or "none"


def control(*args):
    return subprocess.check_output(["/bin/systemctl", *args], text=True, timeout=15).strip()


def check_panels(loaded, row=True):
    panels = trial.displays()
    m.require(set(panels) == {"LCD", "HDMI"} and all(flag == loaded for _, flag in panels.values()),
              "Both K4 displays must be ready.")
    for pid, _ in panels.values():
        for _ in range(50):
            loaded_maps = Path("/proc", pid, "maps").read_text()
            if not row or str(m.ROW / m.HOST) in loaded_maps or loaded:
                break
            time.sleep(.1)
        m.require((str(m.ROW / m.HOST) in loaded_maps) == row, "Unexpected custom Fn row.")


def idle(uid):
    with socket.socket(socket.AF_UNIX) as tx:
        tx.settimeout(2)
        tx.connect(str(m.RUN / "tx.sock"))
        m.require(peer_uid(tx) == uid, "Unexpected controller.")
        tx.sendall(b'{"op":"uninstall_status"}\n')
        with tx.makefile("rb") as file:
            response = json.loads(file.readline(256))
        m.require(response == {"idle": True}, uninstall.WAIT)
    m.require(not any(m.exists(m.PANEL / name) for name in ("practice-tx.lock", "practice-settings.json.lock")),
              uninstall.WAIT)
    trial.ensure_receive()


def peer_uid(s):
    return struct.unpack("3i", s.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]


def check(uid):
    m.check_install()
    check_panels(True)
    idle(uid)
    data = m.state(uid)
    consumers = uninstall.fn_consumers(m.REG)
    revision = hashlib.sha256(json.dumps([data, consumers], sort_keys=True).encode()).hexdigest()
    return data, revision, consumers


def isolate_mounts():
    # This systemd Accept=yes process serves just one connection. Neither
    # the radio nor the export service should ever inherit its USB mount.
    libc = ctypes.CDLL(None, use_errno=True)
    clone_newns, ms_private, ms_rec = 0x20000, 1 << 18, 1 << 14
    m.require(libc.unshare(clone_newns) == 0 and
              libc.mount(None, b"/", None, ctypes.c_ulong(ms_private | ms_rec), None) == 0,
              "Cannot isolate the USB drive. Use the boot USB installer.")


def check_update_target(uid):
    m.require(not os.path.ismount(m.APP), "Unexpected program directory.")
    m.check_install()
    m.require(m.exists(m.DATA) and m.exists(m.PANEL / "uninstall.pending"),
              "Incomplete installation. Check the boot USB installer.")
    m.state(uid)
    check_panels(True)
    idle(uid)


def current_program(uid):
    m.require(not m.exists(m.PENDING), "Another setup operation is in progress.")
    check_update_target(uid)
    return m.sha((m.APP / m.MARK).read_bytes())


def verified_package(data):
    version, payload = updates.verify(data)
    # This path updates the app alone. A new shared host or installation
    # layout needs the boot installer and a separate compatibility check.
    m.require(payload["layout.py"] == (m.APP / "layout.py").read_bytes() and
              payload["libk4fnrow.so"] == (m.ROW / m.HOST).read_bytes(), updates.INCOMPATIBLE)
    return version, payload


def wait_for_update(receipt, expected, previous, deadline):
    # The independent worker releases the marker after verification or rollback.
    # This request still has the old updates.VERSION imported. Verify the
    # installed manifest instead of treating worker startup as success.
    while m.exists(m.PENDING):
        m.require(time.monotonic() < deadline,
                  "Update still pending. Keep power on and check the installed version again.")
        time.sleep(.15)
    m.check_install()
    current = (m.APP / m.MARK).read_bytes()
    m.require(m.sha(current) != previous, "Update did not finish. The previous version is still installed.")
    # An unsuccessful rollback can leave new files on disk even if the
    # services failed. Require the worker's success on this exact request.
    m.require(receipt.read(7) == b"success" and current == expected,
              "Could not verify the running app. Check the K4 before using FT8/FT4.")


def request_update(conn, f, reply, uid):
    receipt = None
    try:
        deadline = time.monotonic() + 170  # Keep within the socket service's 180 s lifetime.
        installed = current_program(uid)
        isolate_mounts()
        with uninstall.lease(m.RUN, exclusive=True):
            insertion, archive = usb_export.read_update()
        version, payload = verified_package(archive)
        services, displays = restart_plan(payload)
        token = secrets.token_hex(24)
        reply(ok=True, token=token, current=updates.VERSION, version=version,
              restart=restart_label(services, displays))
        conn.settimeout(90)
        raw = f.readline(512)
        if not raw:
            return
        m.require(json.loads(raw) == {"op": "apply_update", "token": token}, "Invalid confirmation.")
        deadline = min(deadline, time.monotonic() + 90)
        # Never switch to a different drive or package after confirmation.
        with uninstall.lease(m.RUN, exclusive=True):
            m.require(usb_export.read_update() == (insertion, archive),
                      "USB drive or update changed. Tap Check Again.")
            m.require(current_program(uid) == installed, "Installed app changed. Tap Check Again.")
            # The existing maintenance flag also holds the exact signed bytes
            # in private RAM. It locks out changes on both displays.
            with contextlib.ExitStack() as undo:
                m.put(m.PENDING, b"update " + installed.encode("ascii") + b"\n" + archive, undo, 0o600)
                if not displays:
                    receipt = m.PENDING.open("rb")
                idle(uid)
                subprocess.run(["/usr/bin/systemd-run", "--quiet", "--collect", "--property=Type=exec",
                                "--unit=k4-ft8-update.service", "/usr/bin/python3", "-I", "-B",
                                "/opt/k4-ft8/admin.py", "--update"], stdin=subprocess.DEVNULL,
                               timeout=6, check=True)
                undo.pop_all()
        if displays:
            reply(ok=True)
        else:
            wait_for_update(receipt, m.manifest(payload).encode("ascii"), installed, deadline)
            reply(ok=True, installed=version)
    except (RuntimeError, uninstall.Unavailable) as error:
        reply(ok=False, current=updates.VERSION, text=str(error)[:155])
    except (OSError, KeyError, ValueError, subprocess.SubprocessError):
        reply(ok=False, current=updates.VERSION, text="Update unavailable. Check the radio and USB drive.")
    finally:
        if receipt is not None:
            receipt.close()


def serve(conn):
    if peer_uid(conn) != 0:
        return
    account = pwd.getpwnam("k4user")
    uid = account.pw_uid

    def reply(**body):
        conn.sendall(json.dumps(body).encode("ascii") + b"\n")

    with conn.makefile("rb") as f:
        try:
            conn.settimeout(5)
            request = json.loads(f.readline(512))
            if request == {"op": "prepare_update"}:
                request_update(conn, f, reply, uid)
                return
            if request != {"op": "prepare"}:
                return
            m.require(not m.exists(m.PENDING), "Removal is in progress.")
            _, stamp, consumers = check(uid)
            token = secrets.token_hex(24)
            names = uninstall.fn_app_names(consumers)
            if len(names) > 3:
                names = names[:2] + ["other custom apps"]
            reason = ("Keep k4user for " + ", ".join(names) + "." if consumers else
                      uninstall.account_removal_reason(m.REG, uid, account.pw_gid))
            reply(ok=True, token=token, shared=bool(consumers),
                  account_removable=not reason, account_reason=reason, apps=names)
            conn.settimeout(120)
            request = f.readline(512)
            if not request:
                return
            body = json.loads(request)
            required = {"op", "token", "remove_row"}
            m.require(isinstance(body, dict) and set(body) in (required, required | {"remove_user"}) and
                      body["op"] == "restore" and body["token"] == token and
                      type(body["remove_row"]) is bool and type(body.get("remove_user", False)) is bool,
                      "Invalid confirmation.")
            remove = body["remove_row"]
            with uninstall.lease(m.RUN, exclusive=True):
                m.require(check(uid)[1] == stamp, uninstall.CHANGED)
                if remove:
                    m.require(not consumers, "Another app needs the custom Fn row.")
                    m.check_row_only()
                request = stamp + (" remove" if remove else " keep")
                if body.get("remove_user"):
                    m.require(not consumers, "Another custom app may still need k4user.")
                    m.require(not reason, reason)
                    reason = uninstall.account_removal_reason(m.REG, uid, account.pw_gid, full=True)
                    m.require(not reason, reason)
                    request += f" account {uid} {account.pw_gid}"
                fd = os.open(m.PENDING, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                try:
                    with os.fdopen(fd, "w") as out:
                        out.write(request)
                    idle(uid)
                    subprocess.run(["/usr/bin/systemd-run", "--quiet", "--collect", "--property=Type=exec",
                                    "--unit=k4-ft8-removal.service", "/usr/bin/python3", "-I", "-B",
                                    "/opt/k4-ft8/admin.py", "--confirmed"], stdin=subprocess.DEVNULL,
                                   timeout=6, check=True)
                except Exception:
                    m.PENDING.unlink()
                    raise
            reply(ok=True)
        except uninstall.Unavailable as error:
            reply(ok=False, text=str(error))
        except RuntimeError as error:
            reply(ok=False, text=str(error)[:155])
        except (OSError, KeyError, ValueError, subprocess.SubprocessError):
            reply(ok=False, text="Could not verify the installed app. Check the K4 and try again.")


def stop_app(units=APPS + SOCKETS):
    control("stop", *units)
    for unit in units:
        m.require(control("show", unit, "-p", "ActiveState", "--value") == "inactive",
                  "FT8/FT4 is still in use.")


def start_app(uid, units):
    control("start", *reversed(units))
    check_services(uid)


def check_services(uid):
    need = {str(m.RUN / (key + ".sock")) for key in ("receiver", "tx", "log", "auth", "audio")}
    for _ in range(100):
        endpoints = {v[7] for line in Path("/proc/net/unix").read_text().splitlines()
                     for v in [line.split(None, 7)] if len(v) == 8 and v[3:6] == ["00010000", "0001", "01"]}
        if need <= endpoints and all(Path(p).is_socket() for p in need):
            m.require(all(control("is-active", unit) == "active" for unit in APPS + SOCKETS),
                      "FT8/FT4 services failed to start.")
            idle(uid)
            return
        time.sleep(.1)
    raise RuntimeError("FT8/FT4 services did not become ready.")


def verify_displays(uid):
    check_panels(True)
    plugin = m.APP / m.PLUG
    inode = plugin.stat().st_ino
    panels = trial.displays()
    m.require(set(panels) == {"LCD", "HDMI"}, "A display did not restart.")
    for pid, _ in panels.values():
        maps = [line.split() for line in Path("/proc", pid, "maps").read_text().splitlines()
                if str(plugin) in line]
        m.require(maps and all(int(row[4]) == inode and row[-1] == str(plugin) for row in maps),
                  "A display did not load the expected app.")
    m.check_install()
    idle(uid)


def replace_program(uid, installed, payload, marker):
    """Run in a transient service that survives both display restarts."""
    app = m.APP
    check_update_target(uid)
    previous = (app / m.MARK).read_bytes()
    m.require(m.sha(previous) == installed, "Installed app changed.")
    services, displays = restart_plan(payload)
    desired = m.manifest(payload)
    stage = Path(tempfile.mkdtemp(prefix=".k4-ft8-update-", dir=str(app.parent)))
    cleanup = True
    swapped = retained = refresh = False
    try:
        m.stage_program(stage, payload, desired)
        idle(uid)
        m.require(os.path.samestat(m.PENDING.lstat(), marker), "Update confirmation expired.")
        try:
            if services:
                stop_app(services)
            trial.ensure_receive()
            m.check_install()
            m.checked_text(app / m.MARK, previous.decode("ascii"))
            # The maintenance marker blocks writes on both panels and the
            # logbook service, including when the receiver stays up.
            private = m.state(uid)
            cleanup = False
            try:
                m.exchange(app, stage)
            except (OSError, RuntimeError):
                cleanup = True
                raise
            swapped = True
            if not displays:
                # Both plug-in trees are byte-identical. Return the original
                # directory to its path so the live mappings keep their exact
                # inode and name in /proc, even after we remove the backup.
                m.exchange(app / "plugins", stage / "plugins")
                retained = True
                m.sync_dir(app)
                m.sync_dir(stage)
            m.sync_dir(app.parent)
            m.check_install()
            m.checked_text(app / m.MARK, desired)
            m.require(m.state(uid) == private, "Private files changed during the update.")
            if services:
                start_app(uid, services)
            else:
                check_services(uid)
            if displays:
                refresh = True
                trial.restart_ui(True)
            verify_displays(uid)
            cleanup = True
        except BaseException:
            # Never discard the old directory after an unverified rollback.
            if swapped:
                if services:
                    stop_app(services)
                if retained:
                    m.exchange(app / "plugins", stage / "plugins")
                    m.sync_dir(app)
                    m.sync_dir(stage)
                m.exchange(app, stage)
                m.sync_dir(app.parent)
            m.check_install()
            m.checked_text(app / m.MARK, previous.decode("ascii"))
            if services:
                start_app(uid, services)
            if refresh:
                trial.restart_ui(True)
            verify_displays(uid)
            cleanup = True
            raise
    finally:
        if cleanup:
            shutil.rmtree(stage)
            m.sync_dir(app.parent)


def apply_update():
    marker = m.trusted(m.PENDING)
    m.require(marker.st_mode & 0o077 == 0, "Invalid update marker.")
    with m.PENDING.open("r+b") as f:
        line = f.readline(80)
        m.require(re.fullmatch(rb"update [0-9a-f]{64}\n", line), "Invalid update confirmation.")
        try:
            signed = f.read(updates.MAX_ZIP + 1)
            _, payload = verified_package(signed)
            uid = pwd.getpwnam("k4user").pw_uid
            time.sleep(.8)  # Let Setup show the restart message before stopping the app.
            replace_program(uid, line[7:-1].decode("ascii"), payload, marker)
            # The socket handler holds this inode open across unlink. Only
            # signal success after services, displays and the manifest verify.
            f.seek(0)
            f.write(b"success")
            f.flush()
        finally:
            if m.exists(m.PENDING) and os.path.samestat(m.PENDING.lstat(), marker):
                m.PENDING.unlink()


def restore():
    time.sleep(.8)
    account = pwd.getpwnam("k4user")
    uid = account.pw_uid
    marker = m.trusted(m.PENDING)
    m.require(marker.st_mode & 0o077 == 0, "Invalid confirmation.")
    try:
        request = m.PENDING.read_text()
        match = re.fullmatch(r"([0-9a-f]{64}) (keep|remove)(?: account (\d+) (\d+))?", request)
        m.require(match, "Invalid confirmation.")
        stamp, choice, confirmed_uid, confirmed_gid = match.groups()
        remove_user = confirmed_uid is not None
        if remove_user:
            m.require((int(confirmed_uid), int(confirmed_gid)) == (uid, account.pw_gid),
                      "The k4user account changed. Check again before uninstalling.")
            reason = uninstall.account_removal_reason(m.REG, uid, account.pw_gid, full=True)
            m.require(not reason, reason)
        remove = choice == "remove"
        data, current, consumers = check(uid)
        m.require(current == stamp, uninstall.CHANGED)
        if remove:
            m.require(not consumers, "Another app needs the custom Fn row.")
            m.check_row_only()
        stopped = detached = False
        try:
            with contextlib.ExitStack() as undo:
                stopped = True
                stop_app()
                trial.ensure_receive()
                m.check_install()
                m.require(uninstall.fn_consumers(m.REG) == consumers, uninstall.CHANGED)
                for path, text in [(m.REG, m.ENTRY), (m.DROP, m.UI_CONFIG)] + (
                        [(m.ROW_DROP, m.ROW_CONFIG)] if remove else []):
                    m.checked_text(path, text)
                    path.unlink()
                    undo.callback(trial.own_file, path, text)
                detached = True
                control("daemon-reload")
                trial.restart_ui(False)
                check_panels(False, not remove)
                trial.ensure_receive()
                m.require(m.state(uid) == data, uninstall.CHANGED)
                m.check_install(detached=True)
                m.require(uninstall.fn_consumers(m.REG) == consumers, uninstall.CHANGED)
                undo.pop_all()
        except Exception:
            if stopped:
                control("daemon-reload")
                control("start", *SOCKETS, *reversed(APPS))
                if detached:
                    trial.restart_ui(True)
            raise
        m.erase(uid, data, remove, detached=True)
        control("daemon-reload")
        if remove_user:
            reason = uninstall.remove_account(m.REG, uid, account.pw_gid)
            print(reason or "Removed k4user and its private group.", flush=True)
    finally:
        if m.exists(m.PENDING) and os.path.samestat(m.PENDING.lstat(), marker):
            m.PENDING.unlink()


if __name__ == "__main__":
    if sys.argv[1:] == ["--confirmed"]:
        restore()
    elif sys.argv[1:] == ["--update"]:
        apply_update()
    elif len(sys.argv) == 1:
        with socket.socket(fileno=0) as conn:
            serve(conn)
