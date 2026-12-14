"""Socketpair and simulated drive only. Never connect to an installed service."""
import json
import os
from pathlib import Path
import socket
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "installer/runtime"), str(ROOT / "receiver")]
import usb_bridge as bridge
import logbook


TOKEN = "a" * 64
ROW = dict(call="K1ABC", station="W1XYZ", grid="", my_grid="FN42AB", mode="FT8",
           band="20m", frequency_hz=14075234, start_utc=1700000000, end_utc=1700000060,
           sent="-06", received="+12")
DATA = logbook.adif([ROW, dict(ROW, mode="FT4", grid="EM12", band="6m", frequency_hz=50319000)])
HEAD = b"EXPORT " + TOKEN.encode() + b"\n"


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED"), "Linux socket credentials required")
class USBBridge(unittest.TestCase):
    def setUp(self):
        self.usb = Mock(UsbExportError=RuntimeError)
        self.usb.detect.return_value = dict(ready=True, token=TOKEN, text="Front USB")
        self.usb.export.return_value = "K4FT8_20261213_120000Z.adi"

    def request(self, callback, authorized=True):
        def serve(peer):
            with peer:
                bridge._handle(peer, os.getuid() + int(not authorized), self.usb)
        with ThreadPoolExecutor(1) as pool:
            client, server = socket.socketpair()
            with client, patch.object(bridge, "_connect", return_value=client):
                worker = pool.submit(serve, server)
                try:
                    return callback(client)
                finally:
                    client.close()
                    worker.result(timeout=3)

    def raw(self, data):
        def run(client):
            client.sendall(data)
            client.shutdown(socket.SHUT_WR)
            return json.loads(client.recv(1024))
        return self.request(run)

    def test_both_modes_round_trip(self):
        self.assertEqual(self.request(lambda _: bridge.detect()), self.usb.detect.return_value)
        name = self.request(lambda _: bridge.export(DATA, TOKEN))
        self.assertEqual(name, self.usb.export.return_value)
        self.usb.export.assert_called_once_with(DATA, TOKEN)

    def test_peer_uid(self):
        reply = self.request(lambda peer: json.loads(peer.recv(1024)), authorized=False)
        self.assertIn("denied", reply["error"])
        self.assertFalse(self.usb.mock_calls)

    def test_only_fixed_export_and_detect(self):
        for data in (b"DETECT\nDETECT\n", b"DETECT /dev/sdb\n", b"EXPORT ../file\n" + DATA,
                     HEAD + bridge.HEADER, HEAD + DATA[:-1], HEAD + DATA + b"extra",
                     HEAD + DATA.replace(b"<CALL:5>", b"<CALL:4>"),
                     HEAD + DATA.replace(b"FT4", b"abc"), HEAD + DATA.replace(b"K1ABC", b"<EOR>")):
            self.assertIn("error", self.raw(data))
        self.assertFalse(self.usb.mock_calls)

    def test_size_cap(self):
        with patch.object(bridge, "MAX_DATA", len(DATA) - 1):
            self.assertIn("error", self.raw(HEAD + DATA))
            with self.assertRaises(bridge.UsbExportError):
                self.request(lambda _: bridge.export(DATA, TOKEN))
        self.assertFalse(self.usb.mock_calls)

    def test_stale_drive_error(self):
        self.usb.export.side_effect = RuntimeError("USB drive changed")
        with self.assertRaisesRegex(bridge.UsbExportError, "drive changed"):
            self.request(lambda _: bridge.export(DATA, TOKEN))

    def test_unavailable(self):
        with patch.object(bridge, "_connect", side_effect=ConnectionRefusedError):
            self.assertFalse(bridge.detect()["ready"])
            with self.assertRaises(bridge.UsbExportError):
                bridge.export(DATA, TOKEN)


if __name__ == "__main__":
    unittest.main()
