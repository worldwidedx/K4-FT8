"""Offline K4 FT8 TX service regression. All transport calls use an in-memory radio."""
import asyncio
import contextlib
import json
import os
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import live_tx as tx

ORIGINAL_RADIO = tx.Radio


class LCD:
    def __init__(self):
        self.events = []
        self.transport = self

    def get_write_buffer_size(self):
        return 0

    def is_closing(self):
        return False

    def write(self, data):
        self.events.append(json.loads(data))


class K4:
    def __init__(self):
        self.values = dict(FA="00014074000", MD="6", DT="0", FT="0", XT="0", TQ="0", TS="0",
                           MG="061", CP="020", LI="0000001", TE="+06-12-08-06+02+10+14+16")
        self.commands = []
        self.cross_commands = []
        self.releases = 0
        self.rf = self.frames = 0
        self.silent = 0
        self.audio_keys = True
        self.requested = False
        self.owner_disagrees = False
        self.meter = 4
        self.idle_alc = 0
        self.report_test_ptt = True
        self.test_tone_accepted = False
        self.first_test_audio = None
        self.first_live_audio = self.last_live_audio = None
        self.gains = []
        self.inhibit_receive = False
        self.inhibit_key = False
        self.disconnect = False

    def command(self, cmd):
        self.commands.append((cmd, self.values["TS"]))
        for item in cmd.split(";"):
            if item == "TX":
                self.requested = True
                self.key_at = time.monotonic()
                if not self.inhibit_key and not self.audio_keys:
                    self.values["TQ"] = "1"
            elif item == "RX":
                if self.requested:
                    self.unkey_at = time.monotonic()
                self.requested = False
                self.test_tone_accepted = False
                self.releases += 1
                if not self.inhibit_receive:
                    self.values["TQ"] = "0"
            elif item in ("TS0", "TS1"):
                self.values["TS"] = item[2:]

    async def cat(self, keys, prefix=""):
        if prefix:
            self.cross_commands.append(prefix)
            self.command(prefix)
        return {k: self.values[k] for k in keys}

    def remote(self, root):
        radio = self

        class Remote:
            def __init__(self):
                self.meters = []
                self.closed = False
                self.inhibit = None
                self.error_code = None

            @property
            def format_time(self):
                return time.monotonic()

            @property
            def test_status(self):
                return radio.values["TS"]

            async def open(self):
                pass

            async def confirm_receiver(self):
                pass

            async def cross(self, keys, prefix=""):
                return await radio.cat(keys,prefix)

            async def owner_state(self):
                tq = "0" if radio.owner_disagrees else radio.values["TQ"]
                return dict(TQ=tq, BG="00"+tq, IF=tq, TS=radio.values["TS"])

            def check(self):
                if radio.disconnect:
                    raise tx.Fault("fake 9205 disconnected")

            async def command(self, cmd):
                self.check()
                radio.command(cmd)
                if "TM;" in cmd and radio.meter is not None:
                    alc = radio.meter if radio.test_tone_accepted or radio.values["TS"] == "0" else radio.idle_alc
                    self.meters.append((time.monotonic(), alc, 0, radio.rf))

            async def audio(self, pcm, gain, previous):
                self.check()
                if gain == 0:
                    assert not any(pcm) and radio.requested
                    radio.silent += 1
                    if radio.values["TS"] == "0" and radio.audio_keys and not radio.inhibit_key:
                        radio.values["TQ"] = "1"
                    return
                if radio.values["TS"] == "1":
                    assert radio.requested and radio.silent == 0 and any(pcm)
                    if radio.first_test_audio is None:
                        radio.first_test_audio = (time.monotonic() - radio.key_at, list(pcm[:9]))
                    radio.gains.append(gain)
                    if not radio.inhibit_key:
                        radio.test_tone_accepted = True
                        if radio.report_test_ptt:
                            radio.values["TQ"] = "1"
                else:
                    assert radio.requested and radio.silent == 0
                    if radio.audio_keys and not radio.inhibit_key:
                        radio.values["TQ"] = "1"
                    if radio.first_live_audio is None:
                        radio.first_live_audio = (time.monotonic(), list(pcm))
                    radio.last_live_audio = list(pcm)
                assert len(pcm) == 240 and 0 < gain <= .5
                radio.frames += 1

            async def close(self):
                self.closed = True

        return Remote()


class Clock:
    def __init__(self):
        # Anchor the simulated radio once. Host clock resyncs during long
        # WSL runs must not inject extra jumps into the simulated slots.
        # test_clock_jump still deliberately changes the UTC offset.
        self.epoch = time.time() - time.monotonic()
        self.offset = 0

    def time(self):
        return self.epoch + self.monotonic() + self.offset

    def monotonic(self):
        return time.monotonic()


class TestClockStatus(unittest.IsolatedAsyncioTestCase):
    async def test_only_read_local_status(self):
        for code, output, expected in ((0, b"yes\n", True), (0, b"no\n", False),
                                       (1, b"yes\n", False), (0, b"", False)):
            process = Mock(returncode=code, communicate=AsyncMock(return_value=(output, None)))
            with self.subTest(code=code, output=output), patch.object(
                    asyncio, "create_subprocess_exec", return_value=process) as start:
                self.assertIs(await tx.clock_synced(), expected)
                start.assert_awaited_once_with("timedatectl", "show", "-p", "NTPSynchronized", "--value",
                                               stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)

    async def test_unavailable_or_stalled_sync_service(self):
        with patch.object(asyncio, "create_subprocess_exec", side_effect=FileNotFoundError):
            self.assertFalse(await tx.clock_synced())
        process = Mock(returncode=None, communicate=asyncio.Event().wait, wait=AsyncMock())
        with patch.object(asyncio, "create_subprocess_exec", return_value=process):
            self.assertFalse(await asyncio.wait_for(tx.clock_synced(), 2))
        process.kill.assert_called_once()
        process.wait.assert_awaited_once()


class TestTransmit(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.server = tx.Server(self.root)
        self.radio, self.lcd = K4(), LCD()
        self.clock = Clock()
        self.entered = dict(dial_hz=14074000, call="K2XYZ", grid="EM10AA")
        tx.write_json(self.root / "practice-settings.json",
                      dict(schemaVersion=1, station=dict(call="K2XYZ", grid="EM10AA"),
                           practiceCalibrations={"20m":dict(kind="simulated", driveDb=-21)}))
        async def synced():
            return True
        async def waveform(root, hz, message, mode):
            return [1200] * (tx.FT4_SAMPLES if mode=="FT4" else tx.SAMPLES)
        self.stack = contextlib.ExitStack()
        for key, val in dict(Radio=self.radio.remote, raw_cat=self.radio.cat, clock_synced=synced,
                             encode=waveform, time=self.clock).items():
            self.stack.enter_context(patch.object(tx, key, val))
        self.keepalive = asyncio.ensure_future(self.pings())

    async def asyncTearDown(self):
        if self.server.owner:
            await self.server.owner.stop()
        self.keepalive.cancel()
        await asyncio.gather(self.keepalive, return_exceptions=True)
        self.stack.close()
        self.tmp.cleanup()

    async def pings(self):
        while True:
            await self.server.handle(self.lcd, {"op":"ping"})
            await asyncio.sleep(.2)

    async def command(self, op, **fields):
        await self.server.handle(self.lcd, dict(self.entered, op=op, **fields))

    async def wait(self, state, timeout=5):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            for e in self.lcd.events:
                if e["state"] == state:
                    return e
            await asyncio.sleep(.025)
        self.fail("Missing %s: %r (commands %r)" % (state, self.lcd.events, self.radio.commands[-10:]))

    def real_cal(self):
        tx.save_cal(self.root, "20m", {k:self.radio.values[k] for k in ("MG","CP","LI","TE")}, 1/32)

    async def arm(self, elapsed=-2.2, **fields):
        self.real_cal()
        # Keep 15-second UTC boundaries while placing the clock inside or before this slot.
        now = self.clock.time()
        self.slot = (int(now) // 15 + 1) * 15
        self.clock.offset += self.slot + elapsed - now
        await self.command("arm", **fields)
        await self.wait("armed")

    async def queue(self):
        await self.command("send", utc=self.slot, hz=1500, message="CQ K2XYZ EM10")
        await self.wait("queued")

    async def test_offline_clock_is_advisory_once_per_arm(self):
        with patch.object(tx, "clock_synced", return_value=False) as check:
            await self.arm(elapsed=9.5)
            self.assertIs((await self.wait("armed"))["utc_synced"], False)
            self.assertEqual(self.radio.frames, 0)
            await self.queue()
            await self.wait("sent", 6)
            check.assert_awaited_once_with()
        self.assertEqual(self.radio.values["TQ"], "0")
        self.assertIsNotNone(self.server.owner)

    async def test_ft4_no_sync_status_still_sends(self):
        with patch.object(tx, "clock_synced", return_value=False) as check:
            burst = await self.late_burst(ft4=True)
            await self.command("send", **burst)
            self.assertEqual((await self.wait("sent"))["utc"], burst["utc"])
            check.assert_awaited_once_with()
        self.assertEqual(self.radio.values["TQ"], "0")

    async def test_ft4_half_slot_and_timing(self):
        self.entered.update(dial_hz=14080000, mode="FT4", operation_id=42)
        self.radio.values.update(FA="00014080000")
        self.real_cal()
        now=self.clock.time()
        self.slot=int(now//15)*15+22.5
        self.clock.offset+=self.slot-1.5-now
        await self.command("arm")
        await self.wait("armed")
        await self.command("send", utc=self.slot, hz=1500, message="CQ K2XYZ EM10", exchange_id=5)
        sending=await self.wait("sending")
        await self.command("tx_offset", utc=self.slot, hz=1760, exchange_id=5)
        final=await self.wait("sent",7)
        self.assertEqual((sending["utc"],final["utc"],final["hz"]),(self.slot,self.slot,1760))
        self.assertLess(sending["skipped_samples"],.08*tx.RATE)
        self.assertEqual(self.radio.frames,(tx.FT4_SAMPLES-sending["skipped_samples"]+tx.FRAME-1)//tx.FRAME)
        self.assertAlmostEqual(self.radio.first_live_audio[0]+self.server.owner.anchor, self.slot+.30,delta=.08)
        self.assertEqual(self.radio.values["TQ"],"0")

    async def test_ft4_wrong_mode_not_keyed(self):
        await self.arm()
        await self.command("send",utc=self.slot,mode="FT4",hz=1500,message="CQ K2XYZ EM10")
        self.assertIn("mode", (await self.wait("error"))["text"])
        self.assertFalse(any("TX;" in cmd for cmd, _ in self.radio.commands))

    async def test_full_message(self):
        await self.arm()
        await self.queue()
        await self.wait("sent", 19)
        skipped = (await self.wait("sending"))["skipped_samples"]
        self.assertLess(skipped, .080 * tx.RATE)
        self.assertEqual(self.radio.frames, (tx.SAMPLES - skipped + tx.FRAME - 1) // tx.FRAME)
        self.assertEqual(self.radio.silent, 0)
        self.assertGreaterEqual(self.radio.first_live_audio[0] - self.radio.key_at, .5)
        self.assertEqual(self.radio.values["TQ"], "0")
        self.assertNotIn(("TS1;", "0"), self.radio.commands)
        self.assertFalse((self.root / "live-ptt-owner.json").exists())

    async def test_offset_during_cq_preserves_original_utc_audio_and_single_key(self):
        await self.arm(elapsed=8.5, operation_id=5)
        async def waveform(root, hz, message, mode):
            self.assertEqual(message, "CQ K2XYZ EM10")
            return [hz] * tx.SAMPLES
        tag = dict(utc=self.slot, operation_id=5, exchange_id=11)
        with patch.object(tx, "encode", waveform):
            await self.command("send", hz=1250, message="CQ K2XYZ EM10", **tag)
            await self.wait("queued")
            await self.command("tx_offset", hz=1460, **tag)
            sent_start = await self.wait("sending")
            self.assertEqual(self.radio.first_live_audio[1][-1], 1460)
            for key in ("utc", "operation_id", "exchange_id"):
                await self.command("tx_offset", hz=1880, **dict(tag, **{key:tag[key]-1}))
            await self.server.handle(LCD(), dict(self.entered, op="tx_offset", hz=1780, **tag))
            self.assertEqual(self.server.owner.audio.wanted, 1460)
            await self.command("tx_offset", hz=2200, **tag)
            await self.command("tx_offset", hz=2450, **tag)
            await asyncio.sleep(.1)
            self.assertEqual(self.radio.last_live_audio[-1], 2450)
            self.assertEqual(self.radio.values["TQ"], "1")
            sent = await self.wait("sent", 6)
            self.assertEqual((sent["utc"], sent["hz"]), (self.slot, 2450))
            self.assertEqual(self.radio.frames, (tx.SAMPLES-sent_start["skipped_samples"]+tx.FRAME-1)//tx.FRAME)
            self.assertEqual(sum("TX;" in c for c, _ in self.radio.commands), 1)
            self.assertEqual(self.radio.values["TQ"], "0")
            await self.command("tx_offset", hz=2210, **tag)
            self.assertIsNone(self.server.owner.audio)
            self.assertIsNone(self.server.owner.next_send)

    async def test_offset_frame_alignment_and_encoder_failure(self):
        errors = []
        audio = tx.BurstAudio(self.root, dict(utc=120, hz=1500, message="CQ K2XYZ EM10"),
                              lambda *args: errors.append(args))
        async def wave(root, hz, message, mode):
            if hz==3000:
                raise tx.Fault("Test failure")
            return [hz + i for i in range(1200)]
        with patch.object(tx, "encode", wave):
            await audio.prepare()
            audio.move(2000)
            await audio.worker
            changed = audio.frame(480, False)
            self.assertEqual([changed[i] for i in [0,59,60,119,239]], [1980,0,0,2599,2719])
            audio.move(3000)
            await audio.worker
            self.assertEqual(errors[0][:2], (120,3000))
            self.assertEqual(audio.frame(720,False)[0],2720)
            self.assertEqual(audio.hz,2000)
            await audio.close()

    async def test_offset_invalid_and_halt_while_rerendering(self):
        await self.arm(elapsed=8.5, operation_id=5)
        tag=dict(utc=self.slot, operation_id=5, exchange_id=1)
        await self.command("send", hz=1300, message="CQ K2XYZ EM10", **tag)
        await self.wait("sending")
        for invalid in (-5, 3250, True, "1500"):
            await self.command("tx_offset", hz=invalid, **tag)
            event=self.lcd.events.pop()
            self.assertEqual((event["type"],event["ok"]),("tx_offset",False))
        waiting=asyncio.Event()
        async def blocked(root, hz, message, mode):
            waiting.set()
            await asyncio.sleep(30)
        with patch.object(tx,"encode",blocked):
            await self.command("tx_offset",hz=1245,**tag)
            await asyncio.wait_for(waiting.wait(),1)
            worker=self.server.owner.audio.worker
            await self.command("cancel_exchange",operation_id=5,exchange_id=1)
            await self.wait("exchange_halted")
            self.assertTrue(worker.cancelled())
            self.assertEqual(self.radio.values["TQ"],"0")

    async def test_current_slot_reply_keeps_utc_audio_position(self):
        await self.arm(elapsed=9.5)
        source = [i % 16381 + 100 for i in range(tx.SAMPLES)]
        async def waveform(root, hz, message, mode):
            return source.copy()
        requested = time.monotonic()
        with patch.object(tx, "encode", waveform):
            await self.command("send", utc=self.slot, hz=1500, message="KN4ABC K2XYZ EM10")
            sent = await self.wait("sent", 6)
        event = await self.wait("sending")
        self.assertEqual((event["message"], sent["utc"]), ("KN4ABC K2XYZ EM10", self.slot))
        skipped = event["skipped_samples"]
        slot = self.slot - self.server.owner.anchor
        at, first = self.radio.first_live_audio
        self.assertLess(self.radio.key_at - requested, .4)
        self.assertGreaterEqual(at - self.radio.key_at, .5)
        self.assertLess(abs((at - slot - tx.AUDIO_OFFSET) * tx.RATE - skipped), .08 * tx.RATE)
        self.assertGreater(skipped, 9 * tx.RATE)
        self.assertEqual(first[0], 0)
        self.assertEqual(first[60:], source[skipped + 60:skipped + tx.FRAME])
        remaining = (tx.SAMPLES - skipped) % tx.FRAME or tx.FRAME
        self.assertEqual(self.radio.last_live_audio[:remaining], source[-remaining:])
        self.assertEqual(self.radio.last_live_audio[remaining:], [0] * (tx.FRAME - remaining))
        end = slot + tx.AUDIO_OFFSET + tx.SAMPLES / tx.RATE
        self.assertGreaterEqual(self.radio.unkey_at, end)
        self.assertLess(self.radio.unkey_at - end, .4)

    async def test_ui_stop_reason_distinguishes_operator_exit_and_receiver_faults(self):
        for operation, reason in enumerate(("Operator disabled TX", "Left FT8/FT4",
                                            "Receiver audio sequence gap", "Receiver clock or audio jump",
                                            "Receiver 9205 connection lost"), 1):
            self.entered["operation_id"] = operation
            self.lcd.events.clear()
            await self.arm()
            await self.command("halt", reason=reason)
            event = await self.wait("stopped")
            self.assertEqual(event["text"], reason)
            last = json.loads((self.root / "live-tx-history.json").read_text())[-1]
            self.assertEqual((last["operation_id"], last["text"]), (operation, reason))
            self.assertIsNone(self.server.owner)
            self.assert_never_keyed()

    async def test_current_slot_key_window_expires_during_encode(self):
        await self.arm(elapsed=10.9)
        async def slow_encode(root, hz, message, mode):
            await asyncio.sleep(.4)
            return [100] * tx.SAMPLES
        with patch.object(tx, "encode", slow_encode):
            await self.command("send", utc=self.slot, hz=1500, message="KN4ABC K2XYZ EM10")
            await self.wait("error")
        self.assertEqual(self.radio.frames, 0)
        self.assertFalse(any("TX;" in cmd for cmd, _ in self.radio.commands))

    async def late_burst(self, ft4=False):
        self.entered["operation_id"] = 41
        if ft4:
            self.entered.update(dial_hz=14080000, mode="FT4")
            self.radio.values.update(FA="00014080000")
        await self.arm(elapsed=10.5 if ft4 else 9)
        if ft4:
            self.slot += 7.5  # three seconds into an odd period
        self.lcd.events.clear()
        return dict(utc=self.slot, exchange_id=5, hz=1500, message="KN4ABC K2XYZ EM10")

    async def delayed_encode(self, root, hz, message, mode):
        # Fast-forward simulated work, keeping UTC and monotonic time aligned.
        self.clock.offset += 3
        self.server.owner.anchor += 3
        return [100] * (tx.FT4_SAMPLES if mode == "FT4" else tx.SAMPLES)

    def assert_never_keyed(self):
        self.assertEqual((self.radio.frames, self.radio.releases), (0, 0))
        self.assertFalse(any("TX;" in cmd for cmd, _ in self.radio.commands))
        self.assertFalse((self.root / "live-ptt-owner.json").exists())

    async def test_expired_during_encode_retires_only_tagged_exchange(self):
        burst = await self.late_burst()
        owner = self.server.owner
        with patch.object(tx, "encode", self.delayed_encode):
            await self.command("send", **burst)
            event = await self.wait("exchange_halted")
        self.assertTrue(event["missed_slot"])
        self.assertEqual((event["operation_id"], event["exchange_id"]), (41, 5))
        self.assertEqual([e["state"] for e in self.lcd.events], ["queued", "exchange_halted"])
        self.assertIs(owner, self.server.owner)
        self.assertFalse(owner.radio.closed)
        self.lcd.events.clear()
        await self.command("send", **burst)  # delayed replay of the missed exchange
        await self.command("status")
        self.assertEqual([e["state"] for e in self.lcd.events], ["armed"])
        self.assertIsNone(owner.next_send)
        self.assertIsNone(owner.audio)
        await self.command("send", **dict(burst, utc=self.slot + 30, exchange_id=6))
        self.assertEqual((await self.wait("queued"))["exchange_id"], 6)
        await self.command("cancel_exchange", exchange_id=6)
        self.assertNotIn("missed_slot", await self.wait("exchange_halted"))
        self.assert_never_keyed()

    async def test_ft4_expired_during_readback_confirms_both_rx_paths(self):
        burst = await self.late_burst(ft4=True)
        owner = self.server.owner
        original = owner.radio.owner_state
        checks = []
        async def slow_readback():
            if not checks:
                self.clock.offset += 2
                owner.anchor += 2
            checks.append(True)
            return await original()
        owner.radio.owner_state = slow_readback
        await self.command("send", **burst)
        event = await self.wait("exchange_halted")
        self.assertTrue(event["missed_slot"])
        self.assertIn("FT4", event["text"])
        self.assertGreaterEqual(len(checks), 3)  # pre-key, two RX confirmations
        self.assertIs(owner, self.server.owner)
        self.assert_never_keyed()

    async def test_operator_halt_wins_race_with_missed_slot_confirmation(self):
        burst = await self.late_burst()
        checking, resume = asyncio.Event(), asyncio.Event()
        confirm = tx.receive_confirmed
        async def pause_rx(*args):
            checking.set()
            await resume.wait()
            await confirm(*args)
        with patch.object(tx, "receive_confirmed", pause_rx), patch.object(tx, "encode", self.delayed_encode):
            await self.command("send", **burst)
            await asyncio.wait_for(checking.wait(), 2)
            try:
                await self.command("cancel_exchange", exchange_id=5)
                await self.command("send", **dict(burst, exchange_id=6, utc=self.slot+30))
                self.assertIsNone(self.server.owner.next_send)
            finally:
                resume.set()
            event = await self.wait("exchange_halted")
        self.assertNotIn("missed_slot", event)
        self.assertEqual(event["exchange_id"], 5)
        self.assertEqual([e["state"] for e in self.lcd.events], ["queued", "exchange_halted"])
        self.assert_never_keyed()

    async def test_expired_slot_still_stops_on_failed_receive_confirmation(self):
        burst = await self.late_burst(ft4=True)
        async def failed_rx(*args):
            raise tx.Fault("Receive was not confirmed")
        with patch.object(tx, "receive_confirmed", failed_rx), patch.object(tx, "encode", self.delayed_encode):
            await self.command("send", **burst)
            error = await self.wait("error")
        self.assertIn("Receive was not confirmed", error["text"])
        self.assertTrue(error["operation_ended"])
        self.assertIsNone(self.server.owner)
        self.assert_never_keyed()

    async def test_tagged_slot_already_missed_at_request_is_terminal(self):
        burst = await self.late_burst(ft4=True)
        await self.command("send", **dict(burst, utc=self.slot-7.5))
        self.assertTrue((await self.wait("error"))["operation_ended"])
        self.assertEqual([e["state"] for e in self.lcd.events], ["error"])
        self.assertIsNone(self.server.owner)
        self.assert_never_keyed()

    async def test_current_slot_refused_ptt_aborts_without_counting_a_send(self):
        await self.arm(elapsed=8)
        self.radio.inhibit_key = True
        await self.queue()
        await self.wait("error")
        self.assertEqual(self.radio.silent, 0)
        self.assertGreater(self.radio.frames, 0)
        self.assertLessEqual(self.radio.frames, 51)
        self.assertFalse(any(e["state"] in ("sending", "sent") for e in self.lcd.events))
        self.assertLess(self.radio.unkey_at - self.radio.first_live_audio[0], 1.15)
        self.assertEqual(self.radio.values["TQ"], "0")
        last = json.loads((self.root / "live-tx-history.json").read_text())[-1]
        self.assertEqual((last["state"], last["owner_tq"], last["tq"], last["forward"]), ("error", "0", "0", 0))
        self.assertEqual(last["audio_frames"], self.radio.frames)
        self.assertNotIn("K2XYZ", json.dumps(last))

    async def test_live_missing_meter_does_not_release_audio(self):
        await self.arm(elapsed=5)
        self.radio.meter = None
        await self.queue()
        await self.wait("error")
        self.assertEqual(self.radio.frames, 0)
        self.assertEqual(self.radio.values["TQ"], "0")

    async def test_conflicting_live_confirmation_stops_and_returns_to_receive(self):
        await self.arm(elapsed=7)
        self.radio.owner_disagrees = True
        await self.queue()
        error = await self.wait("error")
        self.assertIn("disagree",error["text"])
        self.assertLess(self.radio.frames, 40)
        self.assertFalse(any(e["state"] in ("sending", "sent") for e in self.lcd.events))
        self.assertEqual(self.radio.values["TQ"], "0")

    async def test_measured_calibration(self):
        await self.command("calibrate")
        await self.wait("calibrated", 8)
        self.assertEqual(self.radio.values["TS"], "0")
        self.assertEqual(self.radio.values["TQ"], "0")
        self.assertEqual(self.radio.silent, 0)
        delay, first_cycle = self.radio.first_test_audio
        self.assertGreaterEqual(delay, .5)
        self.assertEqual(first_cycle, [0,18535,26213,18535,0,-18535,-26213,-18535,0])
        self.assertEqual(self.radio.gains[0],1/32)
        self.assertIn(("TM1;TM;TX;", "1"),self.radio.commands)
        self.assertEqual(tx.calibrated(self.root,"20m"), 1/32)
        self.assertIsNone(tx.calibrated(self.root,"40m"))
        self.assertEqual([ts for cmd, ts in self.radio.commands if "TX;" in cmd], ["1"])
        self.assertIsNone(self.server.owner)

    async def test_measured_alc_without_ptt_echo(self):
        self.radio.report_test_ptt = False
        await self.command("calibrate")
        result = await self.wait("calibrated")
        self.assertEqual(result["last_calibration"]["alc"],4)
        self.assertEqual(tx.calibrated(self.root,"20m"),1/32)

    async def test_stale_alc_before_tone_is_not_a_measurement(self):
        self.radio.idle_alc = 4
        await self.command("calibrate")
        error = await self.wait("error")
        self.assertIn("before the TEST tone",error["text"])
        self.assertEqual(self.radio.frames,0)
        self.assertFalse((self.root / "live-calibrations.json").exists())

    async def test_faulty_calibration_preserves_profile(self):
        self.real_cal()
        before = (self.root / "live-calibrations.json").read_bytes()
        self.radio.rf = 1
        await self.command("calibrate")
        await self.wait("error")
        self.assertEqual((self.root / "live-calibrations.json").read_bytes(), before)
        self.assertEqual(self.radio.values["TS"], "0")
        self.assertEqual(self.radio.values["TQ"], "0")
        self.assertEqual(self.radio.frames,0)

    async def test_calibration_ignored_audio_stays_at_initial_gain(self):
        self.radio.inhibit_key = True
        await self.command("calibrate")
        failure = (await self.wait("error"))["last_calibration"]
        self.assertEqual(failure["tone_frames"],self.radio.frames)
        self.assertGreater(self.radio.frames,0)
        self.assertLessEqual(self.radio.frames,76)
        self.assertEqual(set(self.radio.gains),{1/32})
        self.assertEqual(self.radio.silent,0)
        self.assertEqual(self.radio.values["TS"],"0")
        self.assertFalse((self.root / "live-calibrations.json").exists())

    async def test_conflicting_key_indications_stop_test_tone(self):
        self.radio.owner_disagrees = True
        await self.command("calibrate")
        last = (await self.wait("error"))["last_calibration"]
        self.assertEqual((last["owner_tq"],last["tq"]),("0","1"))
        self.assertLess(self.radio.frames,30)
        self.assertEqual(set(self.radio.gains),{1/32})
        self.assertFalse((self.root / "live-calibrations.json").exists())
        self.assertEqual((self.radio.values["TQ"],self.radio.values["TS"]),("0","0"))

    async def test_altered_drive_settings_block_arming(self):
        self.real_cal()
        self.radio.values["MG"] = "065"
        await self.command("arm")
        await self.wait("error")
        self.assertFalse(any("TX;" in cmd for cmd, ts in self.radio.commands))

    async def test_failure_and_calibration_context_across_displays(self):
        self.real_cal()
        self.radio.inhibit_key = True
        await self.command("calibrate")
        error = await self.wait("error")
        self.assertEqual(error["stage"], "Start TEST tone")
        self.assertEqual(error["last_calibration"]["tq"], "0")
        self.assertEqual(error["last_calibration"]["owner_tq"], "0")
        self.assertNotIn("K2XYZ", self.server.attempt_path.read_text())
        next_service = tx.Server(self.root)
        second = LCD()
        query = {"op":"status", "dial_hz":14074000, "request_id":7}
        await next_service.handle(second, query)
        status = second.events[-1]
        self.assertEqual(status["last_calibration"], error["last_calibration"])
        self.assertEqual(status["calibration_state"], "measured")
        self.assertEqual((status["dial_hz"], status["request_id"]), (14074000, 7))
        self.radio.values["MG"] = "065"
        await next_service.handle(second, query)
        self.assertEqual(second.events[-1]["calibration_state"], "mismatch")
        self.assertFalse(second.events[-1]["calibrated"])
        query["dial_hz"] = 7074000
        await next_service.handle(second, query)
        self.assertEqual(second.events[-1]["calibration_state"], "missing")
        self.assertNotIn("last_calibration", second.events[-1])

    async def test_interrupted_attempt_reports_exact_stage_after_restart(self):
        op = tx.Operation(self.server,self.lcd,dict(self.entered,op="calibrate"))
        op.stage_cal("Verify receiver audio")
        recreated = tx.Server(self.root)
        await recreated.handle(self.lcd, dict(self.entered,op="status"))
        last = self.lcd.events[-1]["last_calibration"]
        self.assertEqual(last["state"], "error")
        self.assertEqual(last["stage"], "Verify receiver audio")
        self.assertEqual(self.lcd.events[-1]["calibration_state"],"missing")
        self.assertEqual(self.radio.releases,0)

    async def test_late_test_restore_waits_for_readback(self):
        marker = tx.Ownership(self.root)
        marker.set(restore_test=True)
        self.radio.values["TS"] = "1"
        base = self.radio.cat
        pending = None
        async def slow_cat(keys, prefix=""):
            nonlocal pending
            if prefix == "TS0;":
                self.assertIsNone(pending)
                pending = time.monotonic() + .18
                prefix = ""
            if pending and time.monotonic() >= pending:
                self.radio.values["TS"] = "0"
            return await base(keys, prefix)
        with patch.object(tx,"raw_cat",slow_cat):
            await marker.recover()
        self.assertFalse(marker.path.exists())
        self.assertEqual(self.radio.values["TS"],"0")

    async def test_primary_handshake_rejects_pre_negotiation_audio(self):
        # Use the production 9205 acknowledgement validator itself. The fixture's
        # transport is replaced in asyncSetUp, so use its original class here.
        r = ORIGINAL_RADIO(self.root)
        r.reader_task = asyncio.get_running_loop().create_future()
        r.dial = 14074000
        started = time.monotonic()
        r.opening = {"pid":os.getpid(),"at":started - .1, "confirmed_at":started}
        r.format_time = started
        path = self.root / "live-rx-ready.json"
        ack = {"pid":os.getpid(),"at":started - .05, "dial_hz":r.dial, "transition_at":started - .1}
        tx.write_json(path,ack)
        pending = asyncio.ensure_future(r.confirm_receiver())
        await asyncio.sleep(.04)
        self.assertFalse(pending.done())
        ack["at"] = time.monotonic()
        ack["transition_at"] -= 1
        tx.write_json(path,ack)
        await asyncio.sleep(.04)
        self.assertFalse(pending.done())
        ack["transition_at"] += 1
        tx.write_json(path,ack)
        await asyncio.wait_for(pending,.2)
        r.reader_task.cancel()

    async def test_save_requires_actual_measurement(self):
        await self.command("arm")
        await self.wait("error")
        self.assertFalse(any("TX;" in cmd for cmd, ts in self.radio.commands))
        self.assertEqual(self.radio.releases, 0)

    async def test_double_owner_and_stop(self):
        await self.arm()
        second = LCD()
        with self.assertRaisesRegex(tx.Fault, "Another"):
            await self.server.handle(second, dict(self.entered, op="calibrate"))
        await self.server.handle(second, {"op":"disarm"})
        await self.queue()
        await self.wait("sending")
        await self.command("halt")
        n = self.radio.frames
        await asyncio.sleep(.1)
        self.assertEqual(n, self.radio.frames)
        self.assertEqual(self.radio.values["TQ"], "0")
        self.assertFalse((self.root / "live-ptt-owner.json").exists())

    async def test_halt_during_tx_rearm_and_late_commands(self):
        self.real_cal()
        def move_to_reply_slot():
            now = self.clock.time()
            self.slot = (int(now) // 15 + 1) * 15
            self.clock.offset += self.slot + 8 - now
        move_to_reply_slot()
        await self.command("arm", operation_id=1)
        self.assertEqual((await self.wait("armed"))["operation_id"], 1)
        await self.command("send", operation_id=1, utc=self.slot, hz=1500, message="CQ K2XYZ EM10")
        await self.wait("sending")
        await self.command("halt", operation_id=1, reason="Halted by operator")
        stopped = await self.wait("stopped")
        self.assertEqual(stopped["operation_id"], 1)
        self.assertEqual(stopped["text"], "Halted by operator")
        history = json.loads((self.root / "live-tx-history.json").read_text())
        self.assertEqual(history[-1]["text"], "Halted by operator")
        self.assertIn(("RX;TM0;", "0"), self.radio.commands)
        self.assertNotIn("RX;", self.radio.cross_commands)
        self.assertFalse((self.root / "live-ptt-owner.json").exists())
        self.lcd.events.clear()
        move_to_reply_slot()
        await self.command("arm", operation_id=2)
        self.assertEqual((await self.wait("armed"))["operation_id"], 2)
        owner = self.server.owner
        for op in ("halt", "send", "disarm"):
            await self.command(op, operation_id=1)
            self.assertEqual(self.lcd.events[-1]["operation_id"], 1)
            self.assertIs(self.server.owner, owner)
            self.assertEqual(owner.state, "armed")
        await self.command("send", operation_id=2, utc=self.slot, hz=1500, message="CQ K2XYZ EM10")
        self.assertEqual((await self.wait("sent", 7))["operation_id"], 2)
        self.assertEqual([cmd for cmd, _ in self.radio.commands].count("RX;TM0;"), 2)
        self.assertNotIn("RX;", self.radio.cross_commands)
        self.assertEqual(self.radio.values["TQ"], "0")

    async def test_exchange_halt_before_send_and_before_slot(self):
        await self.arm(elapsed=-3, operation_id=7)
        owner = self.server.owner
        tag = dict(operation_id=7, exchange_id=1)
        burst = dict(utc=self.slot, hz=1200, message="N4ABC K2XYZ EM10")
        await self.command("cancel_exchange", **tag)
        await self.command("send", **tag, **burst)
        halted = await self.wait("exchange_halted")
        self.assertEqual((halted["operation_id"], halted["exchange_id"]), (7, 1))
        self.assertEqual(self.radio.releases, 0)
        self.lcd.events.clear()
        await self.command("send", **tag, **burst)  # Delayed after the cancel acknowledgment
        await self.command("send", operation_id=7, **burst)  # An untagged legacy replay
        self.assertIsNone(owner.next_send)
        tag["exchange_id"] = 2
        await self.command("send", **tag, **burst)
        self.assertEqual((await self.wait("queued"))["exchange_id"], 2)
        await self.command("cancel_exchange", **tag)
        await self.wait("exchange_halted")
        # Cross the scheduled deadline with a stable simulated UTC clock.
        self.clock.offset += 4
        owner.anchor += 4
        await asyncio.sleep(.3)
        self.assertIs(self.server.owner, owner)
        self.assertFalse(owner.radio.closed)
        self.assertEqual(self.radio.frames, 0)
        self.assertFalse(any("TX;" in cmd or "RX;" in cmd for cmd, _ in self.radio.commands))
        self.assertFalse(any(e["state"] in ("sending", "sent", "error") for e in self.lcd.events))
        # Accepted IPC command, before the operation loop can pick it up.
        self.lcd.events.clear()
        tag["exchange_id"] = 3
        await self.command("send", **tag, **burst)
        await self.command("cancel_exchange", **tag)
        await self.wait("exchange_halted")
        self.assertIsNone(owner.audio)
        self.assertFalse(any(e["state"] == "queued" for e in self.lcd.events))
        self.assertFalse(any("TX;" in cmd for cmd, _ in self.radio.commands))

    async def test_exchange_halt_keyed_then_select_different_station(self):
        await self.arm(elapsed=8, operation_id=5)
        owner = self.server.owner
        old = dict(operation_id=5, exchange_id=21)
        new = dict(operation_id=5, exchange_id=22)
        await self.command("send", utc=self.slot, hz=1300, message="N4ABC K2XYZ EM10", **old)
        self.assertEqual((await self.wait("sending"))["exchange_id"], 21)
        self.radio.inhibit_receive = True
        await self.command("cancel_exchange", **old)
        frames = self.radio.frames
        await asyncio.sleep(.24)
        self.assertFalse(any(e["state"] == "exchange_halted" for e in self.lcd.events))
        self.assertEqual(self.radio.frames, frames)
        await self.command("send", utc=self.slot, hz=1800, message="N3XYZ K2XYZ EM10", **new)
        self.assertIsNone(owner.next_send)  # No admission while waiting for the K4
        self.radio.inhibit_receive = False
        self.radio.values["TQ"] = "0"
        self.assertEqual((await self.wait("exchange_halted"))["exchange_id"], 21)
        self.assertEqual(self.radio.releases, 1)
        self.assertFalse((self.root / "live-ptt-owner.json").exists())
        self.lcd.events.clear()
        self.slot += 30
        advance = self.slot + 9.3 - self.clock.time()
        self.clock.offset += advance
        owner.anchor += advance
        await self.command("send", utc=self.slot, hz=1800, message="N3XYZ K2XYZ EM10", **new)
        await self.wait("queued")
        await self.command("cancel_exchange", **old)
        await self.command("send", utc=self.slot, hz=1300, message="N4ABC K2XYZ EM10", **old)
        sent = await self.wait("sent", 6)
        self.assertEqual((sent["exchange_id"], sent["message"]), (22, "N3XYZ K2XYZ EM10"))
        self.assertEqual((await self.wait("sending"))["exchange_id"], 22)
        self.assertIs(self.server.owner, owner)
        self.assertEqual(self.radio.releases, 2)
        # Waiting for this station's answer is still part of its exchange.
        await self.command("cancel_exchange", **new)
        await self.wait("exchange_halted")
        self.assertEqual(self.radio.releases, 2)
        await self.command("status")
        self.assertEqual(self.lcd.events[-1]["state"], "armed")
        await self.command("halt", operation_id=5)
        await self.wait("stopped")
        self.assertIsNone(self.server.owner)
        self.assertTrue(owner.radio.closed)

    async def test_exchange_halt_hardware_refuses_receive(self):
        await self.arm(elapsed=7, operation_id=1)
        tag = dict(operation_id=1, exchange_id=4)
        await self.command("send", utc=self.slot, hz=1300, message="N4ABC K2XYZ EM10", **tag)
        await self.wait("sending")
        self.radio.inhibit_receive = True
        async def verify_immediately(query=None, owner=None):
            if (await (query or tx.raw_cat)(("TQ",)))["TQ"] != "0":
                raise tx.Fault("Receive was not confirmed")
        with patch.object(tx, "receive_confirmed", verify_immediately):
            await self.command("cancel_exchange", **tag)
            fault = await self.wait("error")
        self.assertIn("Receive was not confirmed", fault["text"])
        self.assertEqual(fault["exchange_id"], 4)
        self.assertFalse(any(e["state"] == "exchange_halted" for e in self.lcd.events))
        self.assertTrue((self.root / "live-ptt-owner.json").is_file())
        self.assertIsNone(self.server.owner)
        self.radio.inhibit_receive = False
        await tx.Ownership(self.root).recover()

    async def test_exchange_halt_idle_hardware_fault_ends_operation(self):
        await self.arm(operation_id=19)
        await self.command("cancel_exchange", operation_id=19, exchange_id=12)
        await self.wait("exchange_halted")
        self.radio.disconnect = True
        fault = await self.wait("error")
        self.assertEqual((fault["operation_id"], fault["exchange_id"], fault["operation_ended"]),
                         (19, 12, True))
        self.assertIsNone(self.server.owner)

    async def test_exchange_halt_during_key_request_then_global_stop(self):
        await self.arm(elapsed=8, operation_id=6)
        tag = dict(operation_id=6, exchange_id=30)
        await self.command("send", utc=self.slot, hz=1300, message="N4ABC K2XYZ EM10", **tag)
        await self.wait("queued")
        async def key_requested():
            while not self.radio.requested:
                await asyncio.sleep(.01)
        await asyncio.wait_for(key_requested(), 2)
        await self.command("cancel_exchange", **tag)
        await self.command("halt", operation_id=6)
        stopped = await self.wait("stopped")
        self.assertTrue(stopped["operation_ended"])
        self.assertFalse(any(e["state"] in ("sent", "exchange_halted") for e in self.lcd.events))
        self.assertIsNone(self.server.owner)
        self.assertEqual((self.radio.frames, self.radio.values["TQ"]), (0, "0"))
        self.assertFalse((self.root / "live-ptt-owner.json").exists())

    async def test_exchange_halt_during_normal_release(self):
        await self.arm(elapsed=10, operation_id=5)
        tag = dict(operation_id=5, exchange_id=2)
        owner = self.server.owner
        in_release = asyncio.Event()
        resume_release = asyncio.Event()
        command = owner.radio.command
        async def watch_release(cmd):
            await command(cmd)
            if cmd == "RX;TM0;":
                in_release.set()
                await resume_release.wait()
        owner.radio.command = watch_release
        try:
            await self.command("send", utc=self.slot, hz=1300, message="N4ABC K2XYZ EM10", **tag)
            await asyncio.wait_for(in_release.wait(), 5)
            await self.command("cancel_exchange", **tag)
            self.assertFalse(any(e["state"] in ("sent", "exchange_halted") for e in self.lcd.events))
        finally:
            resume_release.set()
        await self.wait("exchange_halted")
        self.assertFalse(any(e["state"] == "sent" for e in self.lcd.events))
        self.assertEqual(self.radio.releases, 1)
        self.assertIs(self.server.owner, owner)

    async def test_recovery_falls_back_if_owner_release_is_not_delivered(self):
        radio=self.radio.remote(self.root)
        command=radio.command
        async def broken(cmd):
            if cmd.startswith("RX;"):
                raise OSError("lost 9205")
            await command(cmd)
        radio.command=broken
        marker=tx.Ownership(self.root)
        marker.set(keyed=True)
        self.radio.values["TQ"]="1"
        await marker.recover(radio)
        self.assertIn("RX;",self.radio.cross_commands)
        self.assertEqual(self.radio.values["TQ"],"0")
        self.assertFalse(marker.path.exists())

    async def test_three_transmissions_keep_owner_and_release_each_burst(self):
        await self.arm(elapsed=9.5)
        owner=self.server.owner
        for n in range(3):
            self.lcd.events.clear()
            await self.queue()
            sent=await self.wait("sent",6)
            self.assertIs(self.server.owner,owner)
            self.assertEqual(sent["utc"],self.slot)
            self.assertEqual(self.radio.values["TQ"],"0")
            self.assertFalse((self.root/"live-ptt-owner.json").exists())
            if n<2:
                # Fast-forward through the intervening RX period, keeping the
                # test's UTC-to-monotonic mapping stable at the next over.
                self.slot+=30
                advance=self.slot+9.5-self.clock.time()
                self.clock.offset+=advance
                owner.anchor+=advance
        orders = [cmd for cmd,_ in self.radio.commands if cmd in ("TM1;TM;TX;","RX;TM0;")]
        self.assertEqual(orders, ["TM1;TM;TX;", "RX;TM0;"]*3)
        self.assertFalse(self.radio.cross_commands)

    async def test_new_panel_waits_for_previous_halt_cleanup(self):
        await self.arm(elapsed=8)
        await self.queue()
        await self.wait("sending")
        old=self.server.owner
        stopping=asyncio.ensure_future(old.stop())
        await asyncio.sleep(0)
        self.assertTrue(old.stopping)
        second=LCD()
        await self.server.handle(second, dict(self.entered,op="arm",operation_id=11))
        await stopping
        self.assertIsNot(self.server.owner,old)
        self.assertIs(self.server.owner.writer,second)
        self.assertEqual(self.radio.values["TQ"],"0")
        self.assertFalse((self.root/"live-ptt-owner.json").exists())

    async def test_invalid_current_command_reports_single_tagged_fault(self):
        self.real_cal()
        await self.command("arm",operation_id=3)
        await self.wait("armed")
        reader=asyncio.StreamReader()
        reader.feed_data(b'{"op":"invalid","operation_id":3}\n')
        reader.feed_eof()
        self.lcd.close=lambda:None
        await self.server.client(reader,self.lcd)
        terminal=[e for e in self.lcd.events if e["state"] in ("error","stopped")]
        self.assertEqual([(e["state"],e["text"],e["operation_id"]) for e in terminal],
                         [("error","Unknown FT8 action",3)])

    async def test_owner_release_waits_for_tq_holdoff_without_secondary_rx(self):
        radio = self.radio.remote(self.root)
        self.radio.inhibit_receive = True
        self.radio.values["TQ"] = "1"
        self.radio.requested = True
        marker = tx.Ownership(self.root)
        marker.set(keyed=True)
        async def finish_holdoff():
            await asyncio.sleep(.45)
            self.radio.values["TQ"] = "0"
        holdoff = asyncio.create_task(finish_holdoff())
        await marker.recover(radio)
        await holdoff
        self.assertEqual(self.radio.commands, [("RX;TM0;", "0")])
        self.assertFalse(self.radio.cross_commands)
        self.assertFalse(marker.path.exists())

    async def test_heartbeat(self):
        self.keepalive.cancel()
        await self.command("calibrate")
        await self.wait("calibrating")
        self.server.owner.last_ping -= 4
        await self.wait("error")
        self.assertEqual(self.radio.values["TQ"], "0")

    async def test_clock_jump(self):
        with patch.object(tx, "clock_synced", return_value=False):
            await self.arm()
        await self.queue()
        self.clock.offset += .7
        self.assertIn("K4 UTC clock changed", (await self.wait("error"))["text"])
        self.assertFalse(any("TX;" in cmd for cmd, ts in self.radio.commands))

    async def test_link_loss_and_tm_timeout(self):
        self.radio.meter = None
        await self.command("calibrate")
        await self.wait("error")
        self.assertEqual(self.radio.values["TQ"],"0")
        self.assertEqual(self.radio.frames,0)
        self.lcd.events.clear()
        self.radio.meter = 4
        await self.command("calibrate")
        while self.radio.values["TQ"] == "0":
            await asyncio.sleep(.02)
        self.radio.disconnect = True
        await self.wait("error")
        self.assertEqual(self.radio.values["TQ"], "0")

    async def test_test_loss_stops_calibration_before_save(self):
        await self.command("calibrate")
        await self.wait("calibrating")
        while self.radio.frames == 0:
            await asyncio.sleep(.02)
        self.radio.values["TS"] = "0"
        result = await self.wait("error")
        self.assertIn("TEST",result["text"])
        self.assertEqual(self.radio.values["TQ"],"0")
        self.assertFalse((self.root / "live-calibrations.json").exists())

    async def test_forward_power_during_tone_aborts_and_restores(self):
        await self.command("calibrate")
        await self.wait("calibrating")
        while self.radio.frames == 0:
            await asyncio.sleep(.02)
        self.radio.rf = 1
        result = await self.wait("error")
        self.assertIn("RF output",result["text"])
        self.assertEqual(result["last_calibration"]["forward"],1)
        self.assertEqual((self.radio.values["TQ"],self.radio.values["TS"]),("0","0"))
        self.assertFalse((self.root / "live-calibrations.json").exists())

    async def test_stop_during_startup_unkeys_without_tone(self):
        await self.command("calibrate")
        while not self.radio.requested:
            await asyncio.sleep(.02)
        await self.command("halt")
        await self.wait("stopped")
        self.assertEqual(self.radio.frames,0)
        self.assertEqual((self.radio.values["TQ"],self.radio.values["TS"]),("0","0"))
        self.assertFalse((self.root / "live-calibrations.json").exists())

    async def test_recovery_silence_and_refusal(self):
        marker = tx.Ownership(self.root)
        await marker.recover()
        self.assertEqual(self.radio.commands, [])
        marker.set(keyed=True,restore_test=True)
        self.radio.values.update(TQ="1", TS="1")
        self.radio.inhibit_receive = True
        with self.assertRaises(tx.Fault):
            await marker.recover()
        self.assertEqual(self.radio.values["TS"], "1")
        self.assertTrue(marker.path.exists())
        self.radio.inhibit_receive = False
        await marker.recover()
        self.assertFalse(marker.path.exists())
        self.assertEqual(self.radio.values["TS"], "0")

    async def test_format_and_slots(self):
        rx_if = "IF00014074000     +000000 0006000001"
        self.assertEqual(tx.cat_field(rx_if),("IF","0"))
        self.assertEqual(tx.cat_field(rx_if[:28]+"1"+rx_if[29:]+" "),("IF","1"))
        payload = tx.frame_packet([10000]*240,256,.25,.25)
        self.assertEqual(payload[:4],tx.START)
        self.assertEqual(payload[-4:],tx.END)
        self.assertEqual(len(payload), struct.unpack(">I",payload[4:8])[0]+12)
        self.assertEqual(payload[8:15],bytes([1,1,0,1,240,0,0]))
        self.assertEqual(struct.unpack("<hh",payload[15:19]),(2500,2500))
        tx.validate_tones(14074000,1500)
        with self.assertRaisesRegex(tx.Fault,"band edge"):
            tx.validate_tones(14349000,1000)
        for now in (29.8, 30, 30.1, 41.249):
            tx.verify_slot(30, now)
        tx.verify_slot(37.5, 42.239, "FT4")
        for slot, now in [(37.5,42.24),(37,37),(37.5,20)]:
            with self.assertRaises(tx.Fault):
                tx.verify_slot(slot,now,"FT4")
        for slot, now in [(30, 41.25), (30, 45), (31, 28), (60,20)]:
            with self.assertRaises(tx.Fault):
                tx.verify_slot(slot,now)


if __name__ == "__main__":
    unittest.main()
