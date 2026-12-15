"""Exercise the panel's TEST calibration against framed, loopback-only K4 endpoints."""
import asyncio
import struct
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import live_tx as tx
import stream
from credentials import Credentials
from verify_live_tx import LCD


START = bytes.fromhex("fe fd fc fb")
END = START[::-1]
AUTH = b"0" * 96


def frame(payload):
    return START + struct.pack(">I", len(payload)) + payload + END


class TestMobileStartup(unittest.IsolatedAsyncioTestCase):
    async def test_20m_test_tone(self):
        values = dict(FA="00014074000", MD="6", DT="0", FT="0", XT="0", TQ="0", TS="0",
                      MG="061", CP="020", LI="0000001", TE="+06-12-08-06+02+10+14+16", BG="000")
        packets, releases = [], []
        logins = []
        sent = []
        original_send = tx.Radio.send

        async def track_send(radio, data):
            # Measure pacing at the sender. A busy event loop may deliver
            # the mock server's TX packet several ms after it was written.
            sent.append((time.monotonic(), data[8:-4]))
            await original_send(radio, data)
        tone_received = False

        def reply(command):
            nonlocal tone_received
            if command in values:
                return command + values[command] + ";"
            if command == "TM":
                # This remote stays logically in receive during TEST, but its
                # ALC becomes nonzero only after a valid tone reaches its input.
                return "TM004000000010;" if tone_received else "TM000000000010;"
            if command == "RX":
                tone_received = False
                releases.append(("RX", values["TS"]))
            if command in ("TS0", "TS1"):
                values["TS"] = command[-1]
                releases.append((command, values["TQ"]))
            return ""

        async def raw_cat(reader, writer):
            try:
                while True:
                    command = (await reader.readuntil(b";"))[:-1].decode("ascii")
                    writer.write(reply(command).encode("ascii"))
            except asyncio.IncompleteReadError:
                pass
            finally:
                writer.close()
                await writer.wait_closed()

        async def remote(reader, writer):
            nonlocal tone_received
            async def feed():
                seq = 0
                while True:
                    writer.write(frame(bytes((1, 1, seq % 256, 1, 240, 0, 0)) + bytes(960)))
                    seq += 1
                    await asyncio.sleep(.02)
            rx = None
            try:
                self.assertEqual(await reader.readexactly(96), AUTH)
                logins.append(time.monotonic())
                writer.write(frame(b"\0\0\0TS0;"))
                while True:
                    self.assertEqual(await reader.readexactly(4), START)
                    size, = struct.unpack(">I", await reader.readexactly(4))
                    self.assertLessEqual(size, 2048)
                    payload = await reader.readexactly(size)
                    self.assertEqual(await reader.readexactly(4), END)
                    packets.append((time.monotonic(), values["TS"], payload))
                    if payload.startswith(b"\0\0\0"):
                        commands = payload[3:].decode("ascii").split(";")
                        responses = "".join(reply(cmd) for cmd in commands)
                        if responses:
                            writer.write(frame(b"\0\0\0" + responses.encode("ascii")))
                        if "SL0" in commands:
                            self.assertIsNone(rx)
                            rx = asyncio.create_task(feed())
                    elif payload[0] == 1:
                        tone_received = values["TS"] == "1" and any(payload[7:])
            except (asyncio.IncompleteReadError, ConnectionError):
                pass
            finally:
                if rx:
                    rx.cancel()
                    await asyncio.gather(rx, return_exceptions=True)
                writer.close()
                await writer.wait_closed()

        cat = await asyncio.start_server(raw_cat, "127.0.0.1", 0)
        audio = await asyncio.start_server(remote, "127.0.0.1", 0)
        endpoints = {9200: cat.sockets[0].getsockname(), 9205: audio.sockets[0].getsockname()}
        connect = asyncio.open_connection

        async def fixture_only(host, port):
            self.assertEqual(host, "127.0.0.1")
            return await connect(*endpoints[port])

        async with cat, audio:
            with tempfile.TemporaryDirectory() as tmp, patch.object(asyncio, "open_connection", fixture_only), \
                    patch.object(tx.Radio, "send", track_send):
                root = Path(tmp)
                (root / "auth").write_bytes(AUTH)
                (root / "auth").chmod(0o600)
                server = tx.Server(root, Credentials(root, root / "persistent"))
                panel = LCD()
                session = stream.Session(root / "audio.sock", None, root / "live-ptt-owner.json")
                async with server.shared.serve():
                    decoder = asyncio.create_task(session.stream())
                    try:
                        async def wait_rx():
                            while session.dial != 14074000 or not server.shared.current:
                                if decoder.done():
                                    decoder.result()
                                await asyncio.sleep(.02)
                        await asyncio.wait_for(wait_rx(), 3)
                        original = server.shared.current
                        await server.handle(panel, {"op": "calibrate", "dial_hz": 14074000})
                        task = server.owner.task
                        deadline = time.monotonic() + 8
                        while not task.done() and time.monotonic() < deadline:
                            await server.handle(panel, {"op": "ping"})
                            await asyncio.sleep(.02)
                        await asyncio.wait_for(task, .5)
                        self.assertIs(server.shared.current, original)
                        self.assertFalse(decoder.done())
                        self.assertEqual(len(logins), 1)
                        self.assertTrue((root / "live-rx-ready.json").exists())
                        self.assertEqual(panel.events[-1]["state"], "calibrated", panel.events[-1])
                        self.assertEqual(tx.calibrated(root, "20m"), 1 / 32)
                        self.assertEqual(panel.events[-1]["last_calibration"]["alc"], 4)
                        identity = dict(call="K2XYZ", grid="EM10")
                        tx.write_json(root / "practice-settings.json", dict(schemaVersion=1, station=identity))

                        async def synced():
                            return True

                        async def arm(number):
                            await server.handle(panel, dict(identity, op="arm", dial_hz=14074000,
                                                            operation_id=number))
                            while panel.events[-1].get("state") != "armed":
                                self.assertIsNotNone(server.owner, panel.events[-1])
                                await server.handle(panel, {"op": "ping", "operation_id": number})
                                await asyncio.sleep(.02)
                            self.assertIs(server.owner.radio, original)
                            self.assertIs(panel.events[-1]["utc_synced"], True)
                            self.assertEqual(len(logins), 1)

                        with patch.object(tx, "clock_synced", synced):
                            await asyncio.wait_for(arm(1), 3)
                            await server.handle(panel, {"op": "disarm", "operation_id": 1})
                            self.assertEqual(panel.events[-1]["state"], "stopped")
                            self.assertIs(server.shared.current, original)
                            await asyncio.wait_for(arm(2), 3)
                            armed = server.owner.task
                            decoder.cancel()
                            await asyncio.wait_for(asyncio.shield(armed), 3)
                            self.assertIsNone(server.owner)
                            self.assertIsNone(server.shared.current)
                            self.assertEqual(panel.events[-1]["state"], "error")
                            self.assertEqual(len(logins), 1)
                    finally:
                        decoder.cancel()
                        await asyncio.gather(decoder, return_exceptions=True)
                self.assertFalse((root / "live-ptt-owner.json").exists())

        commands = [p[3:] for _, _, p in packets if p.startswith(b"\0\0\0")]
        self.assertEqual(commands[:5], [b"RDY;", b"K41;", b"ER1;", b"EM1;", b"SL0;"])
        keys = [(at, ts) for at, ts, p in packets if b"TX" in p[3:].split(b";") and p[0] == 0]
        self.assertEqual(len(keys), 1)
        self.assertEqual(keys[0][1], "1")
        self.assertIn(b"TM1;TM;TX;", commands)
        audio_packets = [(at, ts, p) for at, ts, p in packets if p[0] == 1]
        self.assertGreater(len(audio_packets), 1)
        key_time = next(at for at, p in sent if p == bytes(3) + b"TM1;TM;TX;")
        self.assertGreaterEqual(next(at for at, p in sent if p[0] == 1) - key_time, .5)
        cycle = [0, 579, 819, 579, 0, -579, -819, -579]
        expected_pcm = struct.pack("<480h", *(value for value in cycle * 30 for _ in range(2)))
        for sequence, (_, ts, packet) in enumerate(audio_packets):
            self.assertEqual(ts, "1")
            self.assertEqual(packet[:7], bytes((1, 1, sequence % 256, 1, 240, 0, 0)))
            self.assertEqual(packet[7:], expected_pcm)
        self.assertIn(("RX", "1"), releases)
        self.assertEqual(releases[-1], ("TS0", "0"))
        self.assertEqual((values["TQ"], values["TS"]), ("0", "0"))


if __name__ == "__main__":
    unittest.main()
