"""End-to-end login and RX lifecycle on temporary UNIX sockets and a fake K4.

No hardware, external network or live credentials. Even the production call
to localhost:9205 is redirected to a private, ephemeral loopback test port.
"""
import asyncio
import contextlib
import hashlib
import io
import json
from pathlib import Path
import signal
import struct
import tempfile
import unittest
from unittest.mock import patch

import live_tx as tx
import stream


LOGINS = {key: hashlib.sha384(("synthetic-" + key).encode()).hexdigest()
          for key in ("first", "rejected", "replacement")}
START = bytes.fromhex("fe fd fc fb")
END = START[::-1]


def frame(data):
    return START + struct.pack(">I", len(data)) + data + END


async def until(done, timeout=5):
    async def wait():
        while not done():
            await asyncio.sleep(.015)
    await asyncio.wait_for(wait(), timeout)


class TestLoginFlow(unittest.IsolatedAsyncioTestCase):
    async def radio(self, reader, writer):
        self.active += 1
        self.peak = max(self.peak, self.active)
        feed = None

        async def pcm():
            index = 0
            while True:
                header = bytes((1, 1, index % 256, 1, 240, 0, 0))
                writer.write(frame(header + (struct.pack("<hh", 100, -100) * 240)))
                await writer.drain()
                index += 1
                await asyncio.sleep(.02)

        async def command():
            self.assertEqual(await reader.readexactly(4), START)
            size, = struct.unpack(">I", await reader.readexactly(4))
            self.assertTrue(3 < size <= 32)
            payload = await reader.readexactly(size)
            self.assertEqual(await reader.readexactly(4), END)
            self.assertEqual(payload[:3], bytes(3))  # No outgoing PCM or TX.
            return payload[3:]

        try:
            supplied = await reader.readexactly(96)
            key = next((k for k, v in LOGINS.items() if v.encode() == supplied), None)
            self.assertIsNotNone(key)
            self.attempts.append(key)
            if key == "rejected":
                # An unframed denial, including sensitive input, must never
                # be forwarded into a panel status or receiver diagnostics.
                writer.write(b"Rejected " + supplied)
                await writer.drain()
                return
            writer.write(frame(b"\0\0\0TS0;"))
            for expected in (b"RDY;", b"K41;", b"ER1;", b"EM1;", b"SL0;", b"AI2;"):
                self.assertEqual(await command(), expected)
            feed = asyncio.create_task(pcm())
            while True:
                request = await command()
                self.assertIn(request, (b"FA;", b"PING;"))
                if request == b"FA;":
                    writer.write(frame(bytes(3) + ("FA%011d;" % self.dial).encode()))
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        except Exception as error:
            self.errors.append(error)
        finally:
            if feed:
                feed.cancel()
                await asyncio.gather(feed, return_exceptions=True)
            writer.close()
            with contextlib.suppress(ConnectionError):
                await writer.wait_closed()
            self.active -= 1

    def no_login(self, line):
        for secret in LOGINS.values():
            self.assertFalse(secret.encode() in line, "Credential in client response or unrelated file")

    async def auth(self, op, login=None):
        reader, writer = await asyncio.open_unix_connection(str(self.root / "auth.sock"))
        try:
            body = {"op": op}
            if login:
                body.update(digest=LOGINS[login])
            writer.write(json.dumps(body).encode() + b"\n")
            await writer.drain()
            raw = await asyncio.wait_for(reader.readline(), 2)
            self.no_login(raw)
            reply = json.loads(raw)
            self.assertTrue(reply["ok"], reply["text"])
            return reply["saved"]
        finally:
            writer.close()
            await writer.wait_closed()

    async def event(self, reader, kind, **expected):
        async def wait():
            while True:
                line = await reader.readline()
                self.assertTrue(line, "Receiver closed the display unexpectedly")
                self.no_login(line)
                row = json.loads(line)
                if row["type"] == kind and all(row.get(k) == v for k, v in expected.items()):
                    return row
        return await asyncio.wait_for(wait(), 5)

    async def receiving(self, reader):
        await self.event(reader, "status", dial_hz=self.dial, mode=stream.mode_for_dial(self.dial))
        spectrum = await self.event(reader, "spectrum")
        self.assertEqual(len(spectrum["levels"]), stream.Spectrum.COLUMNS)

    @contextlib.asynccontextmanager
    async def panels(self):
        """Start and stop both production servers, then attach LCD and HDMI."""
        stops = []
        displays = []
        loop = asyncio.get_running_loop()

        def hook(sig, callback):
            if sig == signal.SIGTERM:
                stops.append(callback)

        with patch.object(loop, "add_signal_handler", hook), patch.object(tx, "notify"):
            path = self.root / "receiver.sock"
            tasks = [asyncio.create_task(tx.serve(self.root)),
                     asyncio.create_task(stream.serve("/bin/false", path))]
            try:
                await until(lambda: any(t.done() for t in tasks) or
                            (len(stops) == 2 and (self.root / "log.sock").is_socket()))
                for task in tasks:
                    if task.done():
                        task.result()
                        self.fail("Service stopped during startup")
                for _ in range(2):
                    displays.append(await asyncio.open_unix_connection(str(path)))
                yield displays
            finally:
                for _, writer in displays:
                    writer.close()
                    await writer.wait_closed()
                for stop in stops:
                    stop()
                await asyncio.wait_for(asyncio.gather(*tasks), 4)
                await until(lambda: not self.active)
                self.assertFalse(self.errors, self.errors)
                for file in self.root.rglob("*"):
                    if file.is_file() and file != self.root / "test-logbook/remote-auth":
                        self.no_login(file.read_bytes())

    async def scenario(self):
        self.dial = 14074000
        async with self.panels() as ((lcd, lcd_writer), (hdmi, _)):
            self.assertFalse(await self.auth("status"))
            for panel in (lcd, hdmi):
                await self.event(panel, "status", text=stream.LOGIN_STATUS[b"!missing"])
            previous = self.polls
            await until(lambda: self.polls > previous)
            self.assertEqual(self.attempts, [])
            self.assertTrue(await self.auth("save", "first"))
            await asyncio.gather(self.receiving(lcd), self.receiving(hdmi))
            self.assertEqual(self.attempts, ["first"])
            lcd_writer.close()
            await lcd_writer.wait_closed()
            await self.event(hdmi, "spectrum")
            self.assertEqual(self.active, 1)

            self.assertTrue(await self.auth("save", "rejected"))
            await self.event(hdmi, "status", text=stream.LOGIN_STATUS[b"!login"])
            previous = self.polls
            await until(lambda: self.polls >= previous + 2)
            self.assertEqual(self.attempts, ["first", "rejected"])
            self.assertTrue(await self.auth("save", "replacement"))
            await self.receiving(hdmi)
            self.assertEqual(self.attempts, ["first", "rejected", "replacement"])

        # Restart both services with the same app directory. No additional Save.
        self.dial = 14080000
        async with self.panels() as ((lcd, _), (hdmi, _)):
            self.assertTrue(await self.auth("status"))
            await asyncio.gather(self.receiving(lcd), self.receiving(hdmi))
            self.assertFalse(await self.auth("forget"))
            for panel in (lcd, hdmi):
                await self.event(panel, "status", text=stream.LOGIN_STATUS[b"!missing"])
            self.assertEqual(self.active, 0)
            self.assertFalse(await self.auth("status"))
            self.assertFalse((self.root / "test-logbook/remote-auth").exists())
        self.assertEqual(self.attempts, ["first", "rejected", "replacement", "replacement"])
        self.assertEqual(self.peak, 1)

    async def test_login_flow(self):
        self.active = self.peak = self.polls = 0
        self.attempts, self.errors = [], []
        tcp, local = asyncio.open_connection, asyncio.open_unix_connection
        server = await asyncio.start_server(self.radio, "127.0.0.1", 0)
        endpoint = server.sockets[0].getsockname()

        async def redirect(host, port):
            self.assertEqual((host, port), ("127.0.0.1", 9205))
            return await tcp(*endpoint)

        async def connect(path):
            self.assertEqual(Path(path).parent, self.root)
            if Path(path).name == "audio.sock":
                self.polls += 1
            return await local(path)

        diagnostics = io.StringIO()
        async with server:
            with tempfile.TemporaryDirectory() as tmp, patch.object(asyncio, "open_connection", redirect), \
                    patch.object(asyncio, "open_unix_connection", connect):
                self.root = Path(tmp).resolve()
                with contextlib.redirect_stdout(diagnostics), contextlib.redirect_stderr(diagnostics):
                    await asyncio.wait_for(self.scenario(), timeout=30)
                self.no_login(diagnostics.getvalue().encode())


if __name__ == "__main__":
    unittest.main()
