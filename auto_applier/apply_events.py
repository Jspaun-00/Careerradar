"""Append-only log of application events (logs/apply_events.jsonl), one JSON object per line.

run_history.json keeps only the last 200 runs and the applied ledger has no dates, so daily metrics need their
own record: every finished auto-apply run ("run") and every job marked Applied ("marked_applied") adds a line.
Never rewritten, never trimmed; a line is ~200 bytes.
"""
import json
import os
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", "apply_events.jsonl")
_LOCK = threading.Lock()


def record(kind: str, **fields: Any) -> None:
    """Append one event; never raises (metrics must not break an apply)."""
    try:
        ev = {"ts": fields.pop("ts", None) or datetime.now().astimezone().isoformat(timespec="seconds"), "kind": kind}
        ev.update({k: v for k, v in fields.items() if v not in (None, "")})
        line = json.dumps(ev, ensure_ascii=False, default=str)
        with _LOCK:
            os.makedirs(os.path.dirname(PATH), exist_ok=True)
            with open(PATH, "a", encoding="utf-8") as f:
                f.write(line + "\n")
    except Exception:
        pass


def load(path: str = "") -> List[Dict[str, Any]]:
    out = []
    try:
        with open(path or PATH, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        continue
    except FileNotFoundError:
        pass
    return out
