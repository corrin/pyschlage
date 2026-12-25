# Replaying a BE479 reconnect

A single state read can be recorded on a paired Sense and replayed offline.
A regression in request encoding, authentication or response handling can
then be reproduced without another Bluetooth connection. Replay requires
the same local owner credentials used during capture.

Install the development dependencies with `uv sync --locked --extra ble --group dev`.
Windows file protection also requires `uv pip install pywin32`.

## Reconnect after a battery change

Start with an already paired BE479. Keep the door open and keep the physical
key available. Use the same firmware, client revision, adapter and saved owner
throughout a trial. Give one client exclusive use of the adapter. Restore
normal polling after the trial and check that the integration reads the lock.

1. Record two independent connections while the lock has power. Verify both
   state reads against the bolt. This controls for ordinary disconnects.
2. Record a normal battery replacement and a prolonged loss of power as
   separate trials. For a flat battery incident, note how long the lock was
   without power and whether a baseline recording exists. Do not intentionally
   drain batteries. Record the battery type and duration separately.
3. Reconnect with the original owner after power returns. Record the first
   attempt and a new connection after the lock has finished starting up.
   Use a different private path each time. Preserve failed captures too.
4. Check the physical bolt position against each reading. An unknown position
   is inconclusive. Verify a second position by moving the thumbturn manually.
   Do not reset, pair again or change saved credentials during the trial.

Run this offline on each recording. It needs no owner input.

```sh
python -m scripts.be479_record summary "$CANDIDATE"
```

Share only the summary, model, firmware, client revision, transport, power
interval, time since power returned and whether the position matched.
Keep the traces and owner private. The summary reports whether a state read
completed and whether the lock requested a fresh Cloud Access Token (CAT).
Version 1 has no flag. A missing reply leaves the request unknown.
A request alone does not establish why a connection failed.

A passing trial needs fresh, accurate state reads with the original owner
after power returns and on the next connection. Report any manual recovery
separately. Offline replay checks a recording but cannot establish recovery.

## Offline replay

Run the following in a dedicated process with the decoded recording and
owner mapping (`stage`, `sat`, `cat`) held in memory.

```python
from scripts.be479_record import replay

report = await replay(trace, owner)
```

This call does no file or Bluetooth I/O. It uses the last RANDOM_LEN bytes of
the recorded hello for one session nonce. Run it alone because the nonce
substitution temporarily affects the session module. It checks outgoing bytes,
order, monotonic timestamps, authentication, integer state and full consumption.
The original trace stores only report[0]. Compare the returned report in memory
if an independent complete report is available. Never log either input or the
report. Timing is checked, not simulated. Errors and incomplete traces fail.

Run local boundary tests with
`uv run --no-sync python -m pytest -q scripts/test_be479_record.py`.
They use no hardware or private recording. The real regression is opt-in.

## Recording a state read

Use a dedicated connected Bleak client without an existing subscription on
the lock characteristic. Only one subscriber can receive the Bluetooth events from a shared ESPHome proxy.

```python
from pathlib import Path
from scripts.be479_record import capture, load_trace, replay

candidate = Path("candidate.trace.json")
await capture(candidate, owner, firmware, client=client)
```

Pass an absolute private path outside Git in place of the example filename.
The caller retains the connection. Capture subscribes, authenticates, reads
state and unsubscribes. It sends GATT requests without commanding changes to
the bolt, credentials, settings or keypad. It never persists the owner.

For a direct adapter, the CLI accepts owner JSON via a private stdin pipe
from the local harness. Do not put credentials in arguments or shell history.
Run from the project root with the environment activated.

```sh
python -m scripts.be479_record record "$CANDIDATE" --address "$ADDRESS" --firmware "$FIRMWARE"
python -m scripts.be479_record replay "$CANDIDATE"
```

Windows files use CurrentUser DPAPI with no prefix. POSIX files are private
mode 0600 JSON on a filesystem enforcing POSIX permissions. Output paths must
be unused. Keep traces on the originating host. Replay the candidate offline
with `await replay(load_trace(candidate), owner)`. Check firmware, version,
time, event count and reported state against the observation before replacing
the prior private recording. A reconnect cannot verify commissioning.
