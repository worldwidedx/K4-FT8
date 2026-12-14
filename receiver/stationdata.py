"""In-memory RX annotations. Only update requests contact the data publisher."""
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time

import locations
import stationupdates


class StationData:
    def __init__(self, root, book, updates=None):
        root = Path(root)
        self.countries = locations.Countries.parse((root / "cty.dat").read_bytes())
        self.states = locations.GridStates.parse((root / "grid.dat").read_bytes())
        # Keep the verified deployment archive immutable. An accepted update
        # lives beside it for the rest of this boot, including service restarts.
        self.updated = (updates or root) / "ALLCALL7.current.txt"
        data = (root / "ALLCALL7.TXT").read_bytes()
        version = stationupdates.allcall_version(data)
        self.edition = version, stationupdates.parse_allcall(data)
        if self.updated.is_file() and not self.updated.is_symlink():
            try:
                data = self.updated.read_bytes()
                newer = stationupdates.allcall_version(data)
                if newer > version:
                    self.edition = newer, stationupdates.parse_allcall(data)
            except (OSError, ValueError):
                pass
        self.lock = threading.Lock()
        self.last_check = None
        self.offered = ""
        self.worked = set()
        try:
            self.worked = book.worked_calls()
        except (OSError, sqlite3.Error, ValueError):
            # Do not take down the audio receiver if storage is unavailable.
            pass

    def annotate(self, row):
        message = row["message"]
        # An explicit empty sender (free text or an unresolved hash) must
        # stay unselectable even when the text happens to look like a CQ.
        sender = row["station"] if "station" in row else locations.sender(message)
        call = (sender or "").strip("<>").upper()
        if not call:
            return
        # Honor the decoder's sender, including directed and regional CQs.
        # ALLCALL7 is a known-call list, never a reason to drop a new station.
        row.update(station=call, worked=call in self.worked)
        hit = self.countries.lookup(call)
        locator = locations.grid(message)
        state = self.states.lookup(locator) if locator else ""
        label = locations.describe(call, self.countries, state, include_zone=True)
        short = locations.describe(call, self.countries, state, include_zone=True, compact=True)
        details = []
        if hit:
            details.append("%s · CQ zone %02d" % (hit["country"], hit["zone"]))
            if state and label == state:
                details.append(locator + " · " + state)
                if len(state) > 8:
                    short = locations.describe(call, self.countries, include_zone=True)
        if call in self.edition[1]:
            details.append("Listed in ALLCALL7")
        row.update(location=label, short_location=short, location_tip="\n".join(details))

    def changed(self, request, session):
        """Apply a committed log change to both displays and replays."""
        op = request["op"]
        if op == "station_update":
            if session:
                refreshed = set()
                for row in session.history:
                    self.annotate(row)
                    if row["message"] not in refreshed:
                        session.publish(dict(row, type="location"))
                        refreshed.add(row["message"])
            return
        if op == "save":
            call = request["contact"]["call"].strip().upper()
            self.worked.add(call)
        elif op == "clear":
            call = ""
            self.worked.clear()
        else:
            return
        if session:
            for row in session.history:
                if not call or row.get("station") == call:
                    row["worked"] = bool(call)
            session.publish(dict(type="worked", call=call, worked=bool(call)))

    def handle(self, request):
        # Runs in the log socket's worker pool. A valid HTTPS header response
        # doubles as the connectivity check. No separate ping or call upload.
        op = request.get("op")
        if op == "station_later":
            return dict(ok=True)
        with self.lock:
            current = self.edition[0]
            if op == "station_check":
                # Coalesce simultaneous LCD/HDMI openings.
                if self.last_check is None or time.monotonic() - self.last_check > 10:
                    try:
                        self.offered = stationupdates.latest_allcall()
                    except Exception:
                        self.offered = ""
                    self.last_check = time.monotonic()
                return dict(ok=True, available=self.offered > current,
                            version=self.offered, current=current)
            if op != "station_update" or not self.offered or request.get("version") != self.offered:
                return dict(ok=False, text="Check for a newer callsign list first.")
            if current >= self.offered:
                return dict(ok=True, text="Already up to date.")
            try:
                data = stationupdates.download_allcall(self.offered)
                calls = stationupdates.parse_allcall(data)
                if stationupdates.allcall_version(data) != self.offered:
                    raise ValueError("Release changed")
                self.install(data)
                self.edition = self.offered, calls
            except Exception:
                return dict(ok=False, text="Update failed. Previous callsign list retained.")
            return dict(ok=True, text="Station data updated")

    def install(self, data):
        with tempfile.NamedTemporaryFile(dir=str(self.updated.parent), prefix=".k4-ft8-allcall-", delete=False) as out:
            draft = Path(out.name)
            try:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
                os.replace(str(draft), str(self.updated))
            finally:
                if draft.exists():
                    draft.unlink()
