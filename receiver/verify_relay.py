"""Failure paths for the private decoder connection. No radio I/O."""
import asyncio
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from shared_audio import SharedAudio


class FakeRadio:
    def __init__(self, root):
        self.commands = []
        self.closed = False

    async def connect_audio(self, auth, publish):
        self.publish = publish
        self.reader_task = asyncio.get_running_loop().create_future()

    async def command(self, cmd):
        self.commands.append(cmd)

    async def shutdown(self):
        self.reader_task.cancel()
        self.closed = True


class Decoder:
    def __init__(self):
        self.transport = self
        self.reader = asyncio.StreamReader()
        self.buffer = 0
        self.closed = False
        self.on_close = None

    def get_extra_info(self, key):
        return SimpleNamespace(setsockopt=lambda *args: None)

    def get_write_buffer_size(self):
        return self.buffer

    def write(self, data):
        self.buffer += len(data)

    def is_closing(self):
        return self.closed

    def close(self):
        if not self.closed:
            self.closed = True
            self.reader.feed_eof()
            if self.on_close:
                self.on_close()

    abort = close


class TestRelay(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.service = SimpleNamespace(root=Path(self.directory.name), owner=None)
        self.shared = SharedAudio(self.service, SimpleNamespace(read=lambda: b"fixture"),
                                  FakeRadio, bytes)
        self.decoder = Decoder()
        self.worker = asyncio.create_task(self.shared.subscribe(self.decoder.reader, self.decoder))
        await asyncio.sleep(0)
        self.radio = self.shared.current
        self.assertIsNotNone(self.radio)
        self.stops = []

        async def stop(reason):
            self.assertIsNone(self.shared.current)
            self.assertIsNone(self.radio.publish)
            self.assertFalse(self.radio.closed)
            self.stops.append(reason)
            await asyncio.sleep(0)
            self.service.owner = None

        self.service.owner = SimpleNamespace(radio=self.radio, stop=stop)

    async def asyncTearDown(self):
        await asyncio.wait_for(self.worker, 1)
        self.assertTrue(self.radio.closed)
        self.assertEqual(self.stops, ["Receiver 9205 connection lost"])
        self.assertIsNone(self.shared.current)
        self.assertIsNone(self.shared.worker)
        self.assertFalse(self.shared.closing)

    async def test_decoder_backpressure_detaches_before_recovery(self):
        for i in range(20):
            if self.radio.publish:
                self.radio.publish(bytes(972))
        self.assertTrue(self.decoder.closed)
        self.assertIsNone(self.shared.current)
        self.assertLessEqual(self.decoder.buffer, 8192 + 972)
        self.assertFalse(self.radio.reader_task.done())

    async def test_only_fixed_requests_accepted(self):
        self.decoder.reader.feed_data(b"F?other")
        await self.worker
        self.assertEqual(self.radio.commands, ["FA;", "PING;", "FA;"])

    async def test_reader_lost_no_rearm(self):
        self.radio.reader_task.set_result(None)
        await self.worker
        self.assertIsNone(self.service.owner)
        self.assertTrue(self.decoder.closed)

    async def test_change_at_cleanup_does_not_interrupt_shutdown(self):
        changes = []
        self.decoder.on_close = lambda: changes.append(asyncio.create_task(self.shared.changed()))
        self.radio.reader_task.set_result(None)
        await self.worker
        await changes[0]
        self.assertFalse(self.worker.cancelled())

    async def test_second_subscriber_never_opens_another_login(self):
        second = Decoder()
        await self.shared.subscribe(second.reader, second)
        self.assertTrue(second.closed)
        self.assertIs(self.shared.current, self.radio)
        self.decoder.close()


if __name__ == "__main__":
    unittest.main()
