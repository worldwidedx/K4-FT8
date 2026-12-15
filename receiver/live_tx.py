"""K4 FT8/FT4 audio owner. One shared stream and at most one keyed operation."""
import argparse
import array
import asyncio
import contextlib
import datetime
import json
import math
import os
import re
import signal
import socket
import struct
import tempfile
import time
from pathlib import Path

from stream import START, END, VERIFY, read_frame, FT4_DIALS, read_mode
from stream import INSTALLED, saved_state, panel_state, removing
from shared_audio import LoginRejected, SharedAudio

FRAME = 240
RATE = 12000
SAMPLES = 151680
SLOT_SECONDS = 15
AUDIO_OFFSET = .5
LATEST_START = SLOT_SECONDS * .75
FT4_SAMPLES = 60480  # 105 symbols at 576 samples per symbol
FT4_OFFSET = .3
FT4_PERIOD = 7.5
FT4_LATEST = FT4_OFFSET + FT4_SAMPLES / RATE - .6
MIN_GAIN = 1 / 32768
MAX_GAIN = .5
STATE_KEYS = ("FA", "MD", "DT", "FT", "TS", "TQ", "XT", "MG", "CP", "LI", "TE")
BANDS = ((1800000, 2000000, "160m"), (3500000, 4000000, "80m"), (5250000, 5450000, "60m"),
         (7000000, 7300000, "40m"), (10100000, 10150000, "30m"), (14000000, 14350000, "20m"),
         (18068000, 18168000, "17m"), (21000000, 21450000, "15m"), (24890000, 24990000, "12m"),
         (28000000, 29700000, "10m"), (50000000, 54000000, "6m"))

# Preferred all-region FT8 dial frequencies (Hz) from WSJT-X
# models/FrequencyList.cpp. The UI sends a band name, never a CAT command.
FT8_DIALS = {
    "6m": 50313000, "10m": 28074000, "12m": 24915000, "15m": 21074000,
    "17m": 18100000, "20m": 14074000, "30m": 10136000, "40m": 7074000,
    "60m": 5357000, "80m": 3573000, "160m": 1840000,
}
FT8_MENU = [dict(band=band, hz=hz) for band, hz in FT8_DIALS.items()]
FT4_MENU = [dict(band=band, hz=hz) for band, hz in FT4_DIALS.items()]
MENUS = {"FT8": FT8_MENU, "FT4": FT4_MENU}


class Fault(RuntimeError):
    pass


def band_for(freq):
    return next((name for lo, hi, name in BANDS if lo <= freq <= hi), "")


def validate_tones(dial, hz, mode="FT8"):
    # DATA A puts the tones above the dial. FT4 uses four wider tones.
    tones, spacing = (4, RATE / 576) if mode == "FT4" else (8, 6.25)
    # Allow half a tone spacing beyond each outside tone when checking band edges.
    require(any(lo <= dial + hz - .5 * spacing and dial + hz + (tones - .5) * spacing <= hi
                for lo, hi, _ in BANDS), mode + " signal would extend beyond the band edge")


def require(condition, detail):
    if not condition:
        raise Fault(detail)


def write_json(path, value):
    f = tempfile.NamedTemporaryFile(dir=str(path.parent), prefix=".k4-ft8-json-", delete=False)
    tmppath = Path(f.name)
    try:
        with f:
            f.write(json.dumps(value, allow_nan=False).encode("ascii"))
            f.flush()
        os.replace(str(tmppath), str(path))
    finally:
        if tmppath.exists():
            tmppath.unlink()


def packet(payload):
    return START + struct.pack(">I", len(payload)) + payload + END


def cat_packet(cmd):
    return packet(bytes(3) + cmd.encode("ascii"))


def frame_packet(pcm, seq, gain, previous):
    # EM1 uses coincident L/R S16LE. Smooth gain changes over five ms.
    stereo = array.array("h")
    for i, sample in enumerate(pcm):
        value = round(sample * (previous + (gain - previous) * min(1., (i + 1) / 60)))
        stereo.extend((value, value))
    assert len(stereo) == FRAME * 2
    return packet(struct.pack("<BBBBHB", 1, 1, seq % 256, 1, FRAME, 0) + stereo.tobytes())


def cat_field(field):
    # IF[f]*****+yyyyrx*00tm...; trailing fixed space may already be stripped.
    if field.startswith("IF") and len(field) in (36, 37) and field[28] in "01":
        return "IF", field[28]
    if re.fullmatch(r"[A-Z]{2}[+0-9-]{1,32}", field):
        return field[:2], field[2:]
    return "", ""


async def poll_cat(reader, writer, keys, prefix=""):
    values = {}
    async def collect():
        writer.write((prefix + "".join(key + ";" for key in keys)).encode("ascii"))
        await writer.drain()
        while len(values) != len(keys):
            field = (await reader.readuntil(b";")).decode("ascii").strip().rstrip(";")
            key, value = cat_field(field)
            if key in keys:
                values[key] = value
        return values
    try:
        return await asyncio.wait_for(collect(), .9)
    except (asyncio.TimeoutError, OSError, EOFError, ValueError) as error:
        missing = ", ".join(k for k in keys if k not in values)
        raise Fault("No fresh K4 CAT readback for " + missing) from error


async def raw_cat(keys, prefix=""):
    reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", 9200), .9)
    try:
        return await poll_cat(reader, writer, keys, prefix)
    finally:
        writer.close()


async def tune_ft8(band, mode="FT8", root=None):
    """Set main RX only, resolving 'auto' from the radio at the moment of entry."""
    require(mode in ("FT8", "FT4") or (mode == "auto" and band == "auto" and root is not None),
            "Select FT8 or FT4.")
    require(isinstance(band, str) and (band == "auto" or band in FT8_DIALS),
            "Select a band from the list.")
    keys = ("FA", "MD", "TQ")
    async def read(fields, prefix=""):
        state = await raw_cat(fields, prefix)
        require(state["TQ"] == "0", "Receive before changing bands or modes.")
        return state

    current = await read(keys + ("BN",))
    original = int(current["FA"])
    if mode == "auto":
        mode = read_mode(root, original)
    dials = FT4_DIALS if mode == "FT4" else FT8_DIALS
    if band == "auto":
        band = band_for(original)
        if not band or int(current["BN"]) >= 16:
            return dict(ok=False, band="", dial_hz=original, mode=mode,
                        text=f"No standard {mode} channel here. Select a band.")
    require(band in dials, f"No standard {mode} channel on {band}. Select a band.")
    target = dials[band]
    if original != target:
        # A band change can recall the mode saved for that band. Set the
        # frequency first and allow the K4 to finish its recall before MD/DT.
        await read(keys, f"FA{target:011d};")
        await asyncio.sleep(.12)
        current = await read(keys)
        require(int(current["FA"]) == target, f"K4 did not confirm the {mode} frequency.")

    # DT readback is defined only in DATA mode. Do not resend mode commands
    # when both the main mode and the DATA A submode are already correct.
    if current["MD"] == "6":
        current = await read(keys + ("DT",))
        require(int(current["FA"]) == target, "VFO A changed during tuning.")
    if current["MD"] != "6" or current.get("DT") != "0":
        await read(keys, "MD6;DT0;")
        await asyncio.sleep(.08)
        current = await read(keys + ("DT",))
        require(int(current["FA"]) == target, "VFO A changed during tuning.")
        require(current["MD"] == "6" and current["DT"] == "0", "K4 did not confirm DATA A.")
    if root is not None:
        # Both protocols share DATA A and the 60 m dial. Publish the choice to
        # both displays' common receiver only after the CAT readback succeeds.
        write_json(saved_state(root) / "digital-mode.json", dict(mode=mode, dial_hz=target))
    return dict(ok=True, band=band, dial_hz=target, mode=mode, text=band+" · DATA A")


async def confirm_test(target, prefix="", query=None):
    deadline = time.monotonic() + 2.5
    while True:
        actual = (await (query or raw_cat)(("TS",), prefix))["TS"]
        if actual == target:
            return
        require(time.monotonic() < deadline, "K4 returned TS" + actual + "; expected TS" + target)
        prefix = ""
        await asyncio.sleep(.05)


async def receive_confirmed(query=None, owner=None):
    consecutive = 0
    # TQ includes the K4 S-meter holdoff after RX. Allow that and remote
    # playback to settle before resorting to a different client's RX command.
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        reading = await (query or raw_cat)(("TQ",))
        idle = reading["TQ"] == "0" and (owner is None or (await owner())["TQ"] == "0")
        consecutive = consecutive + 1 if idle else 0
        if consecutive == 2:
            return
        await asyncio.sleep(.10)
    raise Fault("Receive was not confirmed. Check the K4 front panel.")


class Ownership:
    """Durable for this boot. systemd ExecStopPost uses it even after SIGKILL."""
    def __init__(self, root):
        self.path = root / "live-ptt-owner.json"
        self.flag = {"keyed": False, "restore_test": False}

    def set(self, **changes):
        self.flag.update(changes)
        if any(self.flag.values()):
            write_json(self.path, self.flag)
        elif self.path.exists():
            self.path.unlink()

    async def recover(self, radio=None):
        if not self.path.exists():
            return
        flags = json.loads(self.path.read_text())
        require(isinstance(flags, dict) and set(flags) == set(self.flag)
                and all(isinstance(v, bool) for v in flags.values()), "Invalid TX ownership record")
        self.flag = flags
        query = radio.cross if radio is not None else raw_cat
        if flags["keyed"]:
            released = False
            # Release PTT on its owning connection. The second client only
            # observes this normal release, as the K4 arbitrates PTT by source.
            if radio is not None:
                with contextlib.suppress(OSError, EOFError, ValueError, Fault, asyncio.TimeoutError):
                    await radio.command("RX;TM0;")
                    await receive_confirmed(query, radio.owner_state)
                    released = True
            if not released:
                # Independent release survives loss of the audio owner or daemon.
                query = raw_cat
                for attempt in range(3):
                    try:
                        await query(("TQ",), "RX;")
                        await receive_confirmed(query)
                        if radio is not None:
                            try:
                                owner = await radio.owner_state()
                            except (OSError, EOFError, ValueError, Fault, asyncio.TimeoutError):
                                owner = None
                            require(owner is None or owner["TQ"] == "0", "Audio owner still reports transmit")
                        break
                    except (OSError, asyncio.TimeoutError, EOFError, Fault):
                        if attempt == 2:
                            raise
            self.set(keyed=False)
        if self.flag["restore_test"]:
            try:
                await receive_confirmed(query)
                await confirm_test("0", "TS0;", query)
            except (Fault, OSError, EOFError, asyncio.TimeoutError):
                if query is raw_cat:
                    raise
                await receive_confirmed()
                await confirm_test("0", "TS0;")
            self.set(restore_test=False)


class Radio:
    def __init__(self, root):
        self.root = root
        self.writer = self.reader_task = None
        self.format_time = 0.
        self.seq = 0
        self.meters = []
        self.dial = 0
        self.opening = None
        self.cross_writer = None
        self.cross_lock = asyncio.Lock()
        self.owner_lock = asyncio.Lock()
        self.pending = None
        self.inhibit = None
        self.test_status = None
        self.error_code = None
        self.publish = None

    async def connect_audio(self, auth, publish):
        """Authenticate once per decoder session, before any operation may borrow it."""
        self.publish = publish
        reader, self.writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", 9205), 2)
        self.writer.get_extra_info("socket").setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.writer.write(auth)
        await self.writer.drain()
        try:
            await asyncio.wait_for(read_frame(reader), 3)
        except (EOFError, ValueError) as error:
            raise LoginRejected() from error
        self.reader_task = asyncio.ensure_future(self.read(reader))
        # Match the K4 remote client's login. RDY starts the state dump before
        # separate requests select the audio format and latency for this socket.
        for cmd in ("RDY;", "K41;", "ER1;", "EM1;", "SL0;", "AI2;"):
            await self.command(cmd)
        until = time.monotonic() + 3
        while not self.format_time:
            self.check()
            require(time.monotonic() < until, "K4 did not confirm the 12 kHz PCM16 audio link")
            await asyncio.sleep(.025)

    async def open(self):
        """Attach an operation to the active receiver without restarting audio."""
        self.check()
        require(time.monotonic() - self.format_time < 1.5, "Wait for fresh K4 receiver audio")
        self.error_code = None
        self.meters.clear()
        # Keep the independent CAT socket alive for the entire PTT operation.
        self.cross_reader, self.cross_writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", 9200), .9)
        self.check()
        require(self.publish is not None, "Receiver 9205 connection lost")
        at = time.monotonic()
        self.opening = dict(at=at, confirmed_at=at, pid=os.getpid())
        self.publish(VERIFY.pack(b"V", at, os.getpid(), self.dial))

    async def confirm_receiver(self):
        # RX acknowledges only after its own fresh FA query and two contiguous PCM frames.
        deadline = self.opening["at"] + 4.
        ack_file = self.root / "live-rx-ready.json"
        while time.monotonic() < deadline:
            self.check()
            try:
                ack = json.loads(ack_file.read_text())
            except (FileNotFoundError, ValueError):
                ack = {}
            now = time.monotonic()
            if (ack.get("dial_hz") == self.dial and ack.get("pid") == self.opening["pid"]
                    and ack.get("transition_at") == self.opening["at"]
                    and self.opening["confirmed_at"] <= ack.get("at", 0) <= now
                    and now - ack["at"] < 1.5 and now - self.format_time < 1.5):
                return
            await asyncio.sleep(.025)
        raise Fault("Primary receiver did not confirm fresh audio on this frequency")

    async def read(self, reader):
        while True:
            payload = await read_frame(reader)
            if payload[0] == 1:
                valid = len(payload) == 7 + 4 * FRAME and payload[1] == 1 and payload[3:7] == bytes((1, 240, 0, 0))
                if valid:
                    self.format_time = time.monotonic()
                    if self.publish:
                        self.publish(payload)
                elif self.format_time:
                    raise Fault("K4 PCM format changed on the transmit connection")
            elif payload[0] == 0:
                for field in payload[3:].split(b";"):
                    field = field.strip()
                    if self.publish and re.fullmatch(rb"FA[0-9]{1,11}", field):
                        self.publish(bytes(3) + field + b";")
                    if field in (b"TS0", b"TS1"):
                        self.test_status = field[-1:].decode("ascii")
                    if field in (b"IN0", b"IN1"):
                        self.inhibit = int(field[-1:])
                    if re.fullmatch(rb"ER[0-9]{2}(:.*)?", field):
                        self.error_code = field[:4].decode("ascii")
                    if self.pending is not None:
                        keys, found, ready = self.pending
                        k, v = cat_field(field.decode("ascii", "replace"))
                        if k in keys:
                            found[k] = v
                            if "TQ" in found and "TS" in found:
                                ready.set()
                    if field.startswith(b"TM") and field not in (b"TM0", b"TM1"):
                        require(re.fullmatch(rb"TM[0-9]{12}", field), "Invalid TX meter readback")
                        self.meters.append((time.monotonic(), *(int(field[i:i+3]) for i in (2, 5, 8))))
                        self.meters = self.meters[-128:]

    def check(self):
        if self.reader_task is None or self.reader_task.done():
            if self.reader_task is not None:
                self.reader_task.result()
            raise Fault("9205 transmit audio link disconnected")

    async def send(self, data):
        self.check()
        require(self.writer.transport.get_write_buffer_size() < 8192, "Audio socket is backlogged")
        self.writer.write(data)
        await asyncio.wait_for(self.writer.drain(), .2)

    async def command(self, cmd):
        await self.send(cat_packet(cmd))

    async def cross(self, keys, prefix=""):
        async with self.cross_lock:
            require(self.cross_writer is not None, "Independent K4 CAT link is unavailable")
            return await poll_cat(self.cross_reader, self.cross_writer, keys, prefix)

    async def owner_state(self):
        # The monitor and an RX confirmation can briefly overlap at unkey.
        async with self.owner_lock:
            keys = ("TQ", "TS", "BG", "IF")
            found, ready = {}, asyncio.Event()
            self.pending = keys, found, ready
            try:
                await self.command("BG;IF;TS;TQ;")
                try:
                    await asyncio.wait_for(ready.wait(), .7)
                except asyncio.TimeoutError as error:
                    raise Fault("No fresh owner-session TEST/PTT reply") from error
                return found
            finally:
                self.pending = None

    async def close(self):
        """Release the operation's CAT readback, keeping the receiver connected."""
        self.opening = None
        if self.cross_writer is not None:
            writer, self.cross_writer = self.cross_writer, None
            writer.close()
            with contextlib.suppress(OSError, asyncio.TimeoutError):
                await asyncio.wait_for(writer.wait_closed(), .7)

    async def shutdown(self):
        await self.close()
        if self.writer is not None:
            self.writer.close()
        if self.reader_task is not None:
            self.reader_task.cancel()
            await asyncio.gather(self.reader_task, return_exceptions=True)
        if self.writer is not None:
            with contextlib.suppress(OSError, asyncio.TimeoutError):
                await asyncio.wait_for(self.writer.wait_closed(), .7)

    async def audio(self, pcm, gain, previous):
        await self.send(frame_packet(pcm, self.seq, gain, previous))
        self.seq += 1


def context(values, dial, test, tx=None):
    require(int(values["FA"]) == dial, "Dial frequency changed")
    require(values["MD"] == "6" and values["DT"] == "0", "Select DATA-A on VFO A")
    require(values["FT"] == "0" and values["XT"] == "0", "Turn off split and XIT")
    if test is not None:
        require(values["TS"] == str(int(test)), "K4 returned TS%s; expected TS%d" % (values["TS"], test))
    if tx is not None:
        require(values["TQ"] == str(int(tx)), "K4 returned TQ%s; expected TQ%d" % (values["TQ"], tx))
    return {k: values[k] for k in ("MG", "CP", "LI", "TE")}


def station(root, request):
    data = json.loads((panel_state(root) / "practice-settings.json").read_text())
    identity = data.get("station", {})
    call, grid = identity.get("call", ""), identity.get("grid", "")
    require(data.get("schemaVersion") == 1 and re.fullmatch(r"[A-Z0-9/]{3,11}", call)
            and re.search(r"[0-9]", call) and re.search(r"[A-Z]", call)
            and re.fullmatch(r"[A-R]{2}[0-9]{2}(?:[A-X]{2})?", grid), "Save callsign and grid in Station Setup")
    require((request.get("call"), request.get("grid")) == (call, grid), "Saved station identity changed")
    return call, grid


def calibrated(root, band, inputs=None):
    path = saved_state(root) / "live-calibrations.json"
    record = json.loads(path.read_text()).get(band, {}) if path.exists() else {}
    gain = record.get("gain", 0)
    if (record.get("kind") == "k4-test-pcm16-v1" and isinstance(gain, (float, int)) and MIN_GAIN <= gain <= MAX_GAIN
            and (inputs is None or record.get("inputs") == inputs)):
        return gain
    return None


def save_cal(root, band, inputs, gain):
    path = saved_state(root) / "live-calibrations.json"
    records = json.loads(path.read_text()) if path.exists() else {}
    records[band] = dict(kind="k4-test-pcm16-v1", inputs=inputs, gain=gain,
                         utc=datetime.datetime.now(datetime.timezone.utc).isoformat())
    write_json(path, records)


def calibration_info(root, band, inputs):
    if not band:
        return "unknown", "Waiting for the current K4 band"
    try:
        previous = calibrated(root, band)
        if previous is None:
            return "missing", "No measured calibration saved for " + band
        if inputs is None:
            return "unknown", "Waiting to verify K4 audio settings"
        if calibrated(root, band, inputs) is None:
            return "mismatch", "K4 audio settings differ from the saved calibration"
        return "measured", "Measured calibration matches " + band
    except (OSError, ValueError, TypeError, AttributeError):
        return "unknown", "Could not read the measured calibration file"


PANEL_STOP_REASONS = {
    "Receiver stream reset during calibration", "Dial frequency changed during calibration",
    "Operator stopped calibration", "Left calibration setup", "Station settings changed during calibration",
    "Receiver stream reset", "Receiver disconnected", "K4 dial changed", "Halted by operator",
    "Setup changed · live TX disabled", "Exchange timed out · TX disabled",
    "K4 digital mode changed", "Receiver audio format changed", "Receiver audio sequence gap",
    "Receiver clock or audio jump", "Receiver 9205 connection lost",
    "Operator disabled TX", "Left FT8/FT4", "Opened FT8/FT4 Setup",
}


async def clock_synced():
    """Read local sync status for an advisory. An offline clock can still be accurate."""
    p = None
    try:
        p = await asyncio.create_subprocess_exec("timedatectl", "show", "-p", "NTPSynchronized", "--value",
                                                 stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(p.communicate(), .5)
        return p.returncode == 0 and out.strip() == b"yes"
    except (OSError, asyncio.TimeoutError):
        return False
    finally:
        if p is not None and p.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                p.kill()
            await p.wait()


async def encode(root, hz, message, mode="FT8"):
    require(mode in ("FT4","FT8"), "Unknown digital mode")
    args = ("FT4",) if mode=="FT4" else ()
    binaries = Path(__file__).parent if INSTALLED else root
    p = await asyncio.create_subprocess_exec(str(binaries / "k4-ft8-encode"), str(hz), message,
                                             *args,
                                             stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        raw, _ = await asyncio.wait_for(p.communicate(), 1.5)
    finally:
        if p.returncode is None:
            p.kill()
            await p.wait()
    size = FT4_SAMPLES if mode == "FT4" else SAMPLES
    require(p.returncode == 0 and len(raw) == 2 * size, "Message cannot be encoded exactly as standard " + mode)
    return array.array("h", raw)


class BurstAudio:
    """One UTC-aligned message with a movable audio offset."""
    def __init__(self, root, req, failed):
        self.root, self.failed = root, failed
        self.message, self.utc = req.get("message"), req.get("utc")
        self.mode = req.get("mode", "FT8")
        self.hz = self.wanted = req.get("hz")
        self.wave = self.ready = self.worker = None

    async def prepare(self):
        self.hz = self.wanted
        self.wave = await encode(self.root, self.hz, self.message, self.mode)
        self.move(self.wanted)

    def move(self, hz):
        if self.wanted != hz:
            self.ready = None
        self.wanted = hz
        if (self.wave is not None and hz != self.hz and self.ready is None
                and (self.worker is None or self.worker.done())):
            self.worker = asyncio.create_task(self.render())

    async def render(self):
        # Keep the current audio running while the K4 encodes the same
        # message at the new offset. Coalesce rapid clicks to the latest.
        while self.wanted != self.hz:
            hz = self.wanted
            try:
                wave = await encode(self.root, hz, self.message, self.mode)
            except (Fault, OSError, asyncio.TimeoutError):
                if hz == self.wanted:
                    self.failed(self.utc, hz, "Could not move this transmission. New offset applies next time.")
                    return
                continue
            if hz == self.wanted:
                self.ready = hz, wave
                return

    def frame(self, index, first):
        previous = None
        if self.ready is not None and (first or index + FRAME <= len(self.wave)):
            previous = self.wave
            self.hz, self.wave = self.ready
            self.ready = None
        samples = self.wave[index:index + FRAME]
        if len(samples) < FRAME:
            samples.extend([0] * (FRAME - len(samples)))
        # Stay on the original sample clock. Fade out, then fade in over
        # five ms each so two independent phases never jump or sum together.
        if first and index:
            for n in range(60):
                samples[n] = round(samples[n] * .5 * (1 - math.cos(math.pi * n / 60)))
        elif previous is not None and not first:
            for n in range(60):
                ramp = .5 * (1 - math.cos(math.pi * n / 59))
                samples[n] = round(previous[index + n] * (1 - ramp))
                samples[n + 60] = round(samples[n + 60] * ramp)
        return samples

    async def close(self):
        if self.worker is not None:
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)


class MeterGuard:
    def __init__(self, gain, now, calibration):
        self.gain = gain
        self.last = self.adjusted = now
        self.stable = self.high = None
        self.calibration = calibration
        self.alc = 0
        self.complete = False

    def read(self, reading):
        at, self.alc, comp, power = reading
        require(not self.calibration or power == 0, "RF output reported during TEST calibration")
        require(comp == 0 and self.alc < 10, "Excessive ALC or compression. Check K4 levels.")
        require(at - self.last < 1.5, "K4 ALC meter timed out")
        self.last = at
        if self.calibration and at - self.adjusted < .6:
            return
        if self.alc >= 6:
            if self.high is None:
                self.high = at
            self.stable = None
            require(at - self.high < 1.5, "ALC stayed high after drive reduction")
            if at - self.adjusted >= .4:
                self.gain = max(MIN_GAIN, self.gain / math.sqrt(2))
                self.adjusted = at
                if self.calibration and self.gain > MIN_GAIN:
                    self.high = None
        else:
            self.high = None
            if self.calibration:
                if self.alc < 3:
                    self.stable = None
                    require(self.gain < MAX_GAIN, "No usable ALC before maximum test drive")
                    self.gain = min(MAX_GAIN, self.gain * math.sqrt(2))
                    self.adjusted = at
                elif self.stable is None:
                    self.stable = at
                elif at - self.stable >= 1.2:
                    self.complete = True


class StartWindowExpired(Fault):
    """An initially valid slot expired during preparation, before PTT."""


def verify_slot(utc, now, mode="FT8", *, recheck=False):
    ft4 = mode == "FT4"
    period, latest = (FT4_PERIOD, FT4_LATEST) if ft4 else (SLOT_SECONDS, LATEST_START)
    reason = "Invalid or missed " + mode + " UTC slot"
    require((type(utc) is int or (ft4 and type(utc) is float)) and 0 < utc < 253402300800
            and utc % period == 0 and utc - now <= 2 * period + 2, reason)
    if recheck and utc - now <= -latest:
        raise StartWindowExpired(reason)
    require(utc - now > -latest, reason)


class Operation:
    def __init__(self, service, writer, request):
        self.service, self.root, self.writer = service, service.root, writer
        self.request = request
        self.dial = request.get("dial_hz", 0)
        self.mode = request.get("mode", "FT8")
        self.band = band_for(self.dial)
        self.radio = service.shared.current if service.shared else Radio(self.root)
        require(self.radio is not None, "Wait for receiver audio. Check Setup · Remote Password.")
        self.radio.dial = self.dial
        self.ownership = Ownership(self.root)
        self.wake = asyncio.Event()
        self.next_send = self.burst_task = self.audio = None
        self.exchange_id = None
        self.retired_exchange = 0
        self.halting_exchange = False
        self.missed_slot = False
        self.last_ping = time.monotonic()
        self.state = "starting"
        self.task = self.monitor = None
        self.stopping = False
        self.snapshot = None
        self.checked = self.last_ping
        self.inputs = None
        self.anchor = time.time() - time.monotonic()
        self.receive_grace = 0.
        self.calibrating = request["op"] == "calibrate"
        self.stage = "Check shared 9205 audio"
        self.readings = {}
        self.ptt_observed = 0.
        self.ptt_pair = None
        self.stop_state = "stopped"
        self.stop_reason = "Calibration stopped by the operator or screen" if self.calibrating else "Live TX disabled"

    def result(self, state, text):
        record = dict(state=state, text=text, stage=self.stage, band=self.band, dial_hz=self.dial,
                      utc=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                      **self.readings)
        if "operation_id" in self.request:
            record["operation_id"] = self.request["operation_id"]
        if self.exchange_id is not None:
            record["exchange_id"] = self.exchange_id
        return record

    def stage_cal(self, stage):
        self.stage = stage
        if self.calibrating:
            self.service.remember(self.band, self.result("calibrating", stage))
            self.emit("calibrating", stage)

    def emit(self, state, text, **fields):
        self.state = state
        if "operation_id" in self.request:
            fields["operation_id"] = self.request["operation_id"]
        if self.exchange_id is not None:
            fields["exchange_id"] = self.exchange_id
        if not self.calibrating and state in ("armed", "sent", "exchange_halted", "stopped", "error"):
            self.service.record_live(self.result(state, text))
        inputs = (self.snapshot and {k:self.snapshot[k] for k in ("MG", "CP", "LI", "TE")})
        self.service.event(self.writer, state, text, self.band, inputs=inputs,
                           dial_hz=self.dial, stage=self.stage if self.calibrating else "", **fields)

    def request_send(self, req):
        exchange = req.get("exchange_id")
        if self.halting_exchange or self.stopping:
            return
        if self.exchange_id is not None:
            if exchange is None or exchange < self.exchange_id or exchange <= self.retired_exchange:
                return
            if exchange != self.exchange_id and self.state not in ("sent", "exchange_halted"):
                return
        require(self.state in ("armed", "sent", "exchange_halted") and self.next_send is None,
                "Live TX is not armed or is busy")
        self.exchange_id = exchange
        self.state = "preparing"
        self.audio = BurstAudio(self.root, req, self.offset_error)
        self.next_send = req
        self.wake.set()

    def offset_error(self, utc, hz, text):
        if not self.writer.is_closing():
            event = dict(type="tx_offset", ok=False, text=text, hz=hz, utc=utc,
                         operation_id=self.request.get("operation_id"), exchange_id=self.exchange_id)
            self.writer.write(json.dumps(event).encode("ascii") + b"\n")

    def move_offset(self, req):
        if (self.audio is None or self.calibrating or self.stopping or self.halting_exchange
                or self.exchange_id is None or req.get("exchange_id") != self.exchange_id
                or req.get("operation_id") != self.request.get("operation_id")
                or req.get("dial_hz") != self.dial or req.get("utc") != self.audio.utc):
            return
        hz = req.get("hz")
        try:
            require(type(hz) is int and 100 <= hz <= 3200, "TX audio must be 100–3200 Hz.")
            validate_tones(self.dial, hz, self.mode)
        except Fault as error:
            self.offset_error(self.audio.utc, hz, str(error))
            return
        self.audio.move(hz)

    def cancel_exchange(self, exchange, *, missed_slot=False):
        # An operator Halt or replacement may arrive during the final RX
        # checks for a missed slot. Acknowledge that request exactly once.
        if self.halting_exchange and exchange == self.exchange_id and not missed_slot:
            self.missed_slot = False
        if self.stopping or self.halting_exchange or exchange <= self.retired_exchange:
            return
        if self.exchange_id is not None and exchange < self.exchange_id:
            return
        idle = self.state in ("armed", "sent", "exchange_halted")
        if not idle and exchange != self.exchange_id:
            return
        # A contact can be halted before its first send reaches the service.
        # Retire the ID before yielding, so a delayed send can never re-key it.
        self.exchange_id = self.retired_exchange = exchange
        self.halting_exchange = True
        self.missed_slot = missed_slot
        self.state = "halting_exchange"
        if self.next_send is not None:
            # The burst loop never took ownership of this pending waveform.
            self.next_send = self.audio = None
        if self.burst_task is not None:
            self.burst_task.cancel()
        self.wake.set()

    def guard(self):
        if self.service.shared:
            require(self.service.shared.current is self.radio, "Receiver 9205 connection lost")
        now = time.monotonic()
        require(not self.stopping and now - self.last_ping < 2.5, "Front-panel TX heartbeat stopped")
        require(abs(time.time() - now - self.anchor) < .25, "K4 UTC clock changed")
        self.radio.check()
        if self.monitor is not None and self.monitor.done():
            self.monitor.result()
            raise Fault("K4 readback monitor stopped")
        require(now - self.checked < 1.5, "K4 state readback is stale")
        if not self.ownership.flag["keyed"] and now > self.receive_grace:
            require(now - self.radio.format_time < 1.5, "K4 PCM receive stream stopped or changed")

    async def poll(self):
        while True:
            started = time.monotonic()
            if self.ownership.flag["keyed"]:
                owner, values = await asyncio.gather(self.radio.owner_state(), self.radio.cross(STATE_KEYS))
                self.readings.update(owner_tq=owner["TQ"], owner_ts=owner["TS"],
                                     owner_bg=owner.get("BG"), owner_if_tx=owner.get("IF"),
                                     ts=values["TS"], tq=values["TQ"])
                expected_test = "1" if self.calibrating else "0"
                require(owner["TS"] == values["TS"] == expected_test, "K4 TEST mode changed")
                self.ptt_pair = (owner["TQ"], values["TQ"])
                self.ptt_observed = started
                await self.radio.command("TM;")
            else:
                values = await self.radio.cross(STATE_KEYS)
            if self.checked <= started:
                self.snapshot = values
                self.checked = time.monotonic()
            await self.radio.command("PING;")
            await asyncio.sleep(.24)

    async def state_check(self, test, tx=None):
        values = await self.radio.cross(STATE_KEYS)
        self.snapshot = values
        self.checked = time.monotonic()
        if self.calibrating:
            self.readings.update(ts=values["TS"], tq=values["TQ"])
        inputs = context(values, self.dial, test, tx)
        if self.inputs is not None:
            require(inputs == self.inputs, "K4 TX audio settings changed; check calibration")
        return inputs

    async def key(self, test, utc=None):
        await self.state_check(test, False)
        owner = await self.radio.owner_state()
        self.readings.update(owner_ts=owner["TS"], owner_tq=owner["TQ"],
                             ts=self.snapshot["TS"], tq=self.snapshot["TQ"])
        require(owner["TS"] == str(int(test)) and owner["TQ"] == "0",
                "Audio connection did not confirm receive before key-up")
        self.guard()
        require(time.monotonic() - self.radio.format_time < 1.5, "K4 stream format or audio changed")
        self.radio.meters.clear()
        require(self.radio.inhibit != 1, "K4 reports transmit inhibit")
        if not test:
            # Preparation and CAT readback can consume the last part of the start window.
            require(self.mode == read_mode(self.root, self.dial), "Digital mode changed before TX")
            verify_slot(utc, time.time(), self.mode, recheck=True)
        self.radio.error_code = None
        self.ownership.set(keyed=True)
        self.radio.seq = 0
        await self.radio.command("TM1;TM;TX;")

    async def wait(self, deadline, test=None, require_rx=False):
        while True:
            self.guard()
            if self.snapshot:
                context(self.snapshot, self.dial, test, False if require_rx else None)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            await asyncio.sleep(min(.025, remaining))

    async def measure_test_audio(self):
        keyed = time.monotonic()
        initial_gain = 1 / 32
        tone = array.array("h", (round(26213 * math.sin(2 * math.pi * 1500 * i / RATE)) for i in range(FRAME)))
        last_meter = first_frame = last_positive_alc = None
        next_frame = keyed + .5
        guard = None
        previous = initial_gain
        ptt_seen = False
        self.readings.update(tone_frames=0, tone_hz=1500, drive_db=round(20 * math.log10(initial_gain), 1))
        while True:
            await self.wait(next_frame, True)
            now = time.monotonic()
            require(self.radio.test_status != "0", "K4 left TEST mode")
            require(context(self.snapshot, self.dial, True) == self.inputs, "K4 TX audio settings changed")
            require(self.radio.inhibit != 1, "K4 reports transmit inhibit")
            require(self.radio.error_code is None, "K4 reported " + str(self.radio.error_code) + " during TEST")
            observed = self.ptt_observed >= keyed and now - self.ptt_observed < .75
            agreed_tx = observed and self.ptt_pair == ("1", "1")
            for reading in self.radio.meters:
                at, alc, comp, forward = reading
                self.readings.update(alc=alc, compression=comp, forward=forward)
                require(forward == 0, "RF output reported during TEST calibration")
                require(comp == 0 and alc < 10, "Excessive ALC or compression. Check K4 levels.")
                if at < keyed:
                    continue
                last_meter = at
                if first_frame is None:
                    require(alc == 0, "ALC was already present before the TEST tone")
                elif at > first_frame and observed:
                    # Some K4 remotes report TQ0 in TEST. A new ALC response
                    # above the verified zero baseline is also proof of audio.
                    if alc > 0:
                        last_positive_alc = at
                    if guard is None and (agreed_tx or (self.ptt_pair == ("0", "0") and alc > 0)):
                        guard = MeterGuard(initial_gain, first_frame, True)
                        self.stage_cal("Measure ALC")
                    if guard is not None:
                        guard.read(reading)
            self.radio.meters.clear()
            if first_frame is None:
                if not observed or last_meter is None or now - last_meter >= .75:
                    require(now - keyed < 1.5, "Missing fresh TEST or zero-power meter readback before tone")
                    next_frame = now + .02
                    continue
                self.stage_cal("Start TEST tone")
                first_frame = next_frame = now
            else:
                require(observed and now - last_meter < .75, "Fresh TEST or zero-power meter readback was lost")
                require(now - next_frame < .080, "Calibration audio pacing deadline missed")
                require(guard is not None or now - first_frame < 1.5,
                        "K4 did not acknowledge the TEST tone with transmit or ALC")
            require(now - first_frame < 15, "Calibration did not find a stable level")
            require(self.ptt_pair in (("0", "0"), ("1", "1")), "K4 transmit readbacks disagree during TEST")
            if ptt_seen:
                require(agreed_tx, "K4 left transmit during the TEST tone")
            ptt_seen = ptt_seen or agreed_tx
            if guard is not None and not agreed_tx:
                require(last_positive_alc is not None and now - last_positive_alc < 1.5,
                        "K4 no longer reports ALC from the TEST tone")
            if guard is not None and guard.complete:
                return guard.gain
            gain = guard.gain if guard else initial_gain
            self.readings["drive_db"] = round(20 * math.log10(gain), 1)
            if guard is not None and self.readings["tone_frames"] % 12 == 0:
                self.emit("calibrating", "Measuring K4 ALC in TEST", alc=guard.alc, drive_db=self.readings["drive_db"])
            await self.radio.audio(tone, gain, previous)
            self.readings["tone_frames"] += 1
            previous = gain
            next_frame += FRAME / RATE

    def live_readback(self, keyed, guard):
        now = time.monotonic()
        require(context(self.snapshot, self.dial, False) == self.inputs, "K4 TX audio settings changed")
        require(self.radio.inhibit != 1, "K4 reports transmit inhibit")
        require(self.radio.error_code is None, "K4 reported " + str(self.radio.error_code) + " during transmit")
        require(self.radio.test_status != "1", "K4 switched to TEST during live transmission")
        for reading in self.radio.meters:
            if reading[0] >= keyed:
                guard.read(reading)
                self.readings.update(alc=reading[1], compression=reading[2], forward=reading[3])
            else:
                require(reading[1] < 10 and reading[2] == 0, "Unexpected K4 key-up meter readings")
        self.radio.meters.clear()
        if self.ptt_observed < keyed or guard.last <= keyed:
            return None
        require(self.radio.test_status == "0" and now - self.ptt_observed < .75, "Fresh live TX state unavailable")
        require(now - guard.last < 1.5, "Fresh K4 ALC readings unavailable")
        require(self.ptt_pair in (("0", "0"), ("1", "1")), "K4 transmit readbacks disagree")
        return self.ptt_pair == ("1", "1")

    async def pump(self, start, audio, gain, utc, message):
        keyed = time.monotonic()
        guard = MeterGuard(gain, keyed, False)
        # Mobile sends no audio for 500 ms after key-up. Some radios need the
        # first waveform packet before they can report logical transmit.
        await self.wait(max(start, keyed + .5), False)
        ready = self.live_readback(keyed, guard)
        while ready is None:
            require(time.monotonic() < keyed + 1.5, "No fresh K4 key-up or meter reply")
            await self.wait(time.monotonic() + .02, False)
            ready = self.live_readback(keyed, guard)
        first = time.monotonic()
        require(first - keyed <= 1.5, "K4 key-up deadline missed")
        # Keep the symbol clock anchored at the selected mode's start, even if the click or
        # key-up arrived late. Fade only the newly exposed leading edge.
        skipped = max(0, int((first - start) * RATE))
        require(skipped + FRAME <= len(audio.wave), f"Too little {self.mode} audio remains in the UTC slot")
        previous = guard.gain
        confirmed = False
        first_written = None
        i = skipped
        while i < len(audio.wave):
            due = start + i / RATE
            await self.wait(due, False)
            now = time.monotonic()
            require(now - due < .080, f"{self.mode} audio pacing deadline missed")
            active = self.live_readback(keyed, guard)
            if first_written is not None and self.ptt_observed >= first_written:
                if active and not confirmed:
                    confirmed = True
                    self.emit("sending", self.mode+" transmitting", utc=utc, message=message, skipped_samples=skipped)
                require(active or not (confirmed or ready), f"K4 left transmit during the {self.mode} message")
            if not confirmed and now - first >= 1.:
                raise Fault("K4 did not confirm live transmit after audio started "
                            "(audio TQ%s, CAT TQ%s, ALC %s, forward %s)" %
                            (self.ptt_pair[0], self.ptt_pair[1],
                             self.readings.get("alc", "?"), self.readings.get("forward", "?")))
            frame = audio.frame(i, first_written is None)
            await self.radio.audio(frame, guard.gain, previous)
            self.readings["audio_frames"] += 1
            if first_written is None:
                first_written = time.monotonic()
            previous = guard.gain
            i += FRAME
        require(confirmed, "K4 never confirmed live transmit")
        await self.wait(start + len(audio.wave) / RATE + .15, False)
        self.live_readback(keyed, guard)
        return guard.gain

    async def perform(self):
        require(self.band, "Tune to a supported band")
        require(self.mode in ("FT8", "FT4") and self.mode == read_mode(self.root, self.dial),
                "Digital mode and receiver disagree. Select the mode again.")
        require(not self.ownership.path.exists(), "Prior TX recovery is incomplete; check K4")
        self.stage_cal("Check shared 9205 audio")
        await self.radio.open()
        self.stage_cal("Verify receiver audio")
        await self.radio.confirm_receiver()
        self.stage_cal("Check K4 mode and dial")
        self.inputs = await self.state_check(None, False)
        self.monitor = asyncio.ensure_future(self.poll())
        self.guard()
        if self.request["op"] == "calibrate":
            self.stage_cal("Confirm K4 TEST mode")
            if self.snapshot["TS"] == "0":
                self.ownership.set(restore_test=True)
                await self.radio.command("TS1;TS;")
            await confirm_test("1", query=self.radio.cross)
            require((await self.radio.owner_state())["TS"] == "1", "Audio connection did not confirm K4 TEST")
            self.stage_cal("Confirm TEST key-up")
            await self.key(True)
            gain = await self.measure_test_audio()
            self.stage_cal("Restore receive and TEST")
            await self.ownership.recover(self.radio)
            await self.state_check(None, False)
            self.stage_cal("Save measured calibration")
            save_cal(self.root, self.band, self.inputs, gain)
            return "calibrated", "Measured calibration saved for " + self.band
        identity = station(self.root, self.request)
        utc_synced = await clock_synced()
        await self.state_check(False, False)
        self.guard()
        measured_gain = calibrated(self.root, self.band, self.inputs)
        require(measured_gain is not None, "Run TX Audio Calibration for this band and audio setup")
        gain = measured_gain
        self.stage = "Waiting for a station or reply"
        self.emit("armed", "Live TX enabled", utc_synced=utc_synced)
        while True:
            if self.halting_exchange:
                self.stage = "Confirm receive after exchange Halt"
                keyed = self.ownership.flag["keyed"]
                await self.ownership.recover(self.radio)
                if not keyed:
                    # The period may have finished, or never reached PTT. Only
                    # observe RX when there is no transmission owned by us.
                    await receive_confirmed(self.radio.cross, self.radio.owner_state)
                self.receive_grace = time.monotonic() + 1.
                await self.state_check(False, False)
                require(self.radio.inhibit != 1, "K4 reports transmit inhibit")
                require(self.radio.error_code is None, "K4 reported " + str(self.radio.error_code))
            self.guard()
            require(context(self.snapshot, self.dial, False, False) == self.inputs, "K4 TX audio settings changed")
            require(station(self.root, self.request) == identity, "Station identity changed")
            if self.halting_exchange:
                self.halting_exchange = False
                if self.missed_slot:
                    self.missed_slot = False
                    self.emit("exchange_halted", f"Missed {self.mode} start window · TX enabled", missed_slot=True)
                else:
                    self.emit("exchange_halted", "Exchange halted; K4 in receive, live TX enabled")
                self.stage = "Waiting for a station or reply"
                self.readings = {}
            if self.next_send is None:
                self.wake.clear()
                try:
                    await asyncio.wait_for(self.wake.wait(), .15)
                except asyncio.TimeoutError:
                    pass
                continue
            req, self.next_send = self.next_send, None
            self.burst_task = asyncio.ensure_future(self.send_burst(req, identity, measured_gain, gain))
            try:
                # Cancelling just the burst keeps this operation and its
                # heartbeat alive. Cancelling the operation stops both tasks.
                result, = await asyncio.gather(self.burst_task, return_exceptions=True)
            finally:
                self.burst_task = None
                finished, self.audio = self.audio, None
                await finished.close()
            if isinstance(result, asyncio.CancelledError) and self.halting_exchange:
                continue
            if (isinstance(result, StartWindowExpired)
                    and req.get("operation_id") == self.request.get("operation_id")
                    and req.get("operation_id", 0) > 0 and self.exchange_id is not None
                    and req.get("exchange_id") == self.exchange_id
                    and not self.ownership.flag["keyed"] and not self.ownership.path.exists()):
                # Only a tagged exchange that passed the original time check
                # can be retired independently. Confirm RX through normal Halt
                # handling before accepting another, explicitly requested send.
                self.cancel_exchange(self.exchange_id, missed_slot=True)
                if self.halting_exchange:
                    continue
            if isinstance(result, BaseException):
                raise result
            gain = result
            if self.halting_exchange:
                continue
            # Release belongs to the armed operation. A contact Halt during
            # this readback waits for it instead of interrupting or repeating it.
            self.stage = "Release " + self.mode + " audio connection"
            await self.ownership.recover(self.radio)
            self.receive_grace = time.monotonic() + 1.
            await self.state_check(False, False)
            if not self.halting_exchange:
                self.emit("sent", "TX complete; K4 in receive", utc=req["utc"], message=req["message"],
                          hz=finished.hz)
                self.stage = "Waiting for a station or reply"
                self.readings = {}

    async def send_burst(self, req, identity, measured_gain, gain):
        utc, hz, message = req.get("utc"), req.get("hz"), req.get("message", "")
        self.stage = "Prepare " + self.mode + " message"
        self.readings = dict(audio_frames=0)
        require(req.get("dial_hz") == self.dial and station(self.root, req) == identity, "Station or dial changed")
        require(req.get("mode","FT8") == self.mode == read_mode(self.root, self.dial),
                "Digital mode changed. Check the selected mode.")
        verify_slot(utc, time.time(), self.mode)
        self.readings["slot_utc"] = utc
        require(type(hz) is int and 100 <= hz <= 3200 and isinstance(message, str) and len(message) <= 35,
                f"Invalid {self.mode} frequency or message")
        validate_tones(self.dial, hz, self.mode)
        fields = message.split(" ")
        require(len(fields) == 3 and fields[1] == identity[0], self.mode + " message must identify your saved callsign")
        self.emit("queued", "Preparing " + self.mode + " transmission", utc=utc, message=message)
        await self.audio.prepare()
        # guard() and verify_slot() still reject clock jumps and expired slots.
        slot = utc - self.anchor
        offset = FT4_OFFSET if self.mode == "FT4" else AUDIO_OFFSET
        await self.wait(slot + offset - .60, False, True)
        require(station(self.root, req) == identity, "Station identity changed")
        require(calibrated(self.root, self.band, self.inputs) == measured_gain,
                "K4 TX audio calibration changed while armed")
        validate_tones(self.dial, hz, self.mode)
        self.stage = "Key " + self.mode + " audio connection"
        await self.key(False, utc)
        self.stage = "Send " + self.mode + " audio"
        return await self.pump(slot + offset, self.audio, gain, utc, message)

    async def run(self):
        try:
            state, text = await self.perform()
        except asyncio.CancelledError:
            state, text = self.stop_state, self.stop_reason
        except Exception as error:
            state, text = "error", str(error) or "K4 link or encoder timed out"
        finally:
            self.stopping = True
            if self.monitor is not None:
                self.monitor.cancel()
                await asyncio.gather(self.monitor, return_exceptions=True)
            try:
                await self.ownership.recover(self.radio)
            except Exception as error:
                self.stage = "Restore receive and TEST"
                state, text = "error", "Check K4 RX and TEST state: " + str(error)
            try:
                await self.radio.close()
            except (OSError, EOFError, ValueError, Fault, asyncio.TimeoutError) as error:
                if state != "error":
                    state, text = "error", "K4 remote audio connection did not close: " + str(error)
            finally:
                self.service.owner = None
        if self.calibrating and self.band:
            self.service.remember(self.band, self.result(state, text))
        self.emit(state, text, operation_ended=True)

    async def stop(self, error=None):
        if not self.stopping:
            if error is not None:
                self.stop_state, self.stop_reason = "error", error
            self.stopping = True
            self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        # A disconnect may cancel a newly created task before its first coroutine step.
        if self.service.owner is self:
            self.service.owner = None
            if self.calibrating and self.band:
                self.service.remember(self.band, self.result(self.stop_state, self.stop_reason))
            self.emit(self.stop_state, self.stop_reason, operation_ended=True)


class Server:
    def __init__(self, root, credentials=None):
        self.root, self.owner = root, None
        self.shared = SharedAudio(self, credentials, Radio, packet) if credentials else None
        self.tuning = False
        self.attempt_path = root / "live-calibration-attempts.json"
        self.attempts = json.loads(self.attempt_path.read_text()) if self.attempt_path.exists() else {}
        for band, result in list(self.attempts.items()):
            if result.get("state") == "calibrating":
                self.remember(band, dict(result, state="error", text="Calibration was interrupted during " + result["stage"]))

    def remember(self, band, result):
        if band:
            self.attempts[band] = result
            write_json(self.attempt_path, self.attempts)

    def record_live(self, result):
        # A small RAM history keeps a failed key or re-arm diagnosable even
        # after a later successful operation. No callsigns or messages needed.
        path = self.root / "live-tx-history.json"
        try:
            try:
                history = json.loads(path.read_text())
            except (FileNotFoundError, ValueError):
                history = []
            write_json(path, (history[-31:] if isinstance(history, list) else []) + [result])
        except OSError:
            pass  # Diagnostic storage must not interfere with unkey/recovery.

    def event(self, writer, state, text, band="", inputs=None, **fields):
        if writer.is_closing():
            return
        if writer.transport.get_write_buffer_size() > 32768:
            writer.close()
            return
        validity, detail = calibration_info(self.root, band, inputs)
        info = dict(type="tx", state=state, text=text, band=band, calibrated=validity == "measured",
                    calibration_state=validity, calibration_detail=detail, **fields)
        if band in self.attempts:
            info["last_calibration"] = self.attempts[band]
        writer.write(json.dumps(info, allow_nan=False).encode() + b"\n")

    async def select_band(self, writer, req):
        # Serialize requests from both panels with arming and calibration.
        # A rejected tune must never cancel the owner's operation.
        request_id = req.get("request_id")
        requested = req.get("mode", "FT8")
        if type(request_id) is not int or request_id < 0:
            return
        if (self.tuning or self.owner is not None or (self.root / "live-ptt-owner.json").exists()
                or (panel_state(self.root) / "practice-tx.lock").exists()):
            result = dict(ok=False, text="Stop the exchange and disable TX before tuning.")
        else:
            self.tuning = True
            try:
                result = await asyncio.wait_for(tune_ft8(req.get("band"), requested, self.root), 5)
            except Fault as error:
                result = dict(ok=False, text=str(error))
            except (OSError, asyncio.TimeoutError, ValueError):
                result = dict(ok=False, text="Tuning unconfirmed. Check VFO A and DATA A.")
            finally:
                self.tuning = False
        if not writer.is_closing():
            selected = result.get("mode", "FT8")
            event = dict(type="ft8_tune", request_id=request_id, bands=MENUS[selected], menus=MENUS, **result)
            writer.write(json.dumps(event).encode("ascii") + b"\n")

    async def handle(self, writer, req):
        op = req.get("op")
        if op == "uninstall_status" and INSTALLED:
            idle = self.owner is None and not self.tuning and not (self.root / "live-ptt-owner.json").exists()
            writer.write(json.dumps(dict(idle=idle)).encode("ascii") + b"\n")
            return
        if op in ("arm", "calibrate", "ft8_tune"):
            require(not removing(self.root), "FT8/FT4 removal is in progress.")
        if op == "ft8_tune":
            await self.select_band(writer, req)
            return
        client = self.owner if self.owner is not None and self.owner.writer is writer else None
        if op == "tx_offset":
            if (client and all(type(req.get(k)) is int for k in ("operation_id", "exchange_id"))
                    and type(req.get("utc")) in (int, float) and req.get("mode","FT8")==client.mode):
                client.move_offset(req)
            return
        tag = {"operation_id": req["operation_id"]} if "operation_id" in req else {}
        require(not tag or type(tag["operation_id"]) is int, "Invalid operation identifier")
        exchange = req.get("exchange_id")
        if "exchange_id" in req:
            require(type(exchange) is int and exchange > 0, "Invalid exchange identifier")
            tag["exchange_id"] = exchange
        if (client and "operation_id" in tag and client.request.get("operation_id") != tag["operation_id"]
                and op in ("ping", "send", "halt", "disarm", "cancel_exchange")):
            if op != "ping":
                self.event(writer, "stopped", "Earlier FT8 operation ended", **tag)
            return
        if op == "ping":
            if client:
                client.last_ping = time.monotonic()
            return
        if op == "status":
            dial = req.get("dial_hz", 0)
            band = band_for(dial)
            inputs = None
            reason = None
            fields = {"dial_hz": dial}
            if "request_id" in req:
                fields["request_id"] = req["request_id"]
            # No measurement can match an unverified input path. No radio round trip
            # is needed to identify a band with no stored measurement.
            if band and calibration_info(self.root, band, None)[0] != "missing":
                try:
                    if self.owner:
                        require(self.owner.snapshot is not None and time.monotonic()-self.owner.checked < 1.5,
                                "Waiting for fresh radio state")
                        values = self.owner.snapshot
                    else:
                        values = await raw_cat(STATE_KEYS)
                    inputs = context(values, dial, None)
                except (Fault, ValueError, OSError) as error:
                    reason = str(error)
            _, detail = calibration_info(self.root, band, inputs)
            armed = client and client.state in ("armed", "sent", "exchange_halted")
            if armed and "operation_id" in client.request:
                fields["operation_id"] = client.request["operation_id"]
            self.event(writer, "armed" if armed else "ready", reason or detail, band, inputs=inputs, **fields)
            return
        if op in ("halt", "disarm"):
            if client:
                if isinstance(req.get("reason"), str) and req["reason"] in PANEL_STOP_REASONS:
                    client.stop_reason = req["reason"]
                await client.stop()
            else:
                self.event(writer, "stopped", "Live TX disabled", **tag)
            return
        if op == "cancel_exchange":
            require(exchange is not None and "operation_id" in tag, "Missing FT8 exchange identifiers")
            if client and not client.calibrating:
                client.cancel_exchange(exchange)
            elif not client:
                self.event(writer, "stopped", "Live TX disabled", **tag)
            return
        if op == "send":
            require(client is not None, "Live TX is not armed or is busy")
            if exchange is not None and "operation_id" not in tag:
                return
            client.request_send(req)
            return
        require(op in ("arm", "calibrate"), "Unknown FT8 action")
        if self.owner and self.owner.stopping:
            # A reopened panel can reconnect while the old client is being
            # released. Complete that release before accepting this request.
            await self.owner.stop()
        require(not self.tuning, "Wait for FT8 tuning to finish.")
        require(not removing(self.root), "FT8/FT4 removal is in progress.")
        require(self.owner is None, "Another K4 display owns live TX")
        require(type(req.get("dial_hz")) is int, "Missing K4 dial frequency")
        self.owner = Operation(self, writer, req)
        self.owner.task = asyncio.ensure_future(self.owner.run())

    async def client(self, reader, writer):
        try:
            while True:
                line = await reader.readline()
                if not line:
                    break
                req = None
                try:
                    req = json.loads(line)
                    require(isinstance(req, dict), "Invalid FT8 request")
                    await self.handle(writer, req)
                except (Fault, TypeError, ValueError) as error:
                    tag = ({"operation_id":req["operation_id"]} if isinstance(req, dict)
                           and type(req.get("operation_id")) is int else {})
                    if (self.owner and self.owner.writer is writer and
                            (not tag or self.owner.request.get("operation_id") == tag["operation_id"])):
                        await self.owner.stop(error=str(error))
                    else:
                        self.event(writer, "error", str(error), **tag)
        except (OSError, ValueError, asyncio.CancelledError):
            pass
        finally:
            if self.owner and self.owner.writer is writer:
                await self.owner.stop()
            writer.close()


def notify(message):
    endpoint = os.environ.get("NOTIFY_SOCKET")
    if endpoint:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.sendto(message.encode(), "\x00" + endpoint[1:] if endpoint.startswith("@") else endpoint)


async def serve(root):
    from credentials import Credentials
    from logbook import DIRECTORY
    import uninstall

    await Ownership(root).recover()
    directory = DIRECTORY if root == Path("/run/k4-ft8-test") else root / "test-logbook"
    credentials = Credentials(root, directory)
    service = Server(root, credentials)
    def busy():
        return (service.owner is not None or service.tuning or
                (root / "live-ptt-owner.json").exists() or removing(root))
    path = root / "tx.sock"
    if path.is_socket():
        path.unlink()
    server = await asyncio.start_unix_server(service.client, str(path), limit=4096)
    os.chmod(str(path), 0o600)
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_event_loop().add_signal_handler(sig, stop.set)
    async with server, service.shared.serve(), credentials.serve(busy, service.shared.changed), \
            uninstall.serve(root, busy):
        notify("READY=1")
        while not stop.is_set():
            notify("WATCHDOG=1")
            try:
                await asyncio.wait_for(stop.wait(), .5)
            except asyncio.TimeoutError:
                pass
        server.close()
        if service.owner:
            await service.owner.stop()
    with contextlib.suppress(FileNotFoundError):
        path.unlink()


if __name__ == "__main__":
    if INSTALLED:
        # An app update can exchange the program directory while we keep running.
        os.chdir("/")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("/run/k4-ft8-test"))
    parser.add_argument("--recover", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    asyncio.run(Ownership(args.root).recover() if args.recover else serve(args.root))
