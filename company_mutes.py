"""
Muted companies: companies (and the job boards behind them) you don't want to see for a while.

A muted company's jobs are dropped from scans and hidden from the feed (and so from the auto-apply
queue); its boards are not read at all. Saved or applied jobs stay visible. A mute lasts for a set
number of days or until you turn it back on, and an expired mute simply stops applying.

Stored in company_mutes.json next to this file:
  {"jobgether": {"name": "Jobgether", "until": "2027-01-17T10:00:00" | null, "muted_at": "...", "boards": ["lever:jobgether"]}}
"""
import json
import os
import re
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, Optional

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "company_mutes.json")

_SUFFIXES = re.compile(r"\b(inc|llc|ltd|corp|corporation|co|company|plc|gmbh|group|holdings|careers|jobs)\b")


def norm(name: Any) -> str:
    """'Jobgether, Inc.' / 'jobgether' / 'JOBGETHER' -> 'jobgether'."""
    s = str(name or "").lower().replace("&", " and ")
    s = _SUFFIXES.sub(" ", s)
    return re.sub(r"[^a-z0-9]+", "", s)


def load(path: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
    try:
        with open(path or PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save(data: Dict[str, Any], path: Optional[str] = None) -> None:
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "auto_applier"))
    from json_store import atomic_write_json
    atomic_write_json(path or PATH, data)


def _is_active(entry: Dict[str, Any], now: datetime) -> bool:
    until = entry.get("until")
    if not until:
        return True
    try:
        return datetime.fromisoformat(until) > now
    except ValueError:
        return False


def active(path: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
    """Mutes in force right now, keyed by normalized company name."""
    now = datetime.now()
    return {k: v for k, v in load(path).items() if isinstance(v, dict) and _is_active(v, now)}


def mute(name: str, days: Optional[float], board: Optional[str] = None, path: Optional[str] = None) -> Dict[str, Any]:
    key = norm(name)
    if not key:
        raise ValueError("company name is empty")
    data = load(path)
    entry = data.get(key) or {}
    boards = set(entry.get("boards") or [])
    if board:
        boards.add(str(board).lower())
    entry.update({
        "name": str(name).strip(),
        "until": (datetime.now() + timedelta(days=float(days))).isoformat(timespec="seconds") if days else None,
        "muted_at": datetime.now().isoformat(timespec="seconds"),
        "boards": sorted(boards),
    })
    data[key] = entry
    _save(data, path)
    return entry


def unmute(name: str, board: Optional[str] = None, path: Optional[str] = None) -> bool:
    """Ends the mute on this company, and any mute that was set from this board."""
    data = load(path)
    key, board = norm(name), str(board or "").lower()
    drop = [k for k, e in data.items() if k == key or (board and board in ((e or {}).get("boards") or []))]
    for k in drop:
        del data[k]
    if drop:
        _save(data, path)
    return bool(drop)


class Matcher:
    """Built once per scan / request from the active mutes."""

    def __init__(self, mutes: Optional[Dict[str, Dict[str, Any]]] = None):
        self.mutes = active() if mutes is None else mutes
        self.names = set(self.mutes)
        self.boards = {b for e in self.mutes.values() for b in (e.get("boards") or [])}

    def __bool__(self) -> bool:
        return bool(self.names)

    def company(self, name: Any) -> bool:
        return bool(self.names) and norm(name) in self.names

    def board(self, key: Optional[str], names: Iterable[Any] = ()) -> bool:
        if not self.names:
            return False
        if key and key.lower() in self.boards:
            return True
        return any(self.company(n) for n in names if n)
