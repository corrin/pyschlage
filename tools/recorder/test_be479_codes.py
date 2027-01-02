"""Replays the real lock's PIN calls, and checks the recorder with a fake lock."""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch
import uuid

from be479_codes import (
    TEST_NAME,
    USER_ID,
    TranscriptSession,
    decrypt,
    delete_records,
    exercise,
    exercise_auto_lock,
    exercise_empty,
    load,
    read_records,
    restore,
    restore_auto_lock,
    scrub,
    transcript,
    try_edges,
)
from be479_record import Recorder
import pytest

from pyschlage.aio import Lock
from pyschlage.ble import BleBackend, Session, uweave
from pyschlage.exceptions import BleSessionError
from tests.ble.test_access_codes import FakeSense, stored
from tests.ble.test_session import CAT, sat

LOCK = Lock("front-door")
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


async def replay(calls, scenario=exercise):
    """Runs the scenario on a transcript and returns its result."""
    adds = [
        q[16][2]
        for q, _ in calls
        if q[1] == uweave.API_TRAIT and q[16][0] == 4 and q[16][1] == 0
    ]
    ids = [uuid.UUID(bytes=record[uweave.CODE_ID]) for record in adds]
    session = TranscriptSession(calls)
    with patch("pyschlage.ble._access_codes.uuid.uuid4", side_effect=ids):
        result = await scenario(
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
    if path.stem == "auto-lock":
        result = await replay_auto_lock(recorded["calls"])
        assert result == recorded["result"] | {"seconds": result["seconds"]}
        return
    scenario = exercise_empty if path.stem == "no-access-codes" else exercise
    assert await replay(recorded["calls"], scenario) == recorded["result"]


@pytest.mark.parametrize("path", TRANSCRIPTS, ids=lambda path: path.stem)
def test_a_transcript_has_only_made_up_codes(path):
    for request, reply in load(path)["calls"]:
        if request[1] != uweave.API_TRAIT or request[16][0] != uweave.TRAIT_ACCESS_CODE:
            continue
        records = (
            [request[16].get(2)]
            if request[16][1] in (0, 1)
            else [reply[17].get(17, {})]
            if request[16][1] == 5
            else []
        )
        for record in filter(lambda record: 0 in record or 2 in record, records):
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


PRIVATE = [stored(n, f"Private {n}", 4000 + n, _5=n % 2) for n in range(1, 11)]


class DroppingDoor(FakeDoor):
    """A fake BE479 whose connection drops after each count of writes in `drops`.

    If `late`, the lock still does what the last write asked.
    """

    def __init__(self, *records, drops=(), late=False):
        super().__init__(*records)
        self.drops = list(drops)
        self.late = late
        self.count = 0

    async def write(self, record):
        self.count += 1
        if self.drops and self.count > self.drops[0]:
            self.drops.pop(0)
            self.count = 0
            if self.late:
                await super().write(record)
            raise BleSessionError("dropped")
        await super().write(record)


def sessions_on(door):
    @asynccontextmanager
    async def new_session():
        # A new connection starts a new key and new counters on a real lock.
        fresh = DroppingDoor(drops=door.drops, late=door.late)
        fresh.records = door.records
        session = Session(fresh)
        try:
            await session.open(sat(), CAT)
            yield session
        finally:
            door.records, door.drops = fresh.records, fresh.drops

    return new_session


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("drops", [[], [4], [7, 3, 15], [1, 1, 20, 9]])
async def test_restores_all_codes_after_dropped_connections(drops, late):
    door = DroppingDoor(*PRIVATE, late=late)
    new_session = sessions_on(door)
    async with new_session() as session:
        saved = await read_records(session)
    assert saved == PRIVATE
    door.drops = list(drops)
    try:
        async with new_session() as session:
            await delete_records(session, saved)
    except BleSessionError:
        pass
    await restore(new_session, saved, wait=0)
    assert sorted(door.records, key=lambda r: r[0]) == PRIVATE
    assert not door.drops


async def test_restore_removes_a_throwaway_and_reports_a_difference():
    door = DroppingDoor(PRIVATE[0], stored(99, TEST_NAME, 9753))
    await restore(sessions_on(door), PRIVATE, wait=0)
    assert door.records == PRIVATE
    door.records[0] = door.records[0] | {2: 1234}
    with pytest.raises(RuntimeError, match="not restored"):
        await restore(sessions_on(door), PRIVATE, attempts=2, wait=0)


async def test_records_a_lock_with_no_codes():
    door = FakeDoor()
    events = []
    session = Session(Recorder(door, events))
    await session.open(sat(), CAT)
    result = await exercise_empty(BleBackend(session, USER_ID), LOCK, "9753")
    assert result == {"codes": 0, "first code": True, "codes after": 0}
    calls, _ = scrub(decrypt(events, sat()))
    assert await replay(calls, exercise_empty) == result


class AutoLockDoor(FakeSense):
    """A fake BE479 with a bolt and an auto-lock timer, on a clock of its own."""

    def __init__(self, *, cap=255, relocks=True):
        super().__init__()
        self.now = 0.0
        self.cap = cap
        self.relocks = relocks
        self.settings = {3: 1, 5: 255, 9: 0, 11: 3, 13: 1}
        self.unlocked_at = None

    async def sleep(self, seconds):
        self.now += seconds

    @property
    def bolt(self):
        delay = self.settings[5]
        armed = self.relocks and delay and self.unlocked_at is not None
        if armed and self.now - self.unlocked_at >= delay:
            self.unlocked_at = None
        return int(self.unlocked_at is None)

    def _result(self, params):
        trait, attribute = params[0], params[1]
        if trait == uweave.TRAIT_LOCK_CONFIG and attribute in self.settings:
            return self.settings[attribute]
        if trait == uweave.TRAIT_LOCK_CONFIG and attribute + 1 in self.settings:
            self.settings[attribute + 1] = min(params[2][0], self.cap)
            return {0: self.bolt}
        if trait == uweave.TRAIT_LOCK_DATA and attribute == uweave.LOCK_STATE_WRITE:
            self.unlocked_at = None if params[2][0] else self.now
            return {0: self.bolt}
        return super()._result(params)

    def _peek(self, record):
        plain = super()._peek(record)
        if plain == uweave.read_lock_state():
            report = {1: {0: {0: {1: {0: self.bolt}}}}}
            self.replies_with_envelope({1: 6, 2: 3, 17: report})
        return plain


async def replay_auto_lock(calls):
    """Runs the auto-lock sequence on a transcript, without waiting."""
    session = TranscriptSession(calls)
    door = AutoLockDoor()
    result = await exercise_auto_lock(
        BleBackend(session, USER_ID), LOCK, door.sleep, lambda: door.now
    )
    assert not session.calls, "the real lock got more requests"
    return result


async def auto_lock_on(door, events):
    session = Session(Recorder(door, events))
    await session.open(sat(), CAT)
    return await exercise_auto_lock(
        BleBackend(session, USER_ID), LOCK, door.sleep, lambda: door.now
    )


async def test_records_and_replays_auto_lock():
    events = []
    result = await auto_lock_on(AutoLockDoor(), events)
    assert result == {
        "settings": {
            "beeper_enabled": 1,
            "lock_and_leave_enabled": 1,
            "auto_lock_time": 255,
            "alarm_mode": 0,
            "alarm_sensitivity": 3,
        },
        "stored": {"15": 15, "60": 60, "255": 255, "0": 0, "300": 255},
        "relocked on time": {"15": True, "60": True, "255": True, "0": True},
        "seconds": {"15": (14, 15), "60": (59, 60), "255": (254, 255), "0": None},
    }
    calls, _ = scrub(decrypt(events, sat()))
    assert await replay_auto_lock(calls) == result


async def test_a_bolt_that_never_relocks_fits_in_one_session():
    result = await auto_lock_on(AutoLockDoor(relocks=False), [])
    assert result["relocked on time"] == {
        "15": False,
        "60": False,
        "255": False,
        "0": True,
    }


async def test_stops_if_the_lock_does_not_keep_its_own_delay():
    door = AutoLockDoor(cap=240)
    with pytest.raises(RuntimeError, match="did not keep"):
        await auto_lock_on(door, [])


async def test_restores_auto_lock_after_a_dropped_connection():
    door = AutoLockDoor()
    door.settings[5] = 0
    door.unlocked_at = 0.0
    tries = []

    @asynccontextmanager
    async def new_session():
        tries.append(1)
        if len(tries) < 3:
            raise BleSessionError("dropped")
        session = Session(door)
        await session.open(sat(), CAT)
        yield session

    await restore_auto_lock(new_session, 255, wait=0)
    assert (door.settings[5], door.bolt, len(tries)) == (255, 1, 3)
