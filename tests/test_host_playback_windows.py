from __future__ import annotations

import asyncio
import threading
from collections import deque

import pytest

from host_service.bridge_pipeline import PipelineCancelled
from host_service.playback_windows import DEFAULT_WINDOW_BYTES, PlaybackWindowWriter


@pytest.fixture(autouse=True)
def compact_ui(monkeypatch):
    monkeypatch.setattr("host_service.playback_windows.build_response_ui_event",
                        lambda text, emotion, sequence: {"text": text, "emotion": emotion, "sequence": sequence})


def make_writer(*, window=DEFAULT_WINDOW_BYTES, cancel=None):
    wire, frames = [], []
    async def event(kind, **data):
        wire.append((kind, data))
    async def audio(frame):
        frames.append(frame)
        wire.append(("pcm", frame))
    def check():
        if cancel is not None and cancel.is_set():
            raise PipelineCancelled("cancelled")
    writer = PlaybackWindowWriter(window_bytes=window, emit=event, send_audio=audio,
                                  check_cancel=check, on_first_audio=lambda seq: None)
    return writer, wire, frames


def validate_wire_ranges(wire):
    announced = 0
    written = 0
    expected_sequence = 0
    manifests = []
    for kind, data in wire:
        if kind == "tts_sentence_ready":
            assert written == announced
            assert data["stream_offset"] == written
            assert data["sequence"] == expected_sequence
            assert data["unit"] == "pcm_window"
            announced += data["bytes"]
            manifests.append(data["bytes"])
        elif kind == "pcm":
            assert data.sequence == expected_sequence
            expected_sequence += 1
            written += len(data.pcm)
            assert written <= announced
    assert written == announced
    return manifests


def test_audio_windows_cross_text_boundaries_with_exact_lengths_and_no_pcm_change():
    writer, wire, frames = make_writer()
    first = b"\x01\x00" * 15000
    second = b"\x02\x00" * 5000
    async def run():
        writer.begin_sentence("第一句。", "NEUTRAL")
        await writer.write(first)
        writer.end_sentence("第一句。")
        writer.begin_sentence("第二句。", "SAD")
        await writer.write(second)
        writer.end_sentence("第二句。")
        await writer.finish()
    asyncio.run(run())
    assert b"".join(f.pcm for f in frames) == first + second
    assert validate_wire_ranges(wire) == [25600, 14400]
    ui = [data for kind, data in wire if kind == "response_ui"]
    second_packet = next(f.sequence for f in frames if f.pcm.startswith(b"\x02\x00"))
    assert [data["sequence"] for data in ui] == [0, second_packet]
    assert sum(len(f.pcm) for f in frames if f.sequence < second_packet) == len(first)
    assert all(len(f.pcm) <= 4096 for f in frames)
    assert [data["emotion"] for data in ui] == ["NEUTRAL", "SAD"]
    # Sentence metadata is emitted before its real first PCM packet, including
    # when its start lies inside a playback window.
    for data in ui:
        ui_index = wire.index(("response_ui", data))
        frame_index = next(i for i, (kind, f) in enumerate(wire) if kind == "pcm" and f.sequence == data["sequence"])
        assert ui_index < frame_index


def test_window_forwards_before_the_rest_of_a_long_sentence_is_generated():
    writer, wire, frames = make_writer()
    async def run():
        writer.begin_sentence("未生成完的长句。", "NEUTRAL")
        await writer.write(bytes(25600))
        assert sum(len(f.pcm) for f in frames) == 25600
        await writer.write(bytes(1000))
        writer.end_sentence("未生成完的长句。")
        await writer.finish()
    asyncio.run(run())
    assert validate_wire_ranges(wire) == [25600, 1000]


def test_initial_headroom_is_real_pcm_and_later_units_keep_the_smaller_size():
    wire, frames = [], []
    async def emit(kind, **data):
        wire.append((kind, data))
    async def send(frame):
        frames.append(frame)
        wire.append(("pcm", frame))
    writer = PlaybackWindowWriter(window_bytes=25600, initial_window_bytes=40960,
                                  emit=emit, send_audio=send, check_cancel=lambda: None,
                                  on_first_audio=lambda seq: None)
    async def run():
        writer.begin_sentence("测试。", "NEUTRAL")
        await writer.write(bytes(40000))
        assert not frames
        await writer.write(bytes(10000))
        assert sum(len(f.pcm) for f in frames) == 40960
        await writer.write(bytes(20000))
        writer.end_sentence("测试。")
        await writer.finish()
    asyncio.run(run())
    assert validate_wire_ranges(wire) == [40960, 25600, 3440]
    assert sum(len(f.pcm) for f in frames) == 70000


def test_many_short_sentences_do_not_create_many_tiny_ready_descriptors():
    writer, wire, frames = make_writer()
    async def run():
        for _ in range(100):
            writer.begin_sentence("短句。", "NEUTRAL")
            await writer.write(bytes(640))
            writer.end_sentence("短句。")
        await writer.finish()
    asyncio.run(run())
    assert validate_wire_ranges(wire) == [25600, 25600, 12800]
    assert len([kind for kind, _ in wire if kind == "tts_sentence_start"]) == 100


@pytest.mark.parametrize("size", [640, 25600, 51200, 51202])
def test_short_tail_and_exact_window_multiple_finish_without_padding(size):
    writer, wire, frames = make_writer()
    async def run():
        writer.begin_sentence("测试。", "NEUTRAL")
        await writer.write(bytes(size))
        writer.end_sentence("测试。")
        await writer.finish()
    asyncio.run(run())
    validate_wire_ranges(wire)
    assert sum(len(f.pcm) for f in frames) == size
    assert wire[-1][0] == "tts_sentence_end"
    assert not writer.items and writer.buffered_bytes == 0


def test_cancelled_window_does_not_emit_a_late_tail():
    cancel = threading.Event()
    writer, wire, frames = make_writer(cancel=cancel)
    async def run():
        writer.begin_sentence("测试。", "NEUTRAL")
        await writer.write(bytes(640))
        cancel.set()
        with pytest.raises(PipelineCancelled):
            await writer.finish()
    asyncio.run(run())
    assert not wire and not frames


@pytest.mark.parametrize("value", [1, 5120, 16000, 25000, True, -25600, 25600.0])
def test_window_configuration_cannot_silently_shrink_into_an_unsafe_ready_queue(value):
    with pytest.raises(ValueError):
        make_writer(window=value)


def test_existing_receiver_ready_queue_and_ring_backpressure_accept_a_long_burst():
    writer, wire, _ = make_writer()
    async def generate():
        writer.begin_sentence("长句。", "NEUTRAL")
        # A fast fake producer is deliberate; model receiver backpressure next.
        for _ in range(500):
            await writer.write(bytes(4096))
        writer.end_sentence("长句。")
        await writer.finish()
    asyncio.run(generate())
    capacity = 256 * 1024
    available = written = consumed = 0
    queue = deque()
    maximum = 0
    started = False
    def consume():
        nonlocal available, consumed, started
        while queue and queue[0] <= consumed:
            queue.popleft()
        if queue and available >= queue[0] - consumed:
            started = True
        assert started, "receiver could not start; incompatible range metadata"
        count = min(640, available)
        available -= count
        consumed += count
        while queue and queue[0] <= consumed:
            queue.popleft()
    for kind, data in wire:
        if kind == "tts_sentence_ready":
            queue.append(written + data["bytes"])
            maximum = max(maximum, len(queue))
            assert len(queue) <= 16
        elif kind == "pcm":
            remaining = len(data.pcm)
            while remaining:
                if available == capacity:
                    consume()
                count = min(remaining, capacity - available)
                available += count
                written += count
                remaining -= count
    while available:
        consume()
    assert consumed == 500 * 4096
    assert not queue and maximum <= 16
