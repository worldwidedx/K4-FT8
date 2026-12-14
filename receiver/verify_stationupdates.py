"""Offline WSJT-X file, version check, and atomic installation tests."""
import asyncio
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import logbook
from stationdata import StationData
import stationupdates as updates
from verify_logbook import contact, Drive


ROOT = Path(__file__).resolve().parent
TEXT = (ROOT / "ALLCALL7.TXT").read_bytes()
VERSION = updates.allcall_version(TEXT)
FRESH = TEXT.replace(b"June 19th, 2025.", b"June 20th, 2025.")


class Response(io.BytesIO):
    def __init__(self, data, partial=False):
        super().__init__(data)
        self.status = 206 if partial else 200
        self.headers = {"Content-Length": str(len(data)), "Content-Range": "bytes 0-511/746673"}

    def geturl(self):
        return updates._SOURCE


class Releases(unittest.TestCase):
    def test_official_edition(self):
        self.assertEqual(VERSION, "20250619")
        self.assertEqual(len(updates.parse_allcall(TEXT)), 100302)

    def test_check_downloads_only_header(self):
        with patch("urllib.request.build_opener") as build:
            opener = build.return_value
            opener.open.return_value = Response(TEXT[:512], True)
            self.assertEqual(updates.latest_allcall(), VERSION)
            request = opener.open.call_args[0][0]
            self.assertEqual(request.full_url, "https://raw.githubusercontent.com/WSJTX/wsjtx/master/ALLCALL7.TXT")
            self.assertEqual(request.get_header("Range"), "bytes=0-511")
            opener.open.return_value = Response(TEXT)
            with self.assertRaises(ValueError):
                updates.latest_allcall()

    def test_malformed_and_incomplete(self):
        for sample in (b"", b"Unexpected HTML", TEXT[:-20], TEXT.replace(b"100302", b"100309"),
                       TEXT.replace(b"2D0PEY,", b"2D0OMN,"), TEXT.replace(b"June ", b"Jxne ")):
            with self.assertRaises(ValueError):
                updates.parse_allcall(sample)

    def test_download_requires_same_version(self):
        with patch("urllib.request.build_opener") as build:
            build.return_value.open.return_value = Response(TEXT)
            self.assertEqual(updates.download_allcall(VERSION), TEXT)
            build.return_value.open.return_value = Response(FRESH)
            with self.assertRaises(ValueError):
                updates.download_allcall(VERSION)

    def test_unsupported_redirect_is_rejected(self):
        with self.assertRaises(ValueError):
            updates._NoRedirect().redirect_request(None, None, 301, "", {}, "https://other.invalid/")


class Stations(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        for name in ("grid.dat", "cty.dat", "ALLCALL7.TXT"):
            shutil.copyfile(ROOT / name, self.folder / name)
        self.book = logbook.Logbook(self.folder / "db", Drive())
        self.stations = StationData(self.folder, self.book)

    def test_silent_offline_current_older_and_decline(self):
        with patch.object(updates, "download_allcall") as download:
            for remote in (OSError("offline"), VERSION, "20250101", "20250620"):
                self.stations.last_check = None
                with patch.object(updates, "latest_allcall", side_effect=[remote]) as feed:
                    check = self.stations.handle(dict(op="station_check"))
                    self.assertEqual(check["available"], remote == "20250620")
                    self.assertEqual(check, self.stations.handle(dict(op="station_check")))
                    feed.assert_called_once()
            self.stations.handle(dict(op="station_later"))
            download.assert_not_called()
        self.assertFalse(self.stations.updated.exists())
        self.assertFalse(self.book.directory.exists())

    def test_only_offered_version_is_installed(self):
        req = dict(op="station_update", version="20250620")
        self.assertFalse(self.stations.handle(req)["ok"])
        with patch.object(updates, "latest_allcall", return_value="20250620"):
            self.stations.handle(dict(op="station_check"))
        with patch.object(updates, "download_allcall", side_effect=[FRESH[:-60], TEXT, FRESH, FRESH]):
            for _ in range(2):
                self.assertFalse(self.stations.handle(req)["ok"])
                self.assertFalse(self.stations.updated.exists())
            with patch("os.replace", side_effect=OSError("storage full")):
                self.assertFalse(self.stations.handle(req)["ok"])
            self.assertEqual(self.stations.edition[0], VERSION)
            self.assertTrue(self.stations.handle(req)["ok"])
        self.assertEqual(self.stations.updated.read_bytes(), FRESH)
        self.assertEqual((self.folder / "ALLCALL7.TXT").read_bytes(), TEXT)
        self.assertEqual(StationData(self.folder, self.book).edition[0], "20250620")
        self.stations.updated.write_bytes(b"incomplete")
        self.assertEqual(StationData(self.folder, self.book).edition[0], VERSION)

    def test_sender_state_and_worked_across_bands(self):
        self.book.save(contact(call="K1ABC", band="40m", frequency_hz=7075123))
        data = StationData(self.folder, self.book)
        for line, expected, worked in [
            ("CQ DX K1ABC EM10", "TX", True),
            ("CQ K1ABC FN42", "CT/RI/MA/NH", True),
            ("K1ABC DL1ABC -06", "Germany · 14", False),
            ("DL1ABC K1ABC RR73", "USA · 05", True),
        ]:
            row = dict(message=line)
            data.annotate(row)
            self.assertEqual((row["location"], row["worked"]), (expected, worked))
        row = dict(message="CQ 2D0OMN IO74")
        data.annotate(row)
        self.assertIn("ALLCALL7", row["location_tip"])

    def test_unresolved_sender_stays_unselectable(self):
        row = dict(message="CQ K1ABC EM10", station="")
        self.stations.annotate(row)
        self.assertEqual(row, dict(message="CQ K1ABC EM10", station=""))

    @unittest.skipUnless(hasattr(asyncio, "open_unix_connection"), "Linux sockets")
    def test_real_log_socket_updates_retained_rows(self):
        class Session:
            history = [dict(message="CQ K1ABC EM10")]
            events = []
            def publish(self, event):
                self.events.append(event)

        async def run():
            session = Session()
            self.stations.annotate(session.history[0])
            path = self.folder / "log.sock"
            async def request(**req):
                reader, writer = await asyncio.open_unix_connection(str(path))
                writer.write(json.dumps(req).encode() + b"\n")
                reply = json.loads(await reader.readline())
                writer.close()
                return reply
            async with logbook.serve(path, self.book.directory, Drive(), extension=self.stations.handle,
                                     changed=lambda req: self.stations.changed(req, session)):
                with patch.object(updates, "latest_allcall", return_value=VERSION):
                    self.assertFalse((await request(op="station_check"))["available"])
                self.assertFalse(session.history[0]["worked"])
                self.assertTrue((await request(op="save", contact=contact(call="K1ABC")))["ok"])
                self.assertTrue(session.history[0]["worked"])
                self.assertEqual(session.events[-1], dict(type="worked", call="K1ABC", worked=True))
                result = await request(op="list")
                self.assertEqual(result["rows"][0]["mode"], "FT8")
                self.assertFalse((await request(op="clear", revision="stale"))["ok"])
                self.assertTrue(session.history[0]["worked"])
                self.assertTrue((await request(op="clear", revision=result["revision"]))["ok"])
                self.assertFalse(session.history[0]["worked"])
                self.assertEqual(session.events[-1], dict(type="worked", call="", worked=False))

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
