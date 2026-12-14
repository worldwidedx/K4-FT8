"""Private 9205 login for FT8/FT4. The K4 accepts the digest as a password.

Only an explicit Save from Setup makes a login persistent. Never return the
digest to a client, forward it to the logbook, or include it in diagnostics.
"""

import asyncio
import contextlib
import json
import os
from pathlib import Path
import re
import secrets
import stat


def _private(info, kind):
    if (not kind(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o077 or (stat.S_ISREG(info.st_mode) and info.st_nlink != 1)):
        raise ValueError("Expected a private FT8/FT4 login path")


@contextlib.contextmanager
def _folder(path, create=False):
    # Only the final app directory may be created. Do not follow a link in
    # either the app directory or a parent. Use a directory fd for all I/O.
    if os.path.realpath(path) != str(path):
        raise ValueError("Invalid FT8/FT4 login directory")
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        if create:
            raise
        yield None
        return
    try:
        _private(os.fstat(fd), stat.S_ISDIR)
        yield fd
    finally:
        os.close(fd)


def _exists(folder, name):
    if folder is None:
        return False
    try:
        info = os.stat(name, dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return False
    _private(info, stat.S_ISREG)
    return True


def _read(folder, name):
    if not _exists(folder, name):
        return None
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=folder), "rb") as f:
        _private(os.fstat(f.fileno()), stat.S_ISREG)
        data = f.read(98)
    if not re.fullmatch(rb"[0-9a-f]{96}\n?", data):
        raise ValueError("Invalid FT8/FT4 login file")
    return data[:96]


def _replace(folder, name, digest):
    temp = "." + name + "-" + secrets.token_hex(10)
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                 0o600, dir_fd=folder)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(digest + b"\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, name, src_dir_fd=folder, dst_dir_fd=folder)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temp, dir_fd=folder)


class Credentials:
    FILE = "remote-auth"
    TRIAL = "auth"

    def __init__(self, root, directory):
        self.root = Path(root).absolute()
        self.directory = Path(directory).absolute()

    def _persistent(self):
        with _folder(self.directory) as folder:
            return _read(folder, self.FILE)

    def saved(self):
        return self._persistent() is not None

    def read(self):
        current = self._persistent()
        if current is not None:
            return current
        # An absent file permits an existing trial login. An unsafe or
        # malformed file raises instead of silently selecting an older login.
        with _folder(self.root) as root:
            return _read(root, self.TRIAL)

    def _update(self, digest):
        with _folder(self.root) as root, _folder(self.directory, create=digest is not None) as folder:
            persisted = _exists(folder, self.FILE)
            temporary = _exists(root, self.TRIAL)
            if digest is not None:
                _replace(folder, self.FILE, digest)
            try:
                if temporary:
                    os.unlink(self.TRIAL, dir_fd=root)
                if digest is None and persisted:
                    # Forget the old RAM copy first so it cannot become active.
                    os.unlink(self.FILE, dir_fd=folder)
                if persisted or digest is not None:
                    os.fsync(folder)
            except OSError:
                # A rename or deletion may already be visible. Drop the old
                # connection even if durability cannot be confirmed.
                return False
            return True

    def _reply(self, ok, text):
        try:
            saved = self.saved()
        except (OSError, ValueError):
            return dict(ok=False, saved=False, text="Cannot read the saved login.")
        return dict(ok=ok, saved=saved, text=text)

    @contextlib.asynccontextmanager
    async def serve(self, busy, changed):
        path = self.root / "auth.sock"
        lock = asyncio.Lock()
        clients = set()
        stopping = False

        async def handle(request):
            if request == {"op": "status"}:
                if self.saved():
                    return self._reply(True, "Password saved on this K4.")
                temporary = self.read() is not None
                return self._reply(True, "Using a one-boot login." if temporary else "No password saved.")
            if request == {"op": "forget"}:
                digest = None
            elif (isinstance(request, dict) and set(request) == {"op", "digest"}
                  and request["op"] == "save" and isinstance(request["digest"], str)
                  and re.fullmatch(r"[0-9a-f]{96}", request["digest"])):
                digest = request["digest"].encode("ascii")
            else:
                return self._reply(False, "Invalid password request.")
            async with lock:
                if busy():
                    return self._reply(False, "Disable TX and finish calibration first.")
                # No await between the busy check and commit. Two displays
                # cannot interleave a change with arming or with each other.
                durable = self._update(digest)
                try:
                    await changed()
                except Exception:
                    return self._reply(False, "Login updated. Reopen FT8/FT4 to reconnect.")
                if not durable:
                    return self._reply(False, "Could not verify the change. Please try again.")
                return self._reply(True, "Password saved on this K4." if digest else "Saved password removed.")

        async def client(reader, writer):
            if stopping:
                writer.close()
                return
            task = asyncio.current_task()
            clients.add(task)
            try:
                try:
                    line = await asyncio.wait_for(reader.readline(), 3)
                    if not line.endswith(b"\n"):
                        return
                    request = json.loads(line.decode("ascii"))
                except (ValueError, asyncio.TimeoutError, RecursionError):
                    response = self._reply(False, "Invalid password request.")
                else:
                    try:
                        response = await handle(request)
                    except (OSError, ValueError):
                        response = self._reply(False, "Cannot access the FT8/FT4 login file.")
                writer.write(json.dumps(response).encode("ascii") + b"\n")
                await writer.drain()
            except OSError:
                pass
            finally:
                writer.close()
                clients.discard(task)

        with _folder(self.root) as root:
            if root is None:
                raise ValueError("Missing private FT8/FT4 runtime directory")
            with contextlib.suppress(FileNotFoundError):
                _private(path.lstat(), stat.S_ISSOCK)
            server = await asyncio.start_unix_server(client, str(path), limit=512, start_serving=False)
            owned = path.lstat()
            try:
                path.chmod(0o600)
                await server.start_serving()
                yield
            finally:
                stopping = True
                server.close()
                pending = list(clients)
                for task in pending:
                    task.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
                await server.wait_closed()
                with contextlib.suppress(FileNotFoundError):
                    if os.path.samestat(owned, path.lstat()):
                        path.unlink()
