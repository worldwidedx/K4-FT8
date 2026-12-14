"""One app-owned K4 audio login. A separate RX process subscribes over a private socket."""
import asyncio
import contextlib
import os
import socket


class LoginRejected(Exception):
    """The K4 did not return a framed welcome after login."""


class SharedAudio:
    """Only one decoder serves both screens. TX borrows its current Radio."""

    def __init__(self, service, credentials, factory, pack):
        self.service, self.credentials = service, credentials
        self.factory, self.pack = factory, pack
        self.path = service.root / "audio.sock"
        self.current = self.worker = None
        self.rejected = self.stopping = self.closing = False
        self.revision = 0

    async def changed(self):
        # Credential mutations are refused by the service while an operation
        # owns the stream. Don't allow a pending login to reuse the old digest.
        self.revision += 1
        self.rejected = False
        self.current = None
        await self.stop_worker()

    async def stop_worker(self):
        task = self.worker
        if task:
            if not self.closing:
                self.closing = True
                task.cancel()
            # An auth client going away must not cancel cleanup a second time.
            await asyncio.shield(asyncio.gather(task, return_exceptions=True))

    async def subscribe(self, reader, writer):
        if self.worker or self.stopping:
            writer.close()
            return
        self.worker = asyncio.current_task()
        radio = self.factory(self.service.root)
        revision = self.revision
        monitor = None

        def publish(payload):
            # Never await a decoder write in the radio control reader. Discard
            # the entire subscription on backpressure so no slot can bridge a gap.
            if writer.is_closing() or writer.transport.get_write_buffer_size() >= 8 * 1024:
                # Keep reading radio replies until the controller has recovered.
                self.current = radio.publish = None
                writer.transport.abort()
            else:
                writer.write(self.pack(payload))

        try:
            writer.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 16384)
            try:
                auth = self.credentials.read()
            except (ValueError, OSError):
                publish(b"!storage")
                return
            if not auth or self.rejected:
                publish(b"!missing" if not auth else b"!login")
                return
            try:
                await radio.connect_audio(auth, publish)
            except LoginRejected:
                if revision == self.revision:
                    self.rejected = True
                publish(b"!login")
                return
            finally:
                del auth
            if self.stopping or revision != self.revision or reader.at_eof() or writer.is_closing():
                return
            self.current = radio
            monitor = asyncio.create_task(self.heartbeat(reader, radio))
            await asyncio.wait((monitor, radio.reader_task), return_when=asyncio.FIRST_COMPLETED)
        except (OSError, EOFError, asyncio.TimeoutError, ValueError, RuntimeError):
            pass  # The decoder reports loss of the link and retries in RX only.
        finally:
            self.closing = True
            self.current = radio.publish = None
            writer.close()
            if monitor is not None:
                monitor.cancel()
                await asyncio.gather(monitor, return_exceptions=True)
            try:
                # Preserve the owner connection for RX/TEST recovery until
                # the operation has finished. Never carry an arm across login.
                owner = self.service.owner
                if owner is not None and owner.radio is radio:
                    await owner.stop("Receiver 9205 connection lost")
            finally:
                try:
                    await radio.shutdown()
                finally:
                    self.worker = None
                    self.closing = False

    @staticmethod
    async def heartbeat(reader, radio):
        while True:
            # Only the two fixed local poll requests are recognized. No
            # caller-supplied command bytes can reach the radio.
            request = await asyncio.wait_for(reader.readexactly(1), 3)
            if request == b"?":
                await radio.command("PING;")
            elif request != b"F":
                return
            await radio.command("FA;")

    @contextlib.asynccontextmanager
    async def serve(self):
        if self.path.is_socket():
            self.path.unlink()
        server = await asyncio.start_unix_server(self.subscribe, str(self.path), limit=32)
        os.chmod(str(self.path), 0o600)
        try:
            async with server:
                yield
        finally:
            self.stopping = True
            await self.stop_worker()
            with contextlib.suppress(FileNotFoundError):
                self.path.unlink()
