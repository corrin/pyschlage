"""Replays the real lock's PIN calls, and checks the recorder with a fake lock."""

import asyncio
from pathlib import Path
from unittest.mock import patch
import uuid

from be479_codes import (
    TEST_NAME,
    TranscriptSession,
    decrypt,
    exercise,
    load,
    scrub,
    transcript,
    try_edges,
)
from be479_record import Recorder
import pytest

from pyschlage.aio import Lock
from pyschlage.ble import BleBackend, Session, uweave
from tests.ble.test_access_codes import FakeSense, stored
from tests.ble.test_session import CAT, sat

LOCK = Lock("front-door")
USER_ID = "00000000-0000-0000-0000-000000000000"
TRANSCRIPTS = sorted((Path(__file__).parent / "transcripts").glob("*.json"))


class FakeDoor(FakeSense):
    """A fake BE479 that also answers a state read."""

    def _peek(self, record):
        plain = super()._peek(record)
        if plain == uweave.read_lock_state():
            self.replies_with_envelope({1: 6, 2: 3, 17: {1: {0: {0: {1: {0: 1}}}}}})
        return plain

    async def read(self):
        await asyncio.sleep(0)
        return await super().read()


async def replay(calls):
    """Runs the exercise on a transcript and returns its result."""
    adds = [
        q[16][2]
        for q, _ in calls
        if q[1] == uweave.API_TRAIT and q[16][0] == 4 and q[16][1] == 0
    ]
    ids = [uuid.UUID(bytes=record[uweave.CODE_ID]) for record in adds]
    session = TranscriptSession(calls)
    with patch("pyschlage.ble._access_codes.uuid.uuid4", side_effect=ids):
        result = await exercise(
            BleBackend(session, USER_ID), LOCK, f"{adds[0][uweave.CODE_VALUE]:04d}"
        )
    assert not session.calls, "the real lock got more requests"
    return result


async def test_record_scrub_and_replay():
    door = FakeDoor(stored(77, "Private Name", 4271), stored(78, "Other Name", 42))
    events = []
    session = Session(Recorder(door, events))
    await session.open(sat(), CAT)
    result = await exercise(BleBackend(session, USER_ID), LOCK, "9753")
    assert result["plain code"] is result["code with two windows"] is True
    assert (
        result["other codes unchanged"]
        and result["a state read does not disturb a code read"]
    )

    trace = {
        "model": "BE479",
        "firmware": "test",
        "utc": "",
        "sessions": [events],
        "result": result,
    }
    shared = str(transcript(trace, sat()))
    for private in ("Private", "Other", "4271", "9753", CAT.hex(), sat().hex()):
        assert private not in shared
    calls, _ = scrub(decrypt(events, sat()))
    assert await replay(calls) == result


@pytest.mark.parametrize("path", TRANSCRIPTS, ids=lambda path: path.stem)
async def test_the_library_still_works_with_the_real_lock(path):
    recorded = load(path)
    assert await replay(recorded["calls"]) == recorded["result"]


@pytest.mark.parametrize("path", TRANSCRIPTS, ids=lambda path: path.stem)
def test_a_transcript_has_only_made_up_codes(path):
    for request, reply in load(path)["calls"]:
        if request[1] != uweave.API_TRAIT or request[16][0] != uweave.TRAIT_ACCESS_CODE:
            continue
        records = (
            [request[16].get(2)]
            if request[16][1] in (0, 1)
            else [reply[17][17]]
            if request[16][1] == 5
            else []
        )
        for record in records:
            assert record.get(1, TEST_NAME) == TEST_NAME or record[1].startswith(
                "Person "
            )
            assert record[2] < 1100
            assert record.get(0, bytes(16))[:15] == bytes(15)


async def test_edges_leave_nothing_behind():
    door = FakeDoor(stored(77, "Private Name", 4271))
    session = Session(door)
    await session.open(sat(), CAT)
    result = await try_edges(session, "9753")
    assert set(result.values()) == {"unchanged"}
    assert door.records == [stored(77, "Private Name", 4271)]
