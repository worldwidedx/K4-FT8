"""Local FT8/FT4 contact journal and ADIF export, independent of the audio loop."""

import asyncio
import contextlib
import datetime
import json
import os
import re
import sqlite3
import stat
import threading
from pathlib import Path


DIRECTORY = Path("/var/local/k4-ft8")
PAGE_SIZE = 6
FIELDS = ("call", "station", "grid", "my_grid", "mode", "band", "frequency_hz",
          "start_utc", "end_utc", "sent", "received")
SCHEMA = """
CREATE TABLE IF NOT EXISTS contacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    call TEXT NOT NULL, station TEXT NOT NULL, grid TEXT NOT NULL, my_grid TEXT NOT NULL,
    mode TEXT NOT NULL, band TEXT NOT NULL, frequency_hz INTEGER NOT NULL,
    start_utc INTEGER NOT NULL, end_utc INTEGER NOT NULL, sent TEXT NOT NULL, received TEXT NOT NULL,
    exported INTEGER NOT NULL DEFAULT 0,
    UNIQUE(call, station, start_utc, band, mode)
)"""


def validate(contact):
    from live_tx import band_for

    if not isinstance(contact, dict) or contact.get("mode") not in ("FT8", "FT4") or contact.get("practice"):
        raise ValueError("Only completed live FT8 or FT4 contacts can be saved.")
    row = {}
    for name in FIELDS:
        value = contact.get(name, "")
        if name in ("start_utc", "end_utc", "frequency_hz"):
            if type(value) is not int:
                raise ValueError("Missing UTC time or frequency.")
        elif not isinstance(value, str) or not value.isascii():
            raise ValueError("Invalid contact field.")
        else:
            value = value.strip().lower() if name == "band" else value.strip().upper()
        row[name] = value
    for name in ("call", "station"):
        if not re.fullmatch(r"(?=.{3,11}$)(?=.*[A-Z])(?=.*[0-9])[A-Z0-9]+(?:/[A-Z0-9]+)?", row[name]):
            raise ValueError("Invalid callsign.")
    if row["station"] == row["call"]:
        raise ValueError("The two callsigns must differ.")
    for name in ("grid", "my_grid"):
        if name == "grid" and not row[name]:
            continue
        if not re.fullmatch(r"[A-R]{2}[0-9]{2}(?:[A-X]{2})?", row[name]):
            raise ValueError("Invalid Maidenhead grid.")
    for name in ("sent", "received"):
        if not re.fullmatch(r"[+-][0-9]{2}", row[name]) or not -50 <= int(row[name]) <= 49:
            raise ValueError("Missing or invalid signal report.")
    if not 0 < row["start_utc"] <= row["end_utc"] <= 253402300799:
        raise ValueError("Invalid contact start or end time.")
    if not row["band"] or band_for(row["frequency_hz"]) != row["band"]:
        raise ValueError("Contact band and frequency disagree.")
    return row


def adif(rows):
    parts = ["K4 FT8 log\r\n<ADIF_VER:5>3.1.6<PROGRAMID:6>K4 FT8<EOH>\r\n"]
    for row in rows:
        start = datetime.datetime.fromtimestamp(row["start_utc"], datetime.timezone.utc)
        end = datetime.datetime.fromtimestamp(row["end_utc"], datetime.timezone.utc)
        mhz, hz = divmod(row["frequency_hz"], 1000000)
        # ADIF 3.1.6 III.B.25 lists FT4 under MFSK. Keep the actual protocol
        # in SQLite so the UI and the existing mode-aware unique key use FT4.
        ft4 = row["mode"] == "FT4"
        fields = {
            "CALL": row["call"], "STATION_CALLSIGN": row["station"],
            "GRIDSQUARE": row["grid"], "MY_GRIDSQUARE": row["my_grid"],
            "MODE": "MFSK" if ft4 else row["mode"], "SUBMODE": "FT4" if ft4 else "",
            "BAND": row["band"], "FREQ": f"{mhz}.{hz:06d}",
            "QSO_DATE": start.strftime("%Y%m%d"), "TIME_ON": start.strftime("%H%M%S"),
            "QSO_DATE_OFF": end.strftime("%Y%m%d"), "TIME_OFF": end.strftime("%H%M%S"),
            "RST_SENT": row["sent"], "RST_RCVD": row["received"],
        }
        parts.append("".join(f"<{key}:{len(value)}>{value}" for key, value in fields.items() if value))
        parts.append("<EOR>\r\n")
    return "".join(parts).encode("ascii")


def snapshot(db):
    # Rows are immutable apart from a single exported transition. IDs never
    # repeat, including after clearing the log, so these values bind a clear
    # confirmation to precisely the contacts and pending count shown.
    total, pending, last = db.execute(
        "SELECT count(*), coalesce(sum(1-exported),0), coalesce(max(id),0) FROM contacts"
    ).fetchone()
    return dict(total=total, new=pending, revision=f"{last}-{total}-{pending}")


class Logbook:
    def __init__(self, directory=DIRECTORY, usb=None):
        if usb is None:
            import usb_export as usb
        self.directory = Path(directory).absolute()
        self.usb = usb
        self.maintenance = threading.Lock()

    @contextlib.contextmanager
    def database(self, create=False):
        # Browsing an unused log should leave the radio's disk unchanged.
        if create:
            self.directory.mkdir(mode=0o700, exist_ok=True)
        try:
            folder = self.directory.lstat()
        except FileNotFoundError:
            if create:
                raise
            yield None
            return
        if (not stat.S_ISDIR(folder.st_mode) or self.directory.resolve() != self.directory or
                (os.name == "posix" and (folder.st_uid != os.geteuid() or folder.st_mode & 0o077))):
            raise ValueError("The internal log folder must be private.")
        path = self.directory / "logbook.sqlite"
        try:
            meta = path.lstat()
        except FileNotFoundError:
            if not create:
                yield None
                return
        else:
            if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1:
                raise ValueError("Invalid internal log file.")
        uri = path.as_uri() + ("?mode=rwc" if create else "?mode=rw")
        with contextlib.closing(sqlite3.connect(uri, timeout=3, uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA synchronous=FULL")
            if create:
                db.execute(SCHEMA)
                db.execute("CREATE INDEX IF NOT EXISTS chronological ON contacts(start_utc DESC, id DESC)")
            with db:
                yield db

    def save(self, contact):
        row = validate(contact)
        with self.database(create=True) as db:
            result = db.execute("""
                INSERT INTO contacts(call,station,grid,my_grid,mode,band,frequency_hz,start_utc,end_utc,sent,received)
                VALUES(:call,:station,:grid,:my_grid,:mode,:band,:frequency_hz,:start_utc,:end_utc,:sent,:received)
                ON CONFLICT(call,station,start_utc,band,mode) DO NOTHING
            """, row)
            duplicate = result.rowcount == 0
        text = " already logged" if duplicate else " logged"
        return dict(ok=True, text=row["call"] + text, duplicate=duplicate)

    def worked_calls(self):
        # Include every band and previously exported contacts. Reading an
        # unused log must not create a database on the radio's disk.
        with self.database() as db:
            if db is None:
                return set()
            return {r[0].upper() for r in db.execute("SELECT DISTINCT call FROM contacts")}

    def page(self, offset):
        if type(offset) is not int or not 0 <= offset < 2**63:
            raise ValueError("Invalid logbook page.")
        with self.database() as db:
            if db is None:
                result = dict(total=0, new=0, revision="", rows=[])
            else:
                db.execute("BEGIN")
                result = snapshot(db)
                query = db.execute("SELECT * FROM contacts ORDER BY start_utc DESC, id DESC LIMIT ? OFFSET ?",
                                   (PAGE_SIZE, offset))
                result["rows"] = [{key: row[key] for key in FIELDS} for row in query]
        if self.maintenance.locked():
            usb = dict(ready=False, text="Logbook busy", token="")
        else:
            try:
                usb = self.usb.detect()
            except (OSError, RuntimeError):
                usb = dict(ready=False, text="Cannot read USB drive status", token="")
        return dict(result, ok=True, text="", usb=usb)

    def clear(self, revision):
        with self.database() as db:
            if db is None:
                raise ValueError("No contacts to clear.")
            db.execute("BEGIN IMMEDIATE")
            if revision != snapshot(db)["revision"]:
                raise ValueError("Logbook changed. Review the contacts and confirm again.")
            count = db.execute("DELETE FROM contacts").rowcount
        return dict(ok=True, text="Internal log cleared", count=count)

    def export(self, scope, token):
        if scope not in ("new", "all"):
            raise ValueError("Choose Export New or Export All.")
        if not isinstance(token, str) or not token:
            raise ValueError("Select a connected USB drive.")
        with self.database() as db:
            if db is None:
                raise ValueError("No contacts to export.")
            db.execute("BEGIN")
            where = " WHERE exported=0" if scope == "new" else ""
            rows = db.execute("SELECT * FROM contacts" + where + " ORDER BY id").fetchall()
        if not rows:
            raise ValueError("No contacts to export.")
        # No SQLite locks while the drive is mounted or flushed. Another
        # completed QSO can be saved and will retain its unexported state.
        filename = self.usb.export(adif(rows), token)
        try:
            with self.database() as db:
                if db is None:
                    raise ValueError("Missing logbook.")
                db.execute("UPDATE contacts SET exported=1 WHERE id<=? AND exported=0", (rows[-1]["id"],))
        except (OSError, sqlite3.Error, ValueError):
            return dict(ok=False, text=f"{filename} verified. Safe to remove.\n"
                        "Could not update the log. Retrying may duplicate contacts.")
        return dict(ok=True, text="Export verified. Safe to remove.", count=len(rows), filename=filename)

    def handle(self, request):
        try:
            if not isinstance(request, dict):
                raise ValueError("Invalid logbook request.")
            op = request.get("op")
            if op == "save":
                return self.save(request.get("contact"))
            if op == "list":
                return self.page(request.get("offset", 0))
            if op not in ("export", "clear"):
                raise ValueError("Unknown logbook request.")
            if not self.maintenance.acquire(blocking=False):
                raise ValueError("Another display is managing the logbook. Try again.")
            try:
                if op == "export":
                    return self.export(request.get("scope"), request.get("token"))
                return self.clear(request.get("revision"))
            finally:
                self.maintenance.release()
        except (ValueError, RuntimeError) as error:
            return dict(ok=False, text=str(error))
        except (OSError, sqlite3.Error, OverflowError) as error:
            return dict(ok=False, text="Logbook storage error: " + str(error))


@contextlib.asynccontextmanager
async def serve(socket_path, directory=DIRECTORY, usb=None, *, extension=None, changed=None):
    book = Logbook(directory, usb)
    path = Path(socket_path)

    def guarded(handler, request):
        # The lease lasts through the worker's final USB flush even if the
        # requesting display has disconnected in the meantime.
        if directory != DIRECTORY:
            return handler(request)
        from uninstall import lease, Unavailable
        try:
            with lease(path.parent):
                return handler(request)
        except Unavailable as error:
            return dict(ok=False, text=str(error))

    async def client(reader, writer):
        try:
            try:
                line = await asyncio.wait_for(reader.readline(), 5)
                if not line:
                    return
                request = json.loads(line)
                op = request.get("op") if isinstance(request, dict) else None
                handler = extension if extension and op in ("station_check", "station_update", "station_later") else book.handle
                response = await asyncio.get_running_loop().run_in_executor(None, guarded, handler, request)
                if changed and response.get("ok") and op in ("save", "clear", "station_update"):
                    changed(request)
            except (ValueError, asyncio.TimeoutError, RecursionError):
                response = dict(ok=False, text="Invalid logbook request.")
            writer.write(json.dumps(response, allow_nan=False).encode("ascii") + b"\n")
            await writer.drain()
        except OSError:
            pass
        finally:
            writer.close()

    if path.is_socket():
        path.unlink()
    server = await asyncio.start_unix_server(client, str(path), limit=4096)
    try:
        path.chmod(0o600)
        async with server:
            yield
    finally:
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
