#!/usr/bin/env python3
"""Decode the controller's local audio feed for all FT8/FT4 screens."""
import argparse
import array
import asyncio
import cmath
import contextlib
import ctypes
import json
import math
import os
import re
import signal
import struct
import sys
import tempfile
import time
from collections import deque
from pathlib import Path


RATE = 12000
INSTALLED = Path(__file__).parent == Path("/opt/k4-ft8")


def saved_state(root):
    return Path("/var/local/k4-ft8") if INSTALLED else root


def panel_state(root):
    return Path("/var/local/k4-ft8-panel") if INSTALLED else root


def removing(root):
    return (Path("/run/k4-ft8-removing") if INSTALLED else root / "uninstall.pending").exists()


SLOT_SAMPLES = RATE * 15
EARLY_SAMPLES = RATE * 27 // 2  # QK4 Mobile's 13.5-second first pass
START = bytes.fromhex("fe fd fc fb")
END = START[::-1]

# WSJT-X models/FrequencyList.cpp, preferred all-region FT4 channels in Hz.
# 60 m uses the same dial for FT4 and FT8, so only an explicit choice selects FT4.
FT4_DIALS = {
    "6m": 50318000, "10m": 28180000, "12m": 24919000, "15m": 21140000,
    "17m": 18104000, "20m": 14080000, "30m": 10140000, "40m": 7047500,
    "60m": 5357000, "80m": 3575000,
}


def mode_for_dial(hz):
    return "FT4" if hz in FT4_DIALS.values() and hz != FT4_DIALS["60m"] else "FT8"


def read_mode(root, hz):
    # Both local displays share the controller's last confirmed dial and mode.
    # A manual move to another frequency must never inherit that choice.
    if hz:
        try:
            rec = json.loads((saved_state(root) / "digital-mode.json").read_bytes())
            if isinstance(rec, dict) and rec.get("dial_hz") == hz and rec.get("mode") in ("FT8", "FT4"):
                return rec["mode"]
        except (OSError, ValueError):
            pass
    return mode_for_dial(hz)


async def read_frame(reader):
    prefix = await reader.readexactly(8)
    size = int.from_bytes(prefix[4:], "big")
    if prefix[:4] != START or not 1 <= size <= 1048576:
        raise ValueError("Invalid 9205 frame or login response")
    payload = await reader.readexactly(size)
    if await reader.readexactly(4) != END:
        raise ValueError("Incomplete 9205 frame")
    return payload


class CredentialNotice(Exception):
    """Local status received before starting the decoder."""


LOGIN_STATUS = {
    b"!missing": "Enter the K4 remote password in FT8/FT4 Setup",
    b"!login": "9205 login unconfirmed · check Setup · Remote Password",
    b"!storage": "Cannot read saved remote password · check Setup",
}


class Audio:
    def __init__(self, library="libopus.so.0"):
        self.library = library
        self.lib = None
        self.decoder = None
        self.floats = (ctypes.c_float * (1440 * 2))()

    def open_opus(self):
        self.lib = ctypes.CDLL(self.library)
        self.lib.opus_decoder_create.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_int))
        self.lib.opus_decoder_create.restype = ctypes.c_void_p
        self.lib.opus_decoder_destroy.argtypes = (ctypes.c_void_p,)
        self.lib.opus_decoder_destroy.restype = None
        self.lib.opus_decode_float.argtypes = (ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int,
                                               ctypes.POINTER(ctypes.c_float), ctypes.c_int, ctypes.c_int)
        error = ctypes.c_int()
        self.decoder = self.lib.opus_decoder_create(RATE, 2, ctypes.byref(error))
        if not self.decoder:
            raise RuntimeError("Could not initialize Opus")

    def reset(self):
        if self.decoder:
            self.lib.opus_decoder_destroy(self.decoder)
            self.decoder = None

    def main_pcm(self, packet):
        if len(packet) < 8 or packet[0] != 1 or packet[6] != 0:
            raise ValueError("Expected 12 kHz K4 audio")
        samples = int.from_bytes(packet[4:6], "little")
        if not 0 < samples <= 1440:
            raise ValueError("Invalid K4 sample count")
        mode = packet[3]
        data = packet[7:]
        if mode in (0, 1):
            width = (4, 2)[mode]
            if len(data) != 2 * samples * width:
                raise ValueError("Incorrect raw K4 audio length")
            pairs = struct.iter_unpack(("<ii", "<hh")[mode], data)
            gain = (0.25, 16)[mode]
            main = (round(left * gain) for left, _ in pairs)
        elif mode in (2, 3):
            if not self.decoder:
                self.open_opus()
            size = self.lib.opus_decode_float(self.decoder, data, len(data), self.floats, 1440, 0)
            if size != samples:
                raise ValueError("Invalid Opus audio length")
            main = (round(value * 32768 * 32) for value in self.floats[:size * 2:2])
        else:
            raise ValueError("Unknown K4 audio encoding")
        return array.array("h", (min(32767, max(-32768, sample)) for sample in main)).tobytes()


class Slots:
    """Timestamp the first packet, then count samples across UTC boundaries."""
    def __init__(self, after_owned_tx=False, mode="FT8"):
        self.seconds = 7.5 if mode == "FT4" else 15
        self.samples = RATE * 15 // 2 if mode == "FT4" else SLOT_SAMPLES
        self.early = RATE * 6 if mode == "FT4" else EARLY_SAMPLES
        # Leave 100 ms of margin before the first tone at +0.3 s or +0.5 s.
        self.lead_in = RATE // 5 if mode == "FT4" else RATE * 2 // 5
        self.next_tick = None
        self.collecting = False
        self.data = bytearray()
        self.after_owned_tx = after_owned_tx

    def feed(self, pcm, end_utc):
        length = len(pcm) // 2
        arrival_tick = round(end_utc * RATE) - length
        discontinuity = self.next_tick is not None and abs(arrival_tick - self.next_tick) > RATE
        if self.next_tick is None or discontinuity:
            self.next_tick = arrival_tick
            self.collecting = False
            self.data.clear()
            # Only immediately after our own TX, radio audio can resume during
            # the quiet lead-in of the next UTC slot.
            offset = arrival_tick % self.samples
            if self.after_owned_tx and offset <= self.lead_in:
                self.collecting = True
                self.data.extend(bytes(2 * offset))
            self.after_owned_tx = False
        passes = []
        position = 0
        while position < length:
            slot_index, offset = divmod(self.next_tick, self.samples)
            if offset == 0:
                self.collecting = True
            count = min(self.samples - offset, length - position)
            if self.collecting:
                self.data.extend(pcm[2 * position:2 * (position + count)])
                if offset < self.early <= offset + count:
                    prefix = self.data[:2 * self.early]
                    passes.append((slot_index * self.seconds, bytes(prefix).ljust(2 * self.samples, b"\0"), False))
                if offset + count == self.samples:
                    passes.append((slot_index * self.seconds, bytes(self.data), True))
                    self.data.clear()
            position += count
            self.next_tick += count
        return passes, discontinuity


class Spectrum:
    """Generate waterfall rows on the audio sample clock, including overlapped windows."""
    WINDOW = 2880
    HOP = 2400
    FFT_SIZE = 4096
    LOW_HZ = 100
    HIGH_HZ = 3300
    COLUMNS = 1025

    def __init__(self):
        bits = (self.FFT_SIZE - 1).bit_length()
        self.indices = [int(f"{i:0{bits}b}"[::-1], 2) for i in range(self.WINDOW)]
        # Normalize the Hann window so a full-scale sinusoid peaks near 0 dBFS.
        self.window = [(1 - math.cos(math.tau * i / self.WINDOW)) * 2 / (32768 * self.WINDOW)
                       for i in range(self.WINDOW)]
        self.stages = []
        for stage in range(1, bits + 1):
            width = 1 << stage
            self.stages.append([cmath.exp(-1j * math.tau * i / width) for i in range(width // 2)])

        # Sample the FFT power on the same uniform frequency axis as the mouse markers.
        low_bin = self.LOW_HZ * self.FFT_SIZE / RATE
        high_bin = self.HIGH_HZ * self.FFT_SIZE / RATE
        self.start_bin = math.floor(low_bin)
        self.end_bin = math.ceil(high_bin)
        self.columns = []
        for i in range(self.COLUMNS):
            index = low_bin + (high_bin - low_bin) * i / (self.COLUMNS - 1)
            self.columns.append((int(index) - self.start_bin, index % 1))
        self.tail = bytearray()
        self.noise_db = None

    def add(self, pcm):
        self.tail.extend(pcm)
        while len(self.tail) >= self.WINDOW * 2:
            samples = memoryview(self.tail)[:self.WINDOW * 2].cast("h")
            event = self.row(samples)
            samples.release()
            del self.tail[:self.HOP * 2]
            yield event

    def row(self, samples):
        data = [0j] * self.FFT_SIZE
        for index, gain, sample in zip(self.indices, self.window, samples):
            data[index] = gain * sample
        for roots in self.stages:
            half = len(roots)
            for start in range(0, self.FFT_SIZE, half * 2):
                for a, root in enumerate(roots, start):
                    b = a + half
                    right = data[b] * root
                    data[a], data[b] = data[a] + right, data[a] - right

        power = [v.real * v.real + v.imag * v.imag for v in data[self.start_bin:self.end_bin + 1]]
        db = [10 * math.log10(max(1e-14, power[i] + frac * (power[i + 1] - power[i])))
              for i, frac in self.columns]
        # Estimate the floor in the normal receive passband to exclude filter skirts.
        # Smoothing the floor keeps the background steady as stations come and go.
        passband = sorted(db[self.COLUMNS // 8:self.COLUMNS * 3 // 4])
        measured_noise = max(-110.0, passband[len(passband) // 2])
        if self.noise_db is None:
            self.noise_db = measured_noise
        else:
            self.noise_db += 0.12 * (measured_noise - self.noise_db)
        black = self.noise_db - 3
        knee = black + 24
        bright_scale = 87 / max(24, max(db) - knee)
        levels = [round(max(0, level - black) * 7) if level <= knee
                  else min(255, round(168 + (level - knee) * bright_scale)) for level in db]
        return dict(type="spectrum", levels=levels, min_hz=self.LOW_HZ, max_hz=self.HIGH_HZ)


def send(writer, event):
    if writer.is_closing():
        return
    if writer.transport.get_write_buffer_size() > 131072:
        writer.close()
        return
    writer.write(json.dumps(event, separators=(",", ":"), allow_nan=False).encode("ascii") + b"\n")


class OwnedTransmitPause:
    """An RX-side observation of the TX worker's existing, boot-local PTT record."""
    def __init__(self, path):
        self.path = path
        self.start = None
        self.last_keyed = None

    def active(self, now):
        try:
            record = json.loads(self.path.read_bytes())
            keyed = isinstance(record, dict) and record.get("keyed") is True
        except (FileNotFoundError, ValueError):
            keyed = False
        if keyed:
            if self.start is None:
                self.start = now
            if now - self.start > 18:
                raise ValueError("TX pause exceeded the time for one transmission")
            self.last_keyed = now
            return True
        self.start = None
        return self.last_keyed is not None and now - self.last_keyed <= .4


# A local marker in the same ordered queue as audio and dial readbacks.
# The radio reader only relays validated audio and FA, never these markers.
VERIFY = struct.Struct(">cdIQ")


class ReceiverCheck:
    """Require new dial confirmation and two clean frames after an arm request."""
    def __init__(self, root):
        self.ready = root / "live-rx-ready.json"
        self.token = None
        self.good = 0
        self.fa_ok = False

    def begin(self, payload, now, dial):
        if len(payload) != VERIFY.size:
            raise ValueError("Invalid receiver check")
        _, at, pid, hz = VERIFY.unpack(payload)
        self.token = None
        if pid and hz == dial and 0 <= now - at <= 1.5:
            self.token = (at, pid, hz)
            self.good = 0
            self.fa_ok = False
            return True
        return False

    def dial(self, hz):
        if self.token:
            self.fa_ok = hz == self.token[2]

    def packet(self, now):
        if not self.token or not self.fa_ok:
            return
        at, pid, freq = self.token
        self.good += 1
        if self.good < 2 or now - at > 4:
            return
        ack = dict(at=now, transition_at=at, dial_hz=freq, pid=pid)
        out = tempfile.NamedTemporaryFile(dir=str(self.ready.parent), delete=False)
        tmp = Path(out.name)
        try:
            with out as f:
                f.write(json.dumps(ack).encode("ascii"))
            os.replace(str(tmp), str(self.ready))
        finally:
            if tmp.exists():
                tmp.unlink()
        self.token = None


class Session:
    def __init__(self, relay, decoder, owner=None, stations=None):
        self.relay = relay
        self.stations = stations
        self.decoder = decoder
        self.owner = owner or Path("/run/k4-ft8-test/live-ptt-owner.json")
        self.clients = set()
        self.history = deque(maxlen=120)
        self.slots = 0
        self.gaps = 0
        self.packets = 0
        self.dial = None
        self.mode = "FT8"
        self.decode_queue = asyncio.Queue(maxsize=1)
        self.decode_slot = None
        self.seen_messages = set()
        self.status = "Connecting to K4 audio"
        self.generation = 0

    def publish(self, event):
        for writer in self.clients:
            send(writer, event)

    def current_status(self):
        return dict(type="status", text=self.status, dial_hz=self.dial, mode=self.mode, packets=self.packets,
                    gaps=self.gaps, slots=self.slots)

    def set_status(self, message):
        self.status = message
        self.publish(self.current_status())

    def invalidate(self, reason=None):
        self.generation += 1
        self.history.clear()
        self.decode_slot = None
        self.seen_messages.clear()
        event = dict(type="reset")
        if reason:
            event["reason"] = reason
        self.publish(event)

    async def decode(self, slot, samples, final, generation):
        if self.generation != generation:
            return
        mode = self.mode
        args = (str(slot), "FT4") if mode == "FT4" else (str(slot),)
        process = await asyncio.create_subprocess_exec(
            self.decoder, *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)
        try:
            output, _ = await asyncio.wait_for(process.communicate(samples), timeout=7 if mode == "FT4" else 14)
            if self.generation != generation:
                return
            if process.returncode:
                raise ValueError("%s decoder exited with code %s" % (mode, process.returncode))
            rows = [json.loads(line) for line in output.splitlines() if line]
            rows = [row for row in rows if row.get("type") == "decode" and row.get("utc") == slot
                    and row.get("mode", "FT8") == mode]
            if slot != self.decode_slot:
                self.decode_slot = slot
                self.seen_messages.clear()
            for row in rows:
                if row["message"] in self.seen_messages:
                    continue
                row["mode"] = mode
                self.seen_messages.add(row["message"])
                if self.stations:
                    self.stations.annotate(row)
                self.history.append(row)
                self.publish(row)
            if not final:
                return
            self.slots += 1
            count = len(self.seen_messages)
            self.publish(dict(type="slot", utc=slot, count=count, mode=mode))
            summary = ("%d decoded" % count) if count else "No decodes this slot"
            self.set_status("Receiving · " + summary)
        finally:
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                await process.wait()

    async def decode_worker(self):
        while True:
            slot, samples, final, generation = await self.decode_queue.get()
            if generation != self.generation:
                continue
            try:
                await self.decode(slot, samples, final, generation)
            except (OSError, ValueError, asyncio.TimeoutError) as error:
                if self.generation == generation:
                    self.set_status("Decoder error: " + (str(error) or "timed out"))

    async def stream(self):
        reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(str(self.relay)), 3)
        audio = pending = None
        try:
            payload = await asyncio.wait_for(read_frame(reader), 9)
            if payload in LOGIN_STATUS:
                raise CredentialNotice(LOGIN_STATUS[payload])
            writer.write(b"F")
            await writer.drain()
            audio = Audio()
            slots = Slots(mode=self.mode)
            spectrum = Spectrum()
            pause = OwnedTransmitPause(self.owner)
            check = ReceiverCheck(self.owner.parent)
            paused = False
            previous_seq = previous_codec = None
            last_ping = last_audio = last_frame = time.monotonic()
            self.set_status("Waiting for receiver audio")
            while True:
                now = time.monotonic()
                was_paused = paused
                paused = pause.active(now)
                if paused != was_paused:
                    previous_seq = previous_codec = None
                    audio.reset()
                    slots = Slots(after_owned_tx=not paused, mode=self.mode)
                    spectrum = Spectrum()
                    if paused:
                        # Suppress queued decodes from pre-key audio. The live
                        # QSO stays open and the existing station list stays put.
                        self.generation += 1
                        self.set_status(f"Receiver paused during {self.mode} TX")
                    else:
                        last_audio = last_frame = now
                        self.set_status("Receiving · waiting for a complete slot")
                if now - last_ping >= 1:
                    writer.write(b"?")
                    await writer.drain()
                    last_ping = now
                    self.publish(self.current_status())
                if not paused and now - last_audio > 10:
                    raise ValueError("No receiver audio for 10 seconds")
                if payload is None:
                    if not paused and now - last_frame >= 6:
                        raise asyncio.TimeoutError("No 9205 frames for 6 seconds")
                    if pending is None:
                        pending = asyncio.ensure_future(read_frame(reader))
                    # Keep the same frame reader across ticks, even if only a
                    # fragment of a TCP frame arrived before the pause.
                    done, _ = await asyncio.wait([pending], timeout=.25)
                    if done:
                        payload = pending.result()
                        pending = None
                        last_frame = time.monotonic()
                    continue
                if payload[:1] == b"V":
                    if check.begin(payload, now, self.dial):
                        writer.write(b"F")
                        await writer.drain()
                elif payload[0] == 0:
                    matches = re.findall(rb"(?:^|(?<=;))FA(\d{1,11});", payload[3:])
                    if matches:
                        frequency = int(matches[-1])
                        # The 60 m selector can change protocols without a frequency
                        # change. Read the choice on each answer, including polls.
                        protocol = read_mode(self.owner.parent, frequency)
                        if (frequency, protocol) != (self.dial, self.mode):
                            previous = self.dial
                            self.dial, self.mode = frequency, protocol
                            slots = Slots(mode=protocol)
                            audio.reset()
                            if previous is None:
                                self.publish(self.current_status())
                            else:
                                check.token = None
                                self.invalidate("K4 digital mode changed" if previous == frequency else "K4 dial changed")
                                spectrum = Spectrum()
                                what = "Mode" if previous == frequency else "Frequency"
                                self.set_status(what + " changed · waiting for a complete slot")
                        check.dial(frequency)
                elif payload[0] == 1 and len(payload) < 8:
                    raise ValueError("Short audio packet")
                elif payload[0] == 1 and not paused:
                    seq, codec = payload[2], payload[3]
                    if previous_seq is not None and (seq != (previous_seq + 1) % 256 or codec != previous_codec):
                        self.gaps += 1
                        check.token = None
                        self.invalidate("Receiver audio format changed" if codec != previous_codec
                                        else "Receiver audio sequence gap")
                        slots = Slots(mode=self.mode)
                        spectrum = Spectrum()
                        audio.reset()
                        self.set_status("Audio gap · waiting for a complete slot")
                    if previous_seq is None:
                        self.set_status("Receiving · waiting for a complete slot")
                    previous_seq, previous_codec = seq, codec
                    self.packets += 1
                    last_audio = now
                    pcm = audio.main_pcm(payload)
                    if self.dial is None:
                        # Never label pre-FA audio as a confirmed FT8 or FT4 slot.
                        payload = None
                        continue
                    passes, clock_jump = slots.feed(pcm, time.time())
                    if clock_jump:
                        self.gaps += 1
                        check.token = None
                        self.invalidate("Receiver clock or audio jump")
                        spectrum = Spectrum()
                        self.set_status("Clock or audio jump · waiting for a complete slot")
                    else:
                        check.packet(now)
                    for event in spectrum.add(pcm):
                        self.publish(event)
                    for slot, samples, final in passes:
                        if self.decode_queue.full():
                            if not final:
                                continue
                            self.decode_queue.get_nowait()
                        self.decode_queue.put_nowait((slot, samples, final, self.generation))
                payload = None
        finally:
            if pending is not None:
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
            writer.close()
            if audio:
                audio.reset()

    async def run(self):
        worker = asyncio.create_task(self.decode_worker())
        try:
            while self.clients:
                try:
                    await self.stream()
                except CredentialNotice as notice:
                    if self.status != str(notice):
                        self.set_status(str(notice))
                    # Only check the private local service. A rejected login
                    # stays blocked there until the operator saves a replacement.
                    await asyncio.sleep(1)
                except (OSError, ValueError, RuntimeError, EOFError, asyncio.TimeoutError) as error:
                    self.invalidate("Receiver 9205 connection lost")
                    self.dial = None
                    self.mode = "FT8"
                    self.set_status("9205 disconnected · %s · retrying" %
                                    (str(error) or "timed out"))
                    await asyncio.sleep(2)
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)


async def serve(decoder, path):
    import logbook
    from stationdata import StationData

    session = None
    worker = None
    directory = (logbook.DIRECTORY if path == Path("/run/k4-ft8-test/receiver.sock")
                 else path.parent / "test-logbook")
    if INSTALLED:
        import usb_bridge as usb
    else:
        usb = None
    stations = StationData(Path(__file__).parent, logbook.Logbook(directory, usb),
                           updates=directory if INSTALLED else None)

    async def client(reader, writer):
        nonlocal session, worker
        if session is None:
            session = Session(path.with_name("audio.sock"), decoder,
                              owner=path.with_name("live-ptt-owner.json"), stations=stations)
            worker = asyncio.create_task(session.run())
        active = session
        active.clients.add(writer)
        try:
            send(writer, active.current_status())
            for row in active.history:
                send(writer, row)
            # Client commands are unsupported. Any input closes this subscription.
            await reader.read(1)
        finally:
            active.clients.discard(writer)
            writer.close()
            if not active.clients and session is active:
                closing = worker
                session = worker = None
                closing.cancel()
                await asyncio.gather(closing, return_exceptions=True)

    server = await asyncio.start_unix_server(client, str(path))
    os.chmod(str(path), 0o600)
    stopped = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stopped.set)
    try:
        async with server, logbook.serve(path.with_name("log.sock"), directory=directory, usb=usb,
                                         extension=stations.handle,
                                         changed=lambda request: stations.changed(request, session)):
            await stopped.wait()
    finally:
        if session is not None:
            for writer in session.clients:
                writer.close()
            if worker is not None:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
        with contextlib.suppress(FileNotFoundError):
            path.unlink()


def main():
    if INSTALLED:
        # An app update can exchange the program directory while we keep running.
        os.chdir("/")
    root = Path("/run/k4-ft8-test")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--decoder", type=Path, default=root / "k4-ft8-decode")
    parser.add_argument("--socket", type=Path, default=root / "receiver.sock")
    parser.add_argument("--shared", action="store_true", required=True,
                        help="subscribe to the local FT8/FT4 audio controller")
    args = parser.parse_args()
    if sys.byteorder != "little" or not os.access(str(args.decoder), os.X_OK):
        parser.error("A little-endian host and an executable FT8/FT4 decoder are required")
    os.umask(0o077)
    asyncio.run(serve(str(args.decoder), args.socket))


if __name__ == "__main__":
    main()
