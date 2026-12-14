"""Offline FT8 band selection and controller arbitration checks. No radio I/O."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import live_tx as tx


class Panel:
    def __init__(self):
        self.responses = []

    def is_closing(self):
        return False

    def write(self, data):
        self.responses.append(json.loads(data))


class Receiver:
    def __init__(self):
        self.state = dict(FA="00014250000", BN="05", MD="2", DT="2", TQ="0")
        self.writes = []
        self.ignore = ""
        self.interrupt = False

    async def cat(self, keys, prefix=""):
        if prefix:
            self.writes.append(prefix)
        for command in prefix.strip(";").split(";"):
            if not command or command[:2] == self.ignore:
                continue
            if command.startswith("FA") and command[2:].isdigit() and len(command) == 13:
                self.state.update(FA=command[2:], MD="1", DT="2")  # Recalled LSB.
                if self.interrupt:
                    self.state["TQ"] = "1"
            elif command in ("MD6", "DT0"):
                self.state[command[:2]] = command[2:]
            else:
                raise AssertionError(command)
        return {key: self.state[key] for key in keys}


class Bands(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.server = tx.Server(Path(folder.name))
        self.radio = Receiver()
        replace = patch.object(tx, "raw_cat", self.radio.cat)
        replace.start()
        self.addCleanup(replace.stop)

    async def request(self, band="auto"):
        panel = Panel()
        await self.server.handle(panel, dict(op="ft8_tune", band=band, request_id=43,
                                             dial_hz=7074000))  # Intentionally stale UI.
        result, = panel.responses
        self.assertEqual(result["type"], "ft8_tune")
        self.assertEqual(result["request_id"], 43)
        self.assertEqual(result["bands"], tx.FT8_MENU)
        return result

    def test_every_native_band_and_mode_recall(self):
        channels = [50313, 28074, 24915, 21074, 18100, 14074, 10136, 7074, 5357, 3573, 1840]
        self.assertEqual([k * 1000 for k in channels], list(tx.FT8_DIALS.values()))
        self.assertEqual(list(tx.FT8_DIALS), [name for lo, hi, name in reversed(tx.BANDS)])
        for name, target in tx.FT8_DIALS.items():
            with self.subTest(band=name):
                result = asyncio.run(self.request(name))
                self.assertTrue(result["ok"])
                self.assertEqual((result["band"], result["dial_hz"]), (name, target))
                self.assertEqual(self.radio.writes, [f"FA{target:011d};", "MD6;DT0;"])
                self.radio.writes.clear()
                self.assertEqual(asyncio.run(self.request()), result)
                self.assertFalse(self.radio.writes)

    def test_ft4_dials_and_shared_sixty(self):
        def select(band,mode):
            panel=Panel()
            asyncio.run(self.server.handle(panel,dict(op="ft8_tune", band=band, mode=mode, request_id=44)))
            return panel.responses[0]
        self.assertEqual(list(tx.FT4_DIALS.values()),
                         [50318000,28180000,24919000,21140000,18104000,14080000,10140000,7047500,5357000,3575000])
        for band,hz in tx.FT4_DIALS.items():
            reply=select(band,"FT4")
            self.assertTrue(reply["ok"])
            self.assertEqual((reply["mode"],reply["dial_hz"],reply["bands"]),("FT4",hz,tx.FT4_MENU))
            self.assertEqual(tx.read_mode(self.server.root,hz),"FT4")
            self.assertEqual(select("auto","auto")["mode"],"FT4")
        select("60m","FT4")
        self.radio.writes.clear()
        self.assertEqual(tx.read_mode(self.server.root,5357000),"FT4")
        self.assertEqual(select("60m","FT8")["mode"],"FT8")
        self.assertEqual(tx.read_mode(self.server.root,5357000),"FT8")
        self.assertFalse(select("160m","FT4")["ok"])
        self.assertFalse(select("20m","FT5")["ok"])
        self.assertFalse(self.radio.writes)

    def test_auto_uses_actual_receiver_and_does_not_repeat(self):
        result = asyncio.run(self.request())
        self.assertEqual((result["band"], result["dial_hz"]), ("20m", 14074000))
        self.assertEqual(self.radio.writes, ["FA00014074000;", "MD6;DT0;"])
        self.radio.writes.clear()
        self.assertTrue(asyncio.run(self.request())["ok"])
        self.assertFalse(self.radio.writes)
        for mode, sub in [("6", "1"), ("9", "0"), ("2", "0")]:
            self.radio.state.update(MD=mode, DT=sub)
            self.assertTrue(asyncio.run(self.request())["ok"])
            self.assertEqual(self.radio.writes.pop(), "MD6;DT0;")
            self.assertFalse(self.radio.writes)

    def test_no_automatic_general_coverage_or_transverter_tuning(self):
        self.radio.state.update(FA="00010000000")
        self.assertFalse(asyncio.run(self.request())["ok"])
        self.radio.state.update(FA="00014250000", BN="16")
        self.assertFalse(asyncio.run(self.request())["ok"])
        for invalid in ("20m;", "Auto", "2m", [], 14074000, None):
            self.assertFalse(asyncio.run(self.request(invalid))["ok"])
        self.assertFalse(self.radio.writes)

    def test_busy_and_transmitting_radios_unchanged(self):
        self.radio.state["TQ"] = "1"
        self.assertFalse(asyncio.run(self.request())["ok"])
        self.radio.state["TQ"] = "0"
        for marker in ("practice-tx.lock", "live-ptt-owner.json"):
            path = self.server.root / marker
            path.touch()
            self.assertFalse(asyncio.run(self.request())["ok"])
            path.unlink()
        owner = self.server.owner = object()
        self.assertFalse(asyncio.run(self.request())["ok"])
        self.assertIs(owner, self.server.owner)
        self.assertFalse(self.radio.writes)

    def test_dial_and_mode_must_be_verified(self):
        self.radio.ignore = "FA"
        self.assertFalse(asyncio.run(self.request())["ok"])
        self.assertEqual(self.radio.writes, ["FA00014074000;"])
        self.radio.ignore = "DT"
        self.assertFalse(asyncio.run(self.request())["ok"])
        self.assertFalse(self.server.tuning)
        self.radio.ignore = ""
        self.radio.interrupt = True
        self.assertFalse(asyncio.run(self.request("40m"))["ok"])
        self.assertEqual(self.radio.writes[-1], "FA00007074000;")

    def test_second_display_cannot_tune_or_arm_in_parallel(self):
        async def run():
            started = asyncio.Event()
            release = asyncio.Event()
            async def pending(keys, prefix=""):
                started.set()
                await release.wait()
                raise tx.Fault("No receiver")
            with patch.object(tx, "raw_cat", pending):
                task = asyncio.create_task(self.request())
                await started.wait()
                self.assertFalse((await self.request("40m"))["ok"])
                for op in ("arm", "calibrate"):
                    with self.assertRaisesRegex(tx.Fault, "tuning"):
                        await self.server.handle(Panel(), dict(op=op, dial_hz=14074000))
                self.assertIsNone(self.server.owner)
                release.set()
                self.assertFalse((await task)["ok"])
                self.assertFalse(self.server.tuning)
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
