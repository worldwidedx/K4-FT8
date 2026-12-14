#!/usr/bin/env python3
"""Logbook regression tests. Only temporary databases and simulated USB drives."""

import asyncio
import calendar
import json
import os
import stat
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import logbook


def contact(index=0, **values):
    start = calendar.timegm((2026, 12, 11, 23, 59, 45)) + 60 * index
    row = dict(call="WB6XYZ", station="K2XYZ", grid="CM88", my_grid="FN31AJ",
               mode="FT8", band="20m", frequency_hz=14075430,
               start_utc=start, end_utc=start + 30, sent="+03", received="-12")
    return dict(row, **values)


class Drive:
    def __init__(self):
        self.files = []
        self.token = "first"
        self.failure = None

    def detect(self):
        return dict(ready=bool(self.token), text="USB", token=self.token)

    def export(self, data, token):
        if self.failure:
            raise self.failure
        if token != self.token:
            raise RuntimeError("Drive changed")
        self.files.append(data)
        return "K4-%d.adi" % len(self.files)


class TestLogbook(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve() / "log"
        self.drive = Drive()
        self.book = logbook.Logbook(self.folder, self.drive)

    def query(self, op, ok=True, **fields):
        result = self.book.handle(dict(op=op, **fields))
        self.assertIs(result["ok"], ok, result)
        if not ok:
            self.assertTrue(result["text"])
        return result

    def test_no_writes_before_first_contact(self):
        self.assertEqual(self.query("list")["rows"], [])
        self.query("export", ok=False, scope="all", token="first")
        self.query("clear", ok=False, revision="")
        self.assertFalse(self.folder.exists())
        self.folder.mkdir(mode=0o700)
        self.assertEqual(self.query("list")["total"], 0)
        self.assertEqual(list(self.folder.iterdir()), [])
        self.query("save", contact=contact())
        self.assertTrue((self.folder / "logbook.sqlite").is_file())

    def test_reopen_dedup_and_paging(self):
        self.assertFalse(self.folder.exists())
        for index in [3, 0, 1, 5, 6, 7, 2, 4]:
            self.assertFalse(self.query("save", contact=contact(index))["duplicate"])
        self.book = logbook.Logbook(self.folder, self.drive)
        duplicate = contact(call="wb6xyz", station=" k2xyz ", band="20M", sent="+00")
        self.assertTrue(self.query("save", contact=duplicate)["duplicate"])
        page = self.query("list")
        self.assertEqual((page["total"], page["new"]), (8, 8))
        self.assertEqual(page["rows"], [contact(i) for i in range(7, 1, -1)])
        tail = self.query("list", offset=6)
        self.assertEqual(page["revision"], tail["revision"])
        self.assertEqual(tail["rows"], [contact(1), contact()])
        self.assertEqual(self.query("list", offset=12)["rows"], [])
        for changes in [dict(station="K2XYZ/P"), dict(call="K1ABC"),
                        dict(frequency_hz=7076000, band="40m")]:
            self.assertFalse(self.query("save", contact=contact(**changes))["duplicate"])

    def test_adif_and_export_scope(self):
        self.query("save", contact=contact())
        result = self.query("export", scope="new", token="first")
        self.assertEqual((result["count"], result["filename"]), (1, "K4-1.adi"))
        self.assertEqual(self.drive.files[0], (
            b"K4 FT8 log\r\n<ADIF_VER:5>3.1.6<PROGRAMID:6>K4 FT8<EOH>\r\n"
            b"<CALL:6>WB6XYZ<STATION_CALLSIGN:5>K2XYZ<GRIDSQUARE:4>CM88<MY_GRIDSQUARE:6>FN31AJ"
            b"<MODE:3>FT8<BAND:3>20m<FREQ:9>14.075430<QSO_DATE:8>20261211<TIME_ON:6>235945"
            b"<QSO_DATE_OFF:8>20261212<TIME_OFF:6>000015<RST_SENT:3>+03<RST_RCVD:3>-12<EOR>\r\n"))
        self.book = logbook.Logbook(self.folder, self.drive)
        self.assertEqual(self.query("list")["new"], 0)
        self.query("export", ok=False, scope="new", token="first")
        self.assertEqual(len(self.drive.files), 1)
        self.query("save", contact=contact(1, grid="", call="K1ABC/P", sent="-50", received="+49"))
        self.assertEqual(self.query("export", scope="new", token="first")["count"], 1)
        self.assertNotIn(b"<GRIDSQUARE:", self.drive.files[-1])
        self.assertIn(b"<CALL:7>K1ABC/P", self.drive.files[-1])
        self.assertEqual(self.query("export", scope="all", token="first")["count"], 2)
        self.assertEqual(self.drive.files[-1].count(b"<EOR>"), 2)
        self.assertEqual(self.query("list")["total"], 2)

    def test_failed_export_keeps_pending(self):
        self.drive.token = ""
        self.query("save", contact=contact())
        self.assertFalse(self.query("list")["usb"]["ready"])
        self.query("export", ok=False, scope="all", token="")
        self.drive.token = "second"
        self.query("export", ok=False, scope="all", token="first")
        self.drive.failure = RuntimeError("USB verification failed")
        failed = self.query("export", ok=False, scope="all", token="second")
        self.assertIn("verification failed", failed["text"])
        self.assertEqual(self.query("list")["new"], 1)
        self.drive.failure = None
        self.query("export", scope="new", token="second")
        self.assertEqual(self.query("list")["new"], 0)

    def test_ft4_reopens_an_ft8_log_and_exports_as_mfsk(self):
        self.query("save", contact=contact())
        self.query("export", scope="new", token="first")
        self.book = logbook.Logbook(self.folder, self.drive)
        # Same station, band and integer UTC start. The existing unique key
        # includes mode, so neither contact suppresses a different protocol.
        ft4 = contact(mode="FT4", frequency_hz=14081430)
        self.assertFalse(self.query("save", contact=ft4)["duplicate"])
        self.assertTrue(self.query("save", contact=ft4)["duplicate"])
        page = self.query("list")
        self.assertEqual((page["total"], page["new"]), (2, 1))
        self.assertEqual(page["rows"], [ft4, contact()])
        self.assertEqual(self.query("export", scope="new", token="first")["count"], 1)
        data = self.drive.files[-1]
        self.assertIn(b"<MODE:4>MFSK<SUBMODE:3>FT4<BAND:3>20m<FREQ:9>14.081430", data)
        self.assertIn(b"<QSO_DATE:8>20261211<TIME_ON:6>235945<QSO_DATE_OFF:8>20261212<TIME_OFF:6>000015", data)
        self.assertNotIn(b"<MODE:3>FT4", data)
        self.assertEqual(self.query("export", scope="all", token="first")["count"], 2)
        mixed = self.drive.files[-1]
        self.assertEqual(mixed.count(b"<MODE:3>FT8"), 1)
        self.assertEqual(mixed.count(b"<SUBMODE:"), 1)
        self.assertEqual(mixed.count(b"<MODE:4>MFSK<SUBMODE:3>FT4"), 1)
        self.assertEqual(self.query("list")["new"], 0)

    def test_export_verified_but_internal_update_failed(self):
        self.query("save", contact=contact())
        with self.book.database() as db:
            db.execute("""CREATE TRIGGER fail_update BEFORE UPDATE ON contacts
                          BEGIN SELECT RAISE(ABORT, 'write failed'); END""")
        failed = self.query("export", ok=False, scope="new", token="first")
        self.assertIn("K4-1.adi verified", failed["text"])
        self.assertEqual(len(self.drive.files), 1)
        self.assertEqual(self.query("list")["new"], 1)

    def test_clear_requires_current_snapshot(self):
        self.query("save", contact=contact())
        before = self.query("list")
        self.query("clear", ok=False)
        self.query("save", contact=contact(1))
        self.query("clear", ok=False, revision=before["revision"])
        unexported = self.query("list")
        self.query("export", scope="all", token="first")
        self.query("clear", ok=False, revision=unexported["revision"])
        current = self.query("list")
        self.assertEqual(current["total"], 2)
        self.assertEqual(self.query("clear", revision=current["revision"])["count"], 2)
        self.assertEqual(self.query("list")["rows"], [])
        self.assertEqual(len(self.drive.files), 1)
        self.query("save", contact=contact(2))
        self.query("clear", ok=False, revision=before["revision"])
        self.assertEqual(self.query("list")["new"], 1)

    def test_parallel_displays(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            replies = list(pool.map(lambda i: self.query("save", contact=contact(i % 3)), range(12)))
        self.assertEqual(sum(not reply["duplicate"] for reply in replies), 3)
        self.assertEqual(self.query("list")["total"], 3)

    def test_saves_during_export_remain_pending(self):
        started, resume = threading.Event(), threading.Event()
        write = self.drive.export

        def blocked(data, token):
            started.set()
            self.assertTrue(resume.wait(5))
            return write(data, token)

        self.drive.export = blocked
        self.query("save", contact=contact())
        rev = self.query("list")["revision"]
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(self.query, "export", scope="all", token="first")
            try:
                self.assertTrue(started.wait(3))
                self.query("clear", ok=False, revision=rev)
                self.query("export", ok=False, scope="new", token="first")
                self.query("save", contact=contact(1))
                self.assertEqual(self.query("list")["new"], 2)
            finally:
                resume.set()
            self.assertEqual(result.result()["count"], 1)
        self.assertEqual(self.query("list")["new"], 1)
        self.assertEqual(self.query("export", scope="new", token="first")["count"], 1)
        self.assertNotIn(b"235945", self.drive.files[-1])

    def test_invalid_requests_do_not_create_or_change_log(self):
        for changes in [dict(call="CQ"), dict(grid="ZY14"), dict(my_grid=""), dict(practice=True),
                        dict(call="K2XYZ"), dict(mode="MFSK"), dict(start_utc=0), dict(end_utc=1),
                        dict(mode="FT4", practice=True), dict(mode="FT4", start_utc=1.5),
                        dict(start_utc=True), dict(sent="-51"), dict(received="+50"), dict(received=""),
                        dict(frequency_hz=7076000), dict(band=""), dict(station="K2XYZ<EOR>")]:
            with self.subTest(changes=changes):
                self.query("save", ok=False, contact=contact(**changes))
        self.assertFalse(self.folder.exists())
        self.query("save", contact=contact())
        self.query("list", ok=False, offset=-1)
        self.query("export", ok=False, scope="unknown", token="first")
        self.query("unknown", ok=False)
        self.assertEqual(self.query("list")["rows"], [contact()])

    def test_preserve_unreadable_database(self):
        self.folder.mkdir(mode=0o700)
        database = self.folder / "logbook.sqlite"
        database.write_bytes(b"corrupt fixture" * 80)
        self.query("save", ok=False, contact=contact())
        self.query("clear", ok=False, revision="0-0-0")
        self.assertEqual(database.read_bytes(), b"corrupt fixture" * 80)

    def test_unavailable_directory(self):
        self.folder.write_bytes(b"occupied")
        self.query("save", ok=False, contact=contact())
        self.assertEqual(self.folder.read_bytes(), b"occupied")

    @unittest.skipUnless(os.name == "posix" and os.geteuid() != 0, "Requires unprivileged Linux user")
    def test_read_only_directory(self):
        self.query("save", contact=contact())
        self.folder.chmod(0o500)
        try:
            self.query("save", ok=False, contact=contact(1))
            self.assertEqual(self.query("list")["rows"], [contact()])
        finally:
            self.folder.chmod(0o700)
        self.assertFalse(self.query("save", contact=contact(1))["duplicate"])

    @unittest.skipUnless(os.name == "posix", "Linux path permissions")
    def test_private_storage(self):
        self.folder.mkdir(mode=0o700)
        self.folder.chmod(0o755)
        self.query("list", ok=False)
        self.folder.chmod(0o700)
        target = self.folder.parent / "outside"
        (self.folder / "logbook.sqlite").symlink_to(target)
        self.query("save", ok=False, contact=contact())
        self.assertFalse(target.exists())

    @unittest.skipUnless(hasattr(asyncio, "start_unix_server"), "Linux Unix socket")
    def test_socket(self):
        path = self.folder.parent / "log.sock"

        async def request(payload):
            reader, writer = await asyncio.open_unix_connection(str(path))
            try:
                writer.write(payload + b"\n")
                await writer.drain()
                reply = await asyncio.wait_for(reader.readline(), 5)
                self.assertTrue(reply.endswith(b"\n"))
                return json.loads(reply)
            finally:
                writer.close()
                await writer.wait_closed()

        async def run():
            async with logbook.serve(path, directory=self.folder, usb=self.drive):
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                self.assertFalse((await request(b"bad"))["ok"])
                self.assertFalse((await request(b" " * 5000))["ok"])
                data = json.dumps(dict(op="save", contact=contact())).encode("ascii")
                self.folder.write_bytes(b"occupied")
                failed = await request(data)
                self.assertFalse(failed["ok"])
                self.assertIn("storage error", failed["text"])
                self.folder.unlink()
                self.assertTrue((await request(data))["ok"])
                self.assertEqual((await request(b'{"op":"list"}'))["rows"], [contact()])
            self.assertFalse(path.exists())

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main(verbosity=2)
