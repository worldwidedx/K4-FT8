"""Exercise the FT8/FT4 login service using fake credentials and private temp dirs."""

import asyncio
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from credentials import Credentials
from logbook import Logbook
from verify_logbook import Drive, contact


FIRST = hashlib.sha384(b"test-only temporary login").hexdigest()
NEXT = hashlib.sha384(b"test-only replacement").hexdigest()


class LoginTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.root = base / "run"
        self.root.mkdir(mode=0o700)
        self.directory = base / "logbook"
        self.persisted = self.directory / "remote-auth"
        self.legacy = self.root / "auth"
        self.socket = self.root / "auth.sock"
        self.creds = Credentials(self.root, self.directory)
        self.busy = False
        self.events = []

    def service(self):
        async def changed():
            self.events.append(self.creds.read())
        return self.creds.serve(lambda: self.busy, changed)

    async def call(self, request, ok=True):
        line = request if isinstance(request, bytes) else json.dumps(request).encode("ascii")
        reader, writer = await asyncio.open_unix_connection(str(self.socket))
        try:
            writer.write(line + b"\n")
            await writer.drain()
            reply = await asyncio.wait_for(reader.readline(), 3)
            self.assertTrue(reply.endswith(b"\n"))
            self.assertNotIn(FIRST.encode(), reply)
            self.assertNotIn(NEXT.encode(), reply)
            record = json.loads(reply)
            self.assertEqual(set(record), {"ok", "saved", "text"})
            self.assertIs(record["ok"], ok, record)
            self.assertIsInstance(record["saved"], bool)
            return record
        finally:
            writer.close()
            await writer.wait_closed()

    def make_legacy(self):
        self.legacy.write_text(FIRST + "\n")
        self.legacy.chmod(0o600)

    async def test_save_reboot_rotate_forget(self):
        self.assertIsNone(self.creds.read())
        async with self.service():
            self.assertEqual(stat.S_IMODE(self.socket.stat().st_mode), 0o600)
            self.assertFalse((await self.call({"op": "status"}))["saved"])
            self.assertFalse(self.directory.exists())
            self.assertTrue((await self.call({"op": "save", "digest": FIRST}))["saved"])
            self.assertEqual(stat.S_IMODE(self.directory.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(self.persisted.stat().st_mode), 0o600)
            self.assertEqual(self.persisted.read_bytes(), FIRST.encode() + b"\n")
        self.assertFalse(self.socket.exists())
        self.root.rmdir()
        self.root.mkdir(mode=0o700)
        self.creds = Credentials(self.root, self.directory)
        self.assertEqual(self.creds.read(), FIRST.encode())
        async with self.service():
            self.assertTrue((await self.call({"op": "status"}))["saved"])
            self.assertTrue((await self.call({"op": "save", "digest": NEXT}))["saved"])
            self.assertEqual(self.creds.read(), NEXT.encode())
            self.assertFalse((await self.call({"op": "forget"}))["saved"])
            self.assertIsNone(self.creds.read())
        self.assertEqual(self.events, [FIRST.encode(), NEXT.encode(), None])
        self.assertEqual(list(self.directory.iterdir()), [])

    async def test_trial_is_never_silently_persisted_or_revived(self):
        self.make_legacy()
        async with self.service():
            self.assertFalse((await self.call({"op": "status"}))["saved"])
            self.assertEqual(self.creds.read(), FIRST.encode())
            self.assertFalse(self.directory.exists())
            await self.call({"op": "save", "digest": NEXT})
            self.assertFalse(self.legacy.exists())
            self.make_legacy()
            self.assertEqual(self.creds.read(), NEXT.encode())
            await self.call({"op": "forget"})
            self.assertFalse(self.legacy.exists())
            self.assertIsNone(self.creds.read())

    async def test_no_mutations_when_busy(self):
        async with self.service():
            await self.call({"op": "save", "digest": FIRST})
            self.busy = True
            self.assertTrue((await self.call({"op": "status"}))["saved"])
            await self.call({"op": "save", "digest": NEXT}, False)
            await self.call({"op": "forget"}, False)
            self.assertEqual(self.creds.read(), FIRST.encode())
            self.assertEqual(self.events, [FIRST.encode()])

    async def test_only_accepts_exact_requests_and_never_echoes(self):
        errors = io.StringIO()
        async with self.service():
            with contextlib.redirect_stderr(errors), contextlib.redirect_stdout(errors):
                for req in (b"\xff", b"{", b"[" * 800, None, [], {}, {"op": "read"},
                            {"op": "forget", "digest": FIRST}, {"op": "save", "digest": 42},
                            {"op": "save", "password": FIRST}, {"op": "save", "digest": NEXT.upper()},
                            {"op": "save", "digest": FIRST[:-1]}, {"op": "save", "digest": FIRST+"\n"}):
                    await self.call(req, False)
                await self.call({"op": "save", "digest": FIRST})
                await self.call({"op": "status"})
        self.assertNotIn(FIRST, errors.getvalue())
        self.assertNotIn(NEXT, errors.getvalue())
        self.assertEqual(self.events, [FIRST.encode()])

    async def test_bad_file_does_not_fall_back(self):
        self.make_legacy()
        self.directory.mkdir(mode=0o700)
        self.persisted.write_text("truncated")
        self.persisted.chmod(0o600)
        with self.assertRaises(ValueError):
            self.creds.read()
        async with self.service():
            await self.call({"op": "status"}, False)
            await self.call({"op": "save", "digest": NEXT})
            self.assertEqual(self.creds.read(), NEXT.encode())

    async def test_insecure_files_and_links(self):
        self.directory.mkdir(mode=0o700)
        self.make_legacy()
        async with self.service():
            self.persisted.symlink_to(self.legacy)
            with self.assertRaises(ValueError):
                self.creds.read()
            await self.call({"op": "save", "digest": NEXT}, False)
            self.persisted.unlink()
            os.link(self.legacy, self.persisted)
            with self.assertRaises(ValueError):
                self.creds.read()
            await self.call({"op": "forget"}, False)
            self.persisted.unlink()
            self.legacy.chmod(0o644)
            with self.assertRaises(ValueError):
                self.creds.read()
            await self.call({"op": "forget"}, False)
            self.assertTrue(self.legacy.exists())
            self.directory.chmod(0o755)
            await self.call({"op": "save", "digest": NEXT}, False)
            self.directory.rmdir()
            self.directory.symlink_to(self.root, target_is_directory=True)
            self.legacy.chmod(0o600)
            await self.call({"op": "save", "digest": NEXT}, False)
            self.assertFalse((self.root / "remote-auth").exists())
        self.assertFalse(self.events)

    async def test_does_not_replace_socket_symlink(self):
        self.make_legacy()
        self.socket.symlink_to(self.legacy)
        with self.assertRaises(ValueError):
            async with self.service():
                self.fail("Unexpected server startup")
        self.assertTrue(self.socket.is_symlink())
        self.assertEqual(self.creds.read(), FIRST.encode())

    async def test_atomic_failure_preserves_login_and_removes_temp(self):
        async with self.service():
            await self.call({"op": "save", "digest": FIRST})
            with patch("credentials.os.replace", side_effect=OSError(NEXT)):
                await self.call({"op": "save", "digest": NEXT}, False)
            self.assertEqual(self.creds.read(), FIRST.encode())
            self.assertEqual(list(self.directory.iterdir()), [self.persisted])
            self.assertEqual(self.events, [FIRST.encode()])

    async def test_sync_failure_after_change_still_disconnects_old_login(self):
        async with self.service():
            await self.call({"op": "save", "digest": FIRST})
            with patch("credentials.os.fsync", side_effect=[None, OSError(NEXT)]):
                reply = await self.call({"op": "save", "digest": NEXT}, False)
            self.assertTrue(reply["saved"])
            with patch("credentials.os.fsync", side_effect=OSError(FIRST)):
                reply = await self.call({"op": "forget"}, False)
            self.assertFalse(reply["saved"])
            self.assertEqual(self.events, [FIRST.encode(), NEXT.encode(), None])

    async def test_two_displays_cannot_interleave_login_changes(self):
        started = asyncio.Event()
        resume = asyncio.Event()

        async def reconnect():
            self.events.append(self.creds.read())
            started.set()
            await resume.wait()
            self.events.append(self.creds.read())

        async with self.creds.serve(lambda: False, reconnect):
            first = asyncio.create_task(self.call({"op": "save", "digest": FIRST}))
            await asyncio.wait_for(started.wait(), 2)
            second = asyncio.create_task(self.call({"op": "save", "digest": NEXT}))
            try:
                await asyncio.sleep(.05)
                self.assertEqual(self.creds.read(), FIRST.encode())
            finally:
                resume.set()
                await asyncio.gather(first, second)
            self.assertEqual(self.events, [FIRST.encode()] * 2 + [NEXT.encode()] * 2)

    async def test_shutdown_cancels_incomplete_requests(self):
        async with self.service():
            reader, writer = await asyncio.open_unix_connection(str(self.socket))
            writer.write(json.dumps({"op": "save", "digest": FIRST}).encode())
            await writer.drain()
            await asyncio.sleep(.01)
        self.assertEqual(await asyncio.wait_for(reader.read(), 1), b"")
        writer.close()
        await writer.wait_closed()
        self.assertFalse(self.events)
        self.assertIsNone(self.creds.read())
        self.assertFalse(self.socket.exists())

    async def test_logbook_remains_independent(self):
        usb = Drive()
        book = Logbook(self.directory, usb)
        book.save(contact())
        async with self.service():
            await self.call({"op": "save", "digest": FIRST})
            self.assertEqual(book.export("all", "first")["count"], 1)
            self.assertNotIn(FIRST.encode(), usb.files[0])
            self.assertNotIn(FIRST.encode(), (self.directory / "logbook.sqlite").read_bytes())
            book.clear(book.page(0)["revision"])
            self.assertEqual(self.creds.read(), FIRST.encode())
            book.save(contact(mode="FT4"))
            await self.call({"op": "forget"})
            self.assertEqual(book.page(0)["rows"], [contact(mode="FT4")])


if __name__ == "__main__":
    unittest.main()
