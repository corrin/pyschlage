# Recordings of a real Schlage Sense BE479

These tools record what a real BE479 replies and replay it against pyschlage
without the lock. They live only on this branch of corrin/pyschlage.

To test new pyschlage code, merge it into this branch and push. The `Recorder`
workflow then replays each file in `transcripts`. A replay fails if the library
sends a different request or reads a reply differently. If the library must send
something new, record the lock again.

| File | Use when |
|---|---|
| `be479_codes.py` | Recording and replaying access codes and auto-lock. A transcript has made-up names, PINs and IDs, so it can be committed |
| [`be479_record.py`](be479_record.md) | Recording any session with the lock. The recording is encrypted and stays private |
| [`be479_commission.py`](be479_commission.md) | Finding out how far an interrupted pairing got |

```sh
uv run --group test python -m pytest tools/recorder
```
