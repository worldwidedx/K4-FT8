"""Exercise the receiver's TX/RX transitions with synthetic 9205 frames and a virtual clock."""

import asyncio
import json
import tempfile
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import stream


UTC = 1625319270
FREQ = b"\x00\x00\x00FA00014074000;"
TUNED = b"\x00\x00\x00FA00007074000;"
FRAMES = 480


def audio(seq):
    return bytes([1, 0, seq % 256, 1]) + FRAMES.to_bytes(2, "little") + bytes(1 + FRAMES * 4)


class Writer:
    def write(self, _): pass
    async def drain(self): pass
    def close(self): pass


class Wire:
    def __init__(self, frames, marker, keyed, modes):
        self.frames = deque(frames)
        self.marker = marker
        self.keyed = keyed
        self.modes = deque(modes)
        self.is_keyed = False
        self.now = -.5
        self.handshake = False
        self.inbound = asyncio.Queue()
        self.real_wait = asyncio.wait

    async def connect(self, path):
        assert path == str(self.marker.parent / "audio.sock")
        return self, Writer()

    async def read(self, reader):
        assert reader is self
        if not self.handshake:
            self.handshake = True
            return FREQ
        frame = await self.inbound.get()
        if frame is None:
            raise EOFError("fixture EOF")
        return frame

    def advance(self, now):
        self.now = now
        while self.modes and self.modes[0][0] <= now:
            _, record = self.modes.popleft()
            (self.marker.parent / "digital-mode.json").write_text(json.dumps(record))
        keyed = any(a <= now < b for a, b in self.keyed)
        if self.is_keyed != keyed:
            if keyed:
                self.marker.write_text(json.dumps({"keyed": True, "restore_test": True}))
            else:
                self.marker.unlink()
            self.is_keyed = keyed

    async def poll(self, tasks, timeout):
        when, frame = self.frames[0]
        if when <= self.now + timeout:
            self.frames.popleft()
            self.advance(when)
            self.inbound.put_nowait(frame)
            return await self.real_wait(tasks)
        self.advance(self.now + timeout)
        await asyncio.sleep(0)
        return set(), set(tasks)


async def simulated(frames, keyed=(), modes=()):
    with tempfile.TemporaryDirectory() as directory:
        marker = Path(directory) / "live-ptt-owner.json"
        wire = Wire(frames, marker, keyed, modes)
        clock = SimpleNamespace(monotonic=lambda: wire.now, time=lambda: UTC + wire.now)
        session = stream.Session(marker.parent / "audio.sock", None, marker)
        session.decode_queue = asyncio.Queue()
        session.history.append({"type":"decode", "message":"CQ K1ABC FN42"})
        events = []
        session.publish = events.append
        with patch("stream.time", clock), patch("stream.asyncio.wait", wire.poll), \
             patch("stream.asyncio.open_unix_connection", wire.connect), patch("stream.read_frame", wire.read), \
             patch("stream.Spectrum", return_value=SimpleNamespace(add=lambda _: ())):
            try:
                await session.stream()
            except (EOFError, ValueError, asyncio.TimeoutError) as error:
                ack = marker.parent / "live-rx-ready.json"
                session.fixture_ack = json.loads(ack.read_text()) if ack.exists() else None
                return session, events, str(error), wire.now
            raise AssertionError("Fixture did not terminate")


async def verify_ft4():
    shared = 5357000
    for hz in stream.FT4_DIALS.values():
        assert stream.mode_for_dial(hz) == ("FT8" if hz == shared else "FT4")
        assert stream.mode_for_dial(hz + 1) == "FT8"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        path = root / "digital-mode.json"
        for data in ("{", "null", '{"mode":"bad","dial_hz":5357000}', '{"mode":"FT4","dial_hz":14080000}'):
            path.write_text(data)
            assert stream.read_mode(root, shared) == "FT8"
            assert stream.read_mode(root, 14080000) == "FT4"
    # A controller selection changes 60 m in place between two FA replies.
    # A 40 ms audio packet straddles the 7.5 s boundary.
    sixty = b"\x00\x00\x00FA00005357000;"
    frames = [(-.40,sixty), (-.36,audio(0)), (-.1,sixty)]
    frames.extend(((i + 1) * .04, audio(i + 1)) for i in range(375))
    modes = [(-.2, dict(dial_hz=shared, mode="FT4"))]
    s, events, reason, _ = await simulated(frames + [(15.1,None)], modes=modes)
    assert reason == "fixture EOF" and s.mode == "FT4" and not s.history
    statuses = [(e["dial_hz"], e["mode"]) for e in events if e["type"] == "status"]
    assert (shared, "FT8") in statuses and statuses[-1] == (shared, "FT4")
    # The simulated login reports 20 m first, then a retune and a mode change.
    assert [e["reason"] for e in events if e["type"] == "reset"] == [
        "K4 dial changed", "K4 digital mode changed"]
    passes = []
    while not s.decode_queue.empty():
        slot, pcm, final, generation = s.decode_queue.get_nowait()
        assert generation == s.generation and len(pcm) == 180000
        passes.append((slot, final))
    assert passes == [(UTC,False), (UTC,True), (UTC+7.5,False), (UTC+7.5,True)], passes

    # Returning to FT8 and a manual retune must both reset. Each immediate
    # post-reset status must already describe the new dial and mode.
    ft4 = b"\x00\x00\x00FA00014080000;"
    frames = [(-.1,sixty), (0,sixty), (.1,ft4), (.2,FREQ), (.3,None)]
    modes.append((0., dict(dial_hz=shared, mode="FT8")))
    s, events, _, _ = await simulated(frames, modes=modes)
    updates = [events[i+1] for i,e in enumerate(events) if e["type"] == "reset"]
    assert [(e["dial_hz"],e["mode"]) for e in updates] == [
        (shared,"FT4"), (shared,"FT8"), (14080000,"FT4"), (14074000,"FT8")]
    assert s.mode == "FT8"

    # After our own FT4 transmission a short gap in the quiet lead-in is
    # recoverable, but never fabricate audio through a lost first tone.
    for skipped, expected in [(1800,2), (3600,0)]:
        slots = stream.Slots(after_owned_tx=True, mode="FT4")
        pcm = b"\x01\x02" * (90000-skipped)
        passes, jump = slots.feed(pcm, UTC + 15)
        assert not jump and len(passes) == expected
        if passes:
            full = bytes(2*skipped) + pcm
            assert passes == [(UTC+7.5, full[:144000] + bytes(36000), False), (UTC+7.5, full, True)]
    print("FT4 slot boundaries, early/full passes, lead-in, dial changes and shared 60 m selection verified.")


async def main():
    await verify_ft4()
    # A keyed stream can go completely quiet for 13+ seconds, with only a
    # transient change in the audio packet sequence during key-up. First
    # clean RX packet starts 0.14 s into the following, opposite slot.
    frames = [(-.46,audio(1)), (-.42,audio(2)), (.02,audio(46)), (.18,audio(90))]
    frames.extend((15.18 + i * .04, audio(i + 23)) for i in range(376))
    s, events, reason, _ = await simulated(frames + [(30.3,None)], [(0,13.4)])
    assert reason == "fixture EOF" and len(s.history) == 1 and s.gaps == 0
    assert not any(e["type"] in ("reset","decode") for e in events)
    assert any("paused" in e.get("text","") for e in events)
    passes = []
    while not s.decode_queue.empty():
        utc, data, final, generation = s.decode_queue.get_nowait()
        assert generation == s.generation == 1 and len(data) == stream.SLOT_SAMPLES * 2
        passes.append((utc, final))
    assert passes == [(UTC + 15,False), (UTC + 15,True)], passes

    # Preserve genuine tune changes and EOF even when the TX marker is active.
    s, events, reason, when = await simulated([(-.46,audio(1)), (2,TUNED), (3,None)], [(0,14)])
    assert s.dial == 7074000 and not s.history and any(e["type"] == "reset" for e in events)
    assert reason == "fixture EOF" and when == 3
    _, _, reason, _ = await simulated([(-.46,audio(1)), (2,b"\x01"), (3,None)], [(0,14)])
    assert "Short audio" in reason
    # Unowned missing audio/frames, actual sequence loss, and a stale owner
    # must continue to fault and never become an open-ended grace period.
    _, _, reason, when = await simulated([(20,None)])
    assert "No 9205 frames" in reason and when < 7
    _, _, reason, when = await simulated([(i,FREQ) for i in range(12)] + [(12,None)])
    assert "No receiver audio" in reason and when < 11
    s, events, _, _ = await simulated([(-.46,audio(1)), (-.42,audio(7)), (-.38,None)])
    assert s.gaps == 1 and any(e.get("reason") == "Receiver audio sequence gap" for e in events)
    _, _, reason, when = await simulated([(22,None)], [(-1,30)])
    assert "pause exceeded" in reason and when < 19
    # A shared stream requires a unique, ordered checkpoint. Neither a queued
    # dial reply nor a pre-marker pair of good packets may authorize arming.
    def verify(at, pid=21, hz=14074000):
        return stream.VERIFY.pack(b"V", at, pid, hz)
    before = [(-.4,audio(4)), (-.36,FREQ), (-.32,audio(5)), (-.28,audio(6))]
    mark = [(.02, verify(0.))]
    pair = [(.08, audio(7)), (.12, audio(8))]
    success = before + mark + [(.04,FREQ)] + pair
    s, ev, _, _ = await simulated(success + [(.20,None)])
    assert s.gaps == 0 and s.history and not any(e["type"]=="reset" for e in ev)
    assert s.fixture_ack == dict(at=.12, transition_at=0., dial_hz=14074000, pid=21)
    for frames in [before + mark + pair, before + mark + [(.04,FREQ)] + pair[:1],
                   before + mark + pair[:1] + [(.1,FREQ)] + pair[1:]]:
        s, _, _, _ = await simulated(frames + [(.2,None)])
        assert s.fixture_ack is None
    for marker in (verify(0., hz=7074000), verify(-10), verify(0., pid=0)):
        s, _, _, _ = await simulated(before + [(.02,marker),(.04,FREQ)] + pair + [(.2,None)])
        assert s.fixture_ack is None
    s, _, _, _ = await simulated(before + mark + [(.04,TUNED)] + pair + [(.20,None)])
    assert s.dial == 7074000 and not s.history and s.fixture_ack is None
    # No second socket opens on arm. A real gap must always invalidate.
    s, events, _, _ = await simulated(success[:-1] + [(.12,audio(98)),(.16,audio(99)),(.2,None)])
    assert s.gaps == 1 and not s.history and s.fixture_ack is None
    assert any(e.get("reason") == "Receiver audio sequence gap" for e in events)
    # Re-arm when returning audio is still suppressed. Only the new owner
    # gets clearance, after the post-PTT grace period.
    again = [(.40,audio(55)),(.55,audio(56)),(.80,verify(.79)),(.84,FREQ),
             (.92,audio(75)),(1.00,audio(91)),(1.04,audio(92)),(1.08,None)]
    s, events, _, _ = await simulated(success + again, keyed=[(.33,.56)])
    assert s.fixture_ack == dict(at=1.04, transition_at=.79, dial_hz=14074000, pid=21)
    assert s.history and not any(e["type"]=="reset" for e in events)
    print("Owned PTT pause, first opposite-slot early/full decode and history continuity verified.")
    print("Dial changes, malformed frames, EOF, unowned audio and frame timeouts, sequence gaps and stale PTT still fault.")
    print("Shared arm requires its own checkpoint, fresh dial and two contiguous frames. Gaps always invalidate.")


if __name__ == "__main__":
    asyncio.run(main())
