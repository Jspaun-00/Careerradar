"""Remembers how each job source did across scans, so a failure means something.

One bad scan is noise (a timeout, a rate limit). A source that fails the same way 3 scans in a row is a pattern:
- "gone" (HTTP 404/410): the company moved or closed that board.
- "blocked" (HTTP 401/403): the site refuses automated requests.
Those two are paused and re-checked once a week; a success at any point clears the history.
Rate limits, timeouts and server errors are temporary and are never paused.

Store: auto_applier/logs/source_health.json (small; the last 12 outcomes per source).
"""
import json
import os
import re
import threading
from datetime import datetime, timedelta
from typing import Dict, Iterable, Optional

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "auto_applier", "logs", "source_health.json")
PAUSE_AFTER = 3          # consecutive failures of a lasting kind before pausing
RETRY_DAYS = 7           # paused sources are tried again after this long
HISTORY = 12
_LOCK = threading.Lock()

KINDS = {
    "gone": ("Board not found",
             "The company moved or closed this job board (HTTP 404). Nothing to do on your side: after "
             f"{PAUSE_AFTER} failed scans it is paused and re-checked weekly. If the company now posts on a new "
             "board, a LinkedIn or Indeed find re-adds it automatically."),
    "blocked": ("Site blocks automated access",
                "The careers site refuses requests that don't come from a signed-in browser (HTTP 403). Its roles "
                "still reach you through the LinkedIn and Indeed sweeps. Paused after "
                f"{PAUSE_AFTER} scans and re-checked weekly."),
    "rate_limited": ("Rate-limited",
                     "The site asked us to slow down (HTTP 429), usually after several scans close together. It "
                     "clears by itself within about an hour. Spacing out manual scans avoids it."),
    "timeout": ("Timed out", "The site was slow to answer this time. Usually gone by the next scan."),
    "server_error": ("Site error", "The site had a server error (HTTP 5xx). Temporary, on their side."),
    "error": ("Unexpected error", "Something unexpected. If it repeats for several scans, server.log has the details."),
}
LASTING = {"gone", "blocked"}


def classify(error: str) -> str:
    e = error or ""
    if re.search(r"HTTP 4(?:04|10)\b", e):
        return "gone"
    if re.search(r"HTTP 40[13]\b", e):
        return "blocked"
    if re.search(r"429|rate.?limit", e, re.I):
        return "rate_limited"
    if re.search(r"timeout|timed out|connecterror|connect error|remoteprotocol|readerror", e, re.I):
        return "timeout"
    if re.search(r"HTTP 5\d\d\b", e):
        return "server_error"
    return "error"


def _now() -> datetime:
    return datetime.now().replace(microsecond=0)


def load(path: str = "") -> Dict:
    try:
        with open(path or PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("sources"), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"sources": {}, "scans": 0}


def _save(data: Dict, path: str = "") -> None:
    path = path or PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


def should_skip(name: str, now: Optional[datetime] = None, data: Optional[Dict] = None) -> bool:
    rec = (data or load())["sources"].get(name) or {}
    until = rec.get("paused_until")
    return bool(until and (now or _now()).isoformat() < until)


def paused_until(name: str, data: Optional[Dict] = None) -> str:
    until = ((data or load())["sources"].get(name) or {}).get("paused_until") or ""
    return until[:10]


def record(health: Iterable[Dict], now: Optional[datetime] = None, path: str = "") -> Dict:
    """Folds one scan's health log into the history. Never raises."""
    now = now or _now()
    try:
        with _LOCK:
            data = load(path)
            data["scans"] = int(data.get("scans", 0)) + 1
            data["updated"] = now.isoformat()
            for h in health:
                name, status = h.get("source"), h.get("status")
                if not name or status == "PAUSED" or name == "Direct-ATS discovery":
                    continue
                rec = data["sources"].setdefault(name, {"history": [], "consecutive": 0})
                # PARTIAL: some requests failed, others worked (e.g. LinkedIn rate-limited, Indeed fine).
                # Tracked so a repeat shows up, but a source that still delivers is never paused.
                failed = status in ("WARN", "PARTIAL")
                kind = classify(h.get("error", "")) if failed else None
                rec["history"] = (rec.get("history") or [])[-(HISTORY - 1):] + [
                    {"ts": now.isoformat(), "status": status, **({"kind": kind, "error": (h.get("error") or "")[:160]} if failed else {"count": h.get("count", 0)})}]
                rec["seen_scan"] = data["scans"]
                if failed:
                    rec["consecutive"] = int(rec.get("consecutive", 0)) + 1
                    rec["kind"] = kind
                    rec.setdefault("first_failed", now.isoformat())
                    rec["partial"] = status == "PARTIAL"
                    if status == "WARN" and kind in LASTING and rec["consecutive"] >= PAUSE_AFTER:
                        rec["paused_until"] = (now + timedelta(days=RETRY_DAYS)).isoformat()
                else:
                    rec.update(consecutive=0, kind=None, partial=False, last_ok=now.isoformat())
                    rec.pop("first_failed", None)
                    rec.pop("paused_until", None)
            # forget sources that stopped being scanned (removed boards) and aren't paused
            for name in [n for n, r in data["sources"].items()
                         if data["scans"] - int(r.get("seen_scan", 0)) >= 3 and not r.get("paused_until")]:
                del data["sources"][name]
            _save(data, path)
            return data
    except Exception as e:
        print(f"[source health] not recorded: {e}")
        return {}


def summary(path: str = "", now: Optional[datetime] = None) -> Dict:
    """What the Sources drawer shows: paused, failing (temporary vs persistent), and plain-language reasons."""
    data = load(path)
    now_iso = (now or _now()).isoformat()
    rows = []
    for name, rec in data["sources"].items():
        if not rec.get("consecutive") and not rec.get("paused_until"):
            continue
        kind = rec.get("kind") or "error"
        title, why = KINDS.get(kind, KINDS["error"])
        paused = bool(rec.get("paused_until") and now_iso < rec["paused_until"])
        last = (rec.get("history") or [{}])[-1]
        rows.append({
            "source": name, "kind": kind, "title": title, "why": why,
            "consecutive": rec.get("consecutive", 0), "first_failed": rec.get("first_failed"),
            "last_ok": rec.get("last_ok"), "paused_until": rec.get("paused_until") if paused else None,
            "state": "paused" if paused else ("persistent" if rec.get("consecutive", 0) >= PAUSE_AFTER else "watching"),
            "last_error": last.get("error", ""), "partial": bool(rec.get("partial")),
        })
    order = {"persistent": 0, "paused": 1, "watching": 2}
    rows.sort(key=lambda r: (order[r["state"]], -r["consecutive"], r["source"]))
    return {"scans": data.get("scans", 0), "updated": data.get("updated"), "rows": rows,
            "pause_after": PAUSE_AFTER, "retry_days": RETRY_DAYS}
