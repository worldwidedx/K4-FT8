"""One request per systemd Accept=yes connection, MaxConnections=1.

The logbook runs as k4user. Only the socket-activated process imports the
privileged drive implementation. Neither side accepts a path or command.
"""
import json
import re
import socket
import struct
import sys
import time


SOCKET = "/run/k4-ft8-usb.sock"
MAX_DATA = 8 * 1024 * 1024
DETECT = b"DETECT\n"
EXPORT = b"EXPORT "
TOKEN = re.compile(rb"[0-9a-f]{64}")
HEADER = b"K4 FT8 log\r\n<ADIF_VER:5>3.1.6<PROGRAMID:6>K4 FT8<EOH>\r\n"
GRID = rb"(?:4>[A-R]{2}\d{2}|6>[A-R]{2}\d{2}[A-X]{2})"
RECORD = re.compile(
    rb"<CALL:([1-9][0-9]?)>([A-Z0-9/]{3,11})"
    rb"<STATION_CALLSIGN:([1-9][0-9]?)>([A-Z0-9/]{3,11})"
    rb"(?:<GRIDSQUARE:" + GRID + rb")?<MY_GRIDSQUARE:" + GRID +
    rb"(?:<MODE:3>FT8|<MODE:4>MFSK<SUBMODE:3>FT4)"
    rb"<BAND:(?:2>6m|3>(?:10|12|15|17|20|30|40|60|80)m|4>160m)"
    rb"<FREQ:(?:8>[1-9]|9>[1-5]\d)\.\d{6}"
    rb"<QSO_DATE:8>\d{8}<TIME_ON:6>\d{6}<QSO_DATE_OFF:8>\d{8}<TIME_OFF:6>\d{6}"
    rb"<RST_SENT:3>[+-]\d{2}<RST_RCVD:3>[+-]\d{2}<EOR>\r\n"
)


class UsbExportError(RuntimeError):
    pass


def _uid(peer):
    cred = struct.Struct("iII")
    return cred.unpack(peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, cred.size))[1]


def _read(peer, limit, seconds):
    # The sender closes its write half to end a single bounded message.
    deadline = time.monotonic() + seconds
    data = bytearray()
    while len(data) <= limit:
        left = deadline - time.monotonic()
        if left <= 0:
            raise socket.timeout()
        peer.settimeout(left)
        chunk = peer.recv(min(65536, limit + 1 - len(data)))
        if not chunk:
            return bytes(data)
        data.extend(chunk)
    raise UsbExportError("USB message too large. Export New or reduce the log size.")


def _valid(data):
    pos = len(HEADER)
    if not data.startswith(HEADER) or not pos < len(data) <= MAX_DATA:
        return False
    while pos < len(data):
        match = RECORD.match(data, pos)
        if not match or any(int(match[i]) != len(match[i+1]) for i in (1, 3)):
            return False
        pos = match.end()
    return True


def _handle(peer, user, usb):
    try:
        if _uid(peer) != user:
            raise UsbExportError("USB access denied.")
        request = _read(peer, MAX_DATA + len(EXPORT) + 65, 10)
        if request == DETECT:
            response = {"usb": usb.detect()}
        else:
            line, sep, data = request.partition(b"\n")
            token = line[len(EXPORT):]
            if not sep or not line.startswith(EXPORT) or not TOKEN.fullmatch(token):
                raise UsbExportError("Invalid USB request.")
            if not _valid(data):
                raise UsbExportError("Expected a complete K4 FT8/FT4 ADIF export.")
            response = {"filename": usb.export(data, token.decode("ascii"))}
    except (UsbExportError, usb.UsbExportError) as error:
        response = {"error": str(error)}
    except OSError:
        response = {"error": "USB drive unavailable. Check the drive and retry."}
    try:
        peer.settimeout(2)
        peer.sendall(json.dumps(response).encode("ascii"))
    except OSError:
        pass


def _connect():
    peer = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        peer.settimeout(10)
        peer.connect(SOCKET)
        if _uid(peer) != 0:  # Listening socket must belong to the system manager.
            raise UsbExportError("USB service unavailable.")
        return peer
    except Exception:
        peer.close()
        raise


def _request(header, body=b""):
    try:
        with _connect() as peer:
            peer.sendall(header)
            if body:
                peer.sendall(body)
            peer.shutdown(socket.SHUT_WR)
            response = json.loads(_read(peer, 1024, 45))
        if not isinstance(response, dict):
            raise ValueError()
    except (OSError, ValueError) as error:
        raise UsbExportError("USB service busy or unavailable. Check the drive before retrying.") from error
    if "error" in response:
        raise UsbExportError(response["error"])
    return response


def detect():
    try:
        return _request(DETECT)["usb"]
    except UsbExportError as error:
        return dict(ready=False, text=str(error), token="")


def export(data, token):
    if not isinstance(data, bytes) or not data or len(data) > MAX_DATA:
        raise UsbExportError("Select a nonempty log up to 8 MiB. Try Export New.")
    if not isinstance(token, str) or not re.fullmatch("[0-9a-f]{64}", token):
        raise UsbExportError("Select a ready USB drive.")
    return _request(EXPORT + token.encode("ascii") + b"\n", data)["filename"]


if __name__ == "__main__":
    import pwd
    if not sys.flags.isolated:
        sys.exit(1)
    sys.path.insert(0, "/opt/k4-ft8")
    import usb_export
    with socket.socket(fileno=0) as connection:
        _handle(connection, pwd.getpwnam("k4user").pw_uid, usb_export)
