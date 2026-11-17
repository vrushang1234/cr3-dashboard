"""Replay every diagnostics zip from the real robot placed in tests/fixtures/robot_captures/."""

import json
import zipfile
from pathlib import Path

import pytest

from backend.robot import feedback, wire
from backend.robot.feedback import Resynchroniser

CAPTURES = Path(__file__).resolve().parents[1] / "fixtures" / "robot_captures"


def test_replay_every_real_capture() -> None:
    zips = sorted(CAPTURES.glob("*.zip"))
    if not zips:
        pytest.skip("no real-robot diagnostics zip in tests/fixtures/robot_captures/ yet")
    for path in zips:
        with zipfile.ZipFile(path) as archive:
            raw = archive.read("feedback_raw.bin")
            chunks = json.loads(archive.read("feedback_chunks.json").decode("utf-8"))["chunks"]
            transcript = archive.read("transcript.jsonl").decode("utf-8")
            report = json.loads(archive.read("report.json").decode("utf-8"))
        sync = Resynchroniser()
        position = 0
        packets: list[bytes] = []
        for _t_ns, size in chunks:
            packets.extend(sync.feed(raw[position : position + size]))
            position += size
        assert position == len(raw), path.name
        for packet in packets:
            decoded = feedback.decode(packet)
            assert decoded.message_size == 1440
        expected = next(c for c in report["checks"] if c["id"] == "C05")["details"]
        if expected.get("packets_valid") is not None:
            assert len(packets) == expected["packets_valid"], path.name
        for line in transcript.splitlines():
            row = json.loads(line)
            if row["outcome"] == "reply":
                reply = wire.parse_reply(row["reply"])
                assert reply.error_id == row["error_id"], (path.name, row["command"])
