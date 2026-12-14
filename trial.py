"""Manage one-boot FT8/FT4 services. Preserve the operator's log and saved login."""

import hashlib
from pathlib import Path
import os
import shutil
import socket
import subprocess
import sys
import time


ROOT = Path("/run/k4-ft8-test")
UNIT = Path("/run/systemd/system/k4-ft8-rx.service")
TX_UNIT = Path("/run/systemd/system/k4-ft8-tx.service")
DROP = Path("/run/systemd/system/ksrv.service.d/90-k4-ft8-test.conf")
PLUGIN = ROOT / "plugins/generic/libk4ft8.so"
FACTORY = {
    "/usr/sbin/kui": "1ed58870cea82dad845b272b67f3a579cb43d32bf2768617c9627125c441697d",
    "/usr/sbin/ksrv": "1b2cad160723e3b26364ce0844bccb9574de1b7cfd32a91270758988200d0152",
}
OVERRIDE = '[Service]\nEnvironment="QT_PLUGIN_PATH=/run/k4-ft8-test/plugins"\nEnvironment="QT_QPA_GENERIC_PLUGINS=k4ft8"\n'
SERVICE = """[Unit]
Description=One-boot K4 FT8 receiver
After=k4-ft8-tx.service
[Service]
ExecStart=/usr/bin/python3 -B /run/k4-ft8-test/stream.py --decoder /run/k4-ft8-test/k4-ft8-decode --socket /run/k4-ft8-test/receiver.sock --shared
WorkingDirectory=/run/k4-ft8-test
Environment=HOME=/run/k4-ft8-test TMPDIR=/run/k4-ft8-test
UMask=0077
NoNewPrivileges=yes
LimitCORE=0
KillMode=control-group
StandardOutput=null
StandardError=append:/run/k4-ft8-test/receiver.log
"""
TX_SERVICE = """[Unit]
Description=One-boot K4 FT8 transmit controller
[Service]
Type=notify
NotifyAccess=main
WatchdogSec=3s
WatchdogSignal=SIGKILL
TimeoutStopSec=4s
ExecStart=/usr/bin/python3 -B /run/k4-ft8-test/live_tx.py
ExecStopPost=/usr/bin/python3 -B /run/k4-ft8-test/live_tx.py --recover
WorkingDirectory=/run/k4-ft8-test
Environment=HOME=/run/k4-ft8-test TMPDIR=/run/k4-ft8-test
UMask=0077
NoNewPrivileges=yes
LimitCORE=0
KillMode=control-group
StandardOutput=null
StandardError=append:/run/k4-ft8-test/transmitter.log
"""


def command(*args):
    return subprocess.check_output(args, text=True).strip()


def check_runtime():
    for path in (ROOT, UNIT, TX_UNIT, DROP):
        parent = path if path.exists() else path.parent
        while not parent.exists():
            parent = parent.parent
        if path.resolve() != path or command("findmnt", "-no", "FSTYPE", "-T", str(parent)) != "tmpfs":
            raise RuntimeError("Expected an ordinary RAM-backed path: " + str(path))
    if not ROOT.is_dir() or ROOT.stat().st_uid != 0 or ROOT.stat().st_mode & 0o077:
        raise RuntimeError("Expected a private root-owned trial directory")
    for path, expected in FACTORY.items():
        if hashlib.sha256(Path(path).read_bytes()).hexdigest() != expected:
            raise RuntimeError("Factory build differs: " + path)


def ensure_receive():
    with socket.create_connection(("::1", 9200), timeout=3) as sock:
        sock.sendall(b"TQ;")
        reply = b""
        while b";" not in reply and len(reply) < 100:
            part = sock.recv(100)
            if not part:
                break
            reply += part
        if b"TQ0" not in reply.split(b";"):
            raise RuntimeError("K4 must be in receive before restarting its UI")


def displays():
    parent = command("systemctl", "show", "ksrv.service", "-p", "MainPID", "--value")
    result = {}
    if parent == "0":
        return result
    for pid in Path("/proc").glob("[0-9]*"):
        try:
            if (pid / "exe").resolve() != Path("/usr/sbin/kui"):
                continue
            if "\nPPid:\t" + parent + "\n" not in (pid / "status").read_text():
                continue
            arguments = (pid / "cmdline").read_bytes().split(b"\0")
            display = "HDMI" if b"PAN" in arguments else "LCD"
            result[display] = (pid.name, str(PLUGIN) in (pid / "maps").read_text())
        except (FileNotFoundError, ProcessLookupError):
            continue
    return result


def restart_ui(load):
    ensure_receive()
    old = {pid for pid, _ in displays().values()}
    with socket.create_connection(("::1", 9200), timeout=3) as sock:
        sock.sendall(b"PS44;")
    deadline = time.monotonic() + 55
    while time.monotonic() < deadline:
        time.sleep(1)
        current = displays()
        if set(current) == {"LCD", "HDMI"} and all(pid not in old and active == load for pid, active in current.values()):
            print("Verified UI processes", current, flush=True)
            return
    raise RuntimeError("K4 UI restart did not verify")


def own_file(path, contents):
    with path.open("x") as handle:
        handle.write(contents)


def stop_transmitter():
    command("systemctl", "stop", TX_UNIT.name)
    marker = ROOT / "live-ptt-owner.json"
    if marker.exists():
        command("/usr/bin/python3", "-B", str(ROOT / "live_tx.py"), "--recover")
        if marker.exists():
            raise RuntimeError("Confirm K4 receive and TEST state before removing the TX controller")
    ensure_receive()


def wait_services():
    # Connecting to receiver.sock would subscribe to RX and start radio audio.
    # Check for listening sockets without becoming a client.
    required = {str(ROOT / name) for name in
                ("receiver.sock", "log.sock", "tx.sock", "auth.sock", "audio.sock", "stock.sock")}
    for _ in range(60):
        listening = {fields[7] for line in Path("/proc/net/unix").read_text(errors="replace").splitlines()
                     for fields in [line.split(None, 7)]
                     if len(fields) == 8 and fields[3:6] == ["00010000", "0001", "01"]}
        if required <= listening and all(Path(name).is_socket() for name in required):
            for unit in (TX_UNIT, UNIT):
                if command("systemctl", "is-active", unit.name) != "active":
                    raise RuntimeError("FT8 service unavailable: " + unit.name)
            return
        time.sleep(.1)
    raise RuntimeError("FT8 services did not open their local sockets")


def prepare():
    if DROP.exists() or UNIT.exists() or TX_UNIT.exists() or shutil.which("systemctl") is None:
        raise RuntimeError("Trial unit paths are already occupied or systemctl unavailable")
    if (ROOT / "auth").exists() and (ROOT / "auth").stat().st_mode & 0o077:
        raise RuntimeError("Expected private stream authentication")
    own_file(UNIT, SERVICE)
    own_file(TX_UNIT, TX_SERVICE)
    command("systemctl", "daemon-reload")
    command("systemctl", "start", TX_UNIT.name, UNIT.name)
    wait_services()


def activate():
    ensure_receive()
    wait_services()
    paths = command("systemctl", "show", "ksrv.service", "-p", "DropInPaths", "--value")
    if paths or DROP.exists():
        raise RuntimeError("KSRV already has a service override")
    DROP.parent.mkdir(exist_ok=True)
    own_file(DROP, OVERRIDE)
    command("systemctl", "daemon-reload")
    restart_ui(True)


def stock():
    for path, expected in ((DROP, OVERRIDE), (UNIT, SERVICE), (TX_UNIT, TX_SERVICE)):
        if path.exists() and path.read_text() != expected:
            raise RuntimeError("Unexpected runtime unit contents: " + str(path))
    had_drop = DROP.exists()
    loaded = any(active for _, active in displays().values())
    if had_drop or loaded:
        ensure_receive()
    if TX_UNIT.exists():
        stop_transmitter()
        TX_UNIT.unlink()
    if UNIT.exists():
        command("systemctl", "stop", UNIT.name)
        UNIT.unlink()
    if had_drop:
        DROP.unlink()
        if not any(DROP.parent.iterdir()):
            DROP.parent.rmdir()
    command("systemctl", "daemon-reload")
    if had_drop or loaded:
        restart_ui(False)
    if set(displays()) != {"LCD", "HDMI"} or any(active for _, active in displays().values()):
        raise RuntimeError("Stock LCD and HDMI processes have not both verified")
    shutil.rmtree(ROOT)
    print("Stock UI verified. FT8 runtime files removed. Any saved login and logbook remain on disk.")


if __name__ == "__main__":
    actions = {"prepare": prepare, "activate": activate, "stock": stock}
    if len(sys.argv) != 2 or sys.argv[1] not in actions:
        sys.exit("Usage: trial.py prepare|activate|stock")
    check_runtime()
    actions[sys.argv[1]]()
