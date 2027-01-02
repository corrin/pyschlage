"""Records the calls of a real BE479 and replays them without the lock.

Each `exercise` function is one sequence that both the door and the tests run. The door's
encrypted recording stays private. `transcript` decrypts it offline and replaces
every name, PIN and ID, so the result can be committed.
"""

import ast
import asyncio
import json
from pathlib import Path
import time
import uuid

import cbor2
from Crypto.Cipher import AES

from pyschlage.aio import Lock, NewAccessCode, Setting
from pyschlage.ble import BleBackend, Session, crypto, uweave
from pyschlage.ble.session import parse_connection_response
from pyschlage.code import DaysOfWeek, MultiRecurringSchedule, RecurringSchedule
from pyschlage.exceptions import BleSessionError, UWeaveError

TEST_NAME = "lcm-test"
# The lock stores a user ID with each change. Any UUID works, but a replay must
# send the one that was recorded.
USER_ID = "7363686c-6167-652d-626c-652d686f6d65"
TWO_WINDOWS = MultiRecurringSchedule(
    RecurringSchedule(DaysOfWeek(sun=False, sat=False), 8, 30, 17, 45),
    RecurringSchedule(
        DaysOfWeek(mon=False, tue=False, wed=False, thu=False, fri=False), 10, 0, 12, 0
    ),
)


def by_id(codes):
    return {code.access_code_id: code for code in codes}


async def remove_test_codes(ble, lock):
    for code in await ble.get_access_codes(lock):
        if code.name.startswith(TEST_NAME):
            await ble.delete_access_code(code)


async def exercise(ble, lock, digits):
    """Lists, adds and deletes codes. Every code it adds is disabled.

    `digits` must not be in use.
    """
    start = by_id(await ble.get_access_codes(lock))
    during, state = await asyncio.gather(
        ble.get_access_codes(lock), ble.get_state(lock)
    )
    result = {
        "codes": len(start),
        "a state read does not disturb a code read": by_id(during) == start,
        "locked": state.is_locked,
    }
    for label, schedule in (
        ("plain code", None),
        ("code with two windows", TWO_WINDOWS),
    ):
        try:
            code = NewAccessCode(TEST_NAME, digits, schedule, disabled=True)
            await ble.add_access_code(lock, code)
            result[label] = True
        except BleSessionError as ex:
            result[label] = str(ex)
        await remove_test_codes(ble, lock)
    result["other codes unchanged"] = by_id(await ble.get_access_codes(lock)) == start
    return result


ALL_DAY = bytes((0, 0, 23, 59, 0x7F))
# Records that the library refuses to send, to learn what the lock does with them.
EDGES = {
    "a name cut inside a letter": {uweave.CODE_NAME: TEST_NAME + "x" * 39 + "\u00eb"},
    "an empty name": {uweave.CODE_NAME: ""},
    "a schedule of zeros": {uweave.CODE_SCHEDULE_1: bytes(5)},
}


async def try_edges(session, digits):
    """Adds each of EDGES, disabled, reads it back and deletes it.

    `digits` must not be in use.
    """
    result = {}
    for label, change in EDGES.items():
        record = {
            uweave.CODE_ID: uuid.uuid4().bytes,
            uweave.CODE_NAME: TEST_NAME,
            uweave.CODE_VALUE: int(digits),
            uweave.CODE_SCHEDULE_1: ALL_DAY,
            uweave.CODE_SCHEDULE_2: bytes(5),
            uweave.CODE_DISABLED: 1,
        } | change
        await session.call(uweave.add_access_code(record))
        await session.call(uweave.select_access_codes())
        stored, others = None, set()
        more = True
        while more:
            reply = await session.call(uweave.read_access_code())
            more = reply.get(uweave.CODE_MORE)
            if reply.get(uweave.CODE_ID) == record[uweave.CODE_ID]:
                stored = reply
            else:
                others.add(reply.get(uweave.CODE_VALUE))
        if stored is None:
            result[label] = "not on the lock"
            continue
        names = {uweave.CODE_NAME: "name", uweave.CODE_VALUE: "digits"}
        changed = [names.get(k, k) for k in record if stored.get(k) != record[k]]
        result[label] = f"changed: {changed}" if changed else "unchanged"
        # The lock can store digits other than those it got, and deletes by digits.
        if stored[uweave.CODE_VALUE] in others:
            raise RuntimeError("the lock gave the test code the digits of a real one")
        await session.call(uweave.delete_access_code(stored[uweave.CODE_VALUE]))
    return result


async def exercise_empty(ble, lock, digits):
    """Lists the codes of a lock that has none, then adds and deletes the first."""
    result = {}
    try:
        result["codes"] = len(await ble.get_access_codes(lock))
        code = NewAccessCode(TEST_NAME, digits, disabled=True)
        added = await ble.add_access_code(lock, code)
        result["first code"] = True
        await ble.delete_access_code(added)
        result["codes after"] = len(await ble.get_access_codes(lock))
    except (BleSessionError, UWeaveError) as ex:
        result["error"] = str(ex)
    return result


async def time_relock(ble, lock, delay, sleep, clock):
    """Unlocks the bolt and returns when it relocked, as the seconds (after, by).

    Returns None if it is still unlocked 30 seconds late. With a delay of 0, it
    returns None after 300 seconds.
    """
    # Lock first, because an unlock of an unlocked bolt may not start the timer.
    await ble.set_locked(lock, True)
    await sleep(3)
    await ble.set_locked(lock, False)
    start = clock()
    # A session can send only 255 records, so read often only near the delay.
    near = max(delay - 6, 1) if delay else 301
    polls = [*range(15, near, 15), *(range(near, delay + 31) if delay else ())]
    seen_unlocked = 0.0
    for due in polls:
        await sleep(max(0.0, due - (clock() - start)))
        state = await ble.get_state(lock)
        now = round(clock() - start, 1)
        if state.is_locked:
            return seen_unlocked, now
        seen_unlocked = now
    return None


async def exercise_auto_lock(ble, lock, sleep=asyncio.sleep, clock=time.monotonic):
    """Reads the settings, then sets auto-lock delays and times the bolt.

    It leaves the delay changed and the bolt unlocked. `restore_auto_lock` puts
    them right.
    """

    async def store(seconds):
        await ble.set_setting(lock, Setting.AUTO_LOCK_TIME, seconds)
        return (await ble.get_setting(lock, Setting.AUTO_LOCK_TIME)).auto_lock_time

    result = {"settings": {}, "stored": {}, "relocked on time": {}, "seconds": {}}
    for setting in Setting:
        try:
            read = await ble.get_setting(lock, setting)
            result["settings"][setting.value] = int(getattr(read, setting.value))
        except (BleSessionError, UWeaveError) as ex:
            result["settings"][setting.value] = str(ex)
    start = result["settings"][Setting.AUTO_LOCK_TIME.value]
    if not isinstance(start, int) or await store(start) != start:
        raise RuntimeError("the lock did not keep its own auto-lock delay")
    for delay in (15, 60, 255, 0):
        label = str(delay)
        result["stored"][label] = await store(delay)
        seconds = await time_relock(ble, lock, delay, sleep, clock)
        result["seconds"][label] = seconds
        result["relocked on time"][label] = (
            seconds is None
            if delay == 0
            else seconds is not None and abs(seconds[1] - delay) <= 5
        )
    try:
        result["stored"]["300"] = await store(300)
    except UWeaveError as ex:
        result["stored"]["300"] = str(ex)
    return result


async def restore_auto_lock(new_session, seconds, attempts=10, wait=5):
    """Stores the auto-lock delay, locks the bolt, and checks both."""
    for attempt in range(1, attempts + 1):
        try:
            async with new_session() as session:
                ble, lock = BleBackend(session, USER_ID), Lock("")
                await ble.set_setting(lock, Setting.AUTO_LOCK_TIME, seconds)
                await ble.set_locked(lock, True)
                await asyncio.sleep(min(wait, 3))
                read = await ble.get_setting(lock, Setting.AUTO_LOCK_TIME)
                locked = (await ble.get_state(lock)).is_locked
                if read.auto_lock_time == seconds and locked:
                    return
                problem = f"delay {read.auto_lock_time}, locked {locked}"
        except Exception as ex:  # noqa: BLE001 - any failure is worth another try
            problem = type(ex).__name__
        print(f"auto-lock restore attempt {attempt} failed: {problem}")
        await asyncio.sleep(wait)
    raise RuntimeError("auto-lock is not restored; run the restore again")


async def read_records(session):
    """Reads each code as the lock stores it, so that it can be put back exactly."""
    await session.call(uweave.select_access_codes())
    records = []
    more = True
    while more:
        try:
            reply = await session.call(uweave.read_access_code())
        except UWeaveError:
            if records:
                raise
            return []
        if not isinstance(reply, dict) or uweave.CODE_ID not in reply:
            if records:
                raise RuntimeError("the lock stopped in the middle of its codes")
            return []
        more = reply.pop(uweave.CODE_MORE, 0)
        records.append(reply)
    return records


async def delete_records(session, records):
    """Deletes each of the codes. `restore` puts them back."""
    for record in records:
        await session.call(uweave.delete_access_code(record[uweave.CODE_VALUE]))


async def restore(new_session, records, attempts=10, wait=5):
    """Puts codes back exactly as `read_records` returned them, and checks them.

    `new_session` returns an async context manager that connects and signs in.
    Each attempt adds only what the lock does not have, so this can run again
    after a failure.
    """

    def in_order(items):
        return sorted(items, key=lambda record: record[uweave.CODE_ID])

    for attempt in range(1, attempts + 1):
        try:
            async with new_session() as session:
                present = await read_records(session)
                for record in present:
                    if record[uweave.CODE_NAME].startswith(TEST_NAME):
                        await delete_records(session, [record])
                ids = {record[uweave.CODE_ID] for record in present}
                for record in records:
                    if record[uweave.CODE_ID] not in ids:
                        await session.call(uweave.add_access_code(record))
                if in_order(await read_records(session)) == in_order(records):
                    return
                problem = "the codes on the lock differ from the saved ones"
        except Exception as ex:  # noqa: BLE001 - any failure is worth another try
            problem = type(ex).__name__
        print(f"restore attempt {attempt} failed: {problem}")
        await asyncio.sleep(wait)
    raise RuntimeError("the codes are not restored; run the restore again")


def decrypt(events, sat):
    """Returns the (request, reply) pairs of a recording, without the sign-in."""
    data = [bytes.fromhex(event["data"]) for event in events]
    client_random = data[0][-crypto.RANDOM_LEN :]
    _flag, server_random = parse_connection_response(data[1])
    _record, sat_tag = crypto.extend_sat(
        crypto.decode_token(sat), client_random, server_random
    )
    key, session_id = crypto.derive_session(client_random, server_random, sat_tag)

    def plain(record, direction, counter):
        nonce = crypto.record_nonce(session_id, direction, counter)
        cipher = AES.new(key, AES.MODE_EAX, nonce=nonce, mac_len=crypto.MAC_LEN)
        return cbor2.loads(
            cipher.decrypt_and_verify(
                record[: -crypto.MAC_LEN], record[-crypto.MAC_LEN :]
            )
        )

    ops = [event["op"] for event in events]
    if ops[:4] != ["hello", "read", "write", "read"] or ops[4:] != ["write", "read"] * (
        len(ops[4:]) // 2
    ):
        raise ValueError("the recording is not whole calls")
    pairs = [
        (
            plain(data[i], crypto.APP_TO_LOCK, n),
            plain(data[i + 1], crypto.LOCK_TO_APP, n),
        )
        for n, i in enumerate(range(4, len(data), 2), 1)
    ]
    return pairs[1:]


def scrub(pairs):
    """Replaces each name, PIN and ID of a code with the same made-up one."""
    made_up = {
        uweave.CODE_ID: {},
        uweave.CODE_NAME: {TEST_NAME: TEST_NAME},
        uweave.CODE_VALUE: {},
    }

    def replace(key, value):
        known = made_up[key]
        if value not in known:
            n = len(known) + 1
            known[value] = {
                uweave.CODE_ID: lambda: n.to_bytes(16, "big"),
                uweave.CODE_NAME: lambda: f"Person {n}",
                # Keep a leading zero, because the lock sends digits as a number.
                uweave.CODE_VALUE: lambda: n if value < 1000 else 1000 + n,
            }[key]()
        return known[value]

    def record(fields):
        return {k: replace(k, v) if k in made_up else v for k, v in fields.items()}

    clean = []
    for request, reply in pairs:
        params = request.get(uweave.PARAMS) or {}
        if (
            request[uweave.API_ID] == uweave.API_TRAIT
            and params[0] == uweave.TRAIT_ACCESS_CODE
        ):
            if params[1] in (0, 1):
                request = request | {uweave.PARAMS: params | {2: record(params[2])}}
            result = reply.get(uweave.RESULT)
            stored = result.get(uweave.RESULT) if isinstance(result, dict) else None
            if params[1] == 5 and isinstance(stored, dict):
                reply = reply | {
                    uweave.RESULT: result | {uweave.RESULT: record(stored)}
                }
        clean.append((request, reply))
    return clean, made_up


def transcript(trace, sat):
    """Returns the shareable transcript of a recording."""
    pairs, made_up = scrub(decrypt(trace["sessions"][0], sat))
    lines = [[repr(request), repr(reply)] for request, reply in pairs]
    text = json.dumps(lines)
    private = [
        repr(v)
        for key in (uweave.CODE_ID, uweave.CODE_NAME)
        for v in made_up[key]
        if v != TEST_NAME
    ]
    if any(value in text for value in private):
        raise ValueError("a private value is still in the transcript")
    return {k: trace[k] for k in ("model", "firmware", "utc")} | {
        "result": trace["result"],
        "calls": lines,
    }


def load(path: Path):
    """Returns a transcript with its calls as Python values."""
    data = json.loads(path.read_text(encoding="utf-8"))
    data["calls"] = [tuple(map(ast.literal_eval, pair)) for pair in data["calls"]]
    return data


class TranscriptSession(Session):
    """A session that replies as the real lock did, and refuses other requests."""

    def __init__(self, calls):
        super().__init__(channel=None)
        self._cipher = crypto.RecordCipher(bytes(16), bytes(16))
        self.calls = list(calls)

    async def _round_trip(self, _cipher, record):
        # A real exchange lets other tasks run, which sets the order of calls.
        await asyncio.sleep(0)
        if not self.calls:
            raise AssertionError("the real lock got no more requests")
        request, reply = self.calls.pop(0)
        sent = cbor2.loads(record)
        if sent != request:
            raise AssertionError(f"sent {sent}, but the real lock got {request}")
        return cbor2.dumps(reply)
