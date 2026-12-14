"""Installed Setup endpoint. The limited app cannot initiate uninstallation."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import socket
import struct
import subprocess
import sys
import time

if __name__ == "__main__":
    if not sys.flags.isolated or os.geteuid() or Path(__file__).resolve() != Path("/opt/k4-ft8/admin.py"):
        sys.exit("Open FT8/FT4 Setup on the K4.")
    sys.path.insert(0, "/opt/k4-ft8")

import layout as m
import trial
import uninstall

trial.PLUGIN = m.APP / m.PLUG
SOCKETS = ("k4-ft8-usb.socket", "k4-ft8-uninstall.socket")
APPS = ("k4-ft8-rx.service", "k4-ft8-tx.service")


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
    revision = hashlib.sha256(json.dumps([data, m.shared()], sort_keys=True).encode()).hexdigest()
    return data, revision


def serve(conn):
    if peer_uid(conn) != 0:
        return
    uid = pwd.getpwnam("k4user").pw_uid

    def reply(**body):
        conn.sendall(json.dumps(body).encode("ascii") + b"\n")

    with conn.makefile("rb") as f:
        try:
            conn.settimeout(5)
            if json.loads(f.readline(512)) != {"op": "prepare"}:
                return
            m.require(not m.exists(m.PENDING), "Removal is in progress.")
            _, stamp = check(uid)
            token = secrets.token_hex(24)
            reply(ok=True, token=token, shared=m.shared())
            conn.settimeout(120)
            request = f.readline(512)
            if not request:
                return
            body = json.loads(request)
            m.require(isinstance(body, dict) and set(body) == {"op","token","remove_row"} and
                      body["op"] == "restore" and body["token"] == token and
                      type(body["remove_row"]) is bool, "Invalid confirmation.")
            remove = body["remove_row"]
            with uninstall.lease(m.RUN, exclusive=True):
                m.require(check(uid)[1] == stamp, uninstall.CHANGED)
                if remove:
                    m.check_row_only()
                request = stamp + (" remove" if remove else " keep")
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


def restore():
    time.sleep(.8)
    uid = pwd.getpwnam("k4user").pw_uid
    marker = m.trusted(m.PENDING)
    m.require(marker.st_mode & 0o077 == 0, "Invalid confirmation.")
    try:
        request = m.PENDING.read_text()
        m.require(re.fullmatch(r"[0-9a-f]{64} (keep|remove)", request), "Invalid confirmation.")
        stamp, choice = request.split()
        remove = choice == "remove"
        data, current = check(uid)
        m.require(current == stamp, uninstall.CHANGED)
        if remove:
            m.check_row_only()
        stopped = detached = False
        try:
            with contextlib.ExitStack() as undo:
                stopped = True
                control("stop", *APPS, *SOCKETS)
                for unit in APPS + SOCKETS:
                    m.require(control("show", unit, "-p", "ActiveState", "--value") == "inactive",
                              "FT8/FT4 is still in use.")
                trial.ensure_receive()
                m.check_install()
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
    finally:
        if m.exists(m.PENDING) and os.path.samestat(m.PENDING.lstat(), marker):
            m.PENDING.unlink()


if __name__ == "__main__":
    if sys.argv[1:] == ["--confirmed"]:
        restore()
    elif len(sys.argv) == 1:
        with socket.socket(fileno=0) as conn:
            serve(conn)
