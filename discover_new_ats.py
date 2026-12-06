"""Find more employer job boards through Google, and add the ones that check out to the direct scan list.

Runs by itself from the app's scheduler (run_if_due, checked every hour while the app is open):
  weekly   SerpApi first (250 searches a month, resets monthly). Only pages Google indexed in the past week,
           so each run looks at new postings instead of re-reading the same results.
  monthly  Serper first (one-time credit balance), on the first app run of each calendar month. A full search
           with no date limit and 3 result pages per search, to catch anything the weekly runs missed.
Either mode falls back to the other provider if its own has no key or is down to its reserve.

The index (discovery_state.json, git-ignored) remembers when each mode last ran, every run's numbers, and the
boards that failed the feed check, so those aren't checked again for 30 days. Boards already scanned are never
re-added. Every new board is checked against its public job feed before it joins discovered_targets.json.

By hand:
    .venv/bin/python3 discover_new_ats.py                  # whatever is due now (same as the scheduler)
    .venv/bin/python3 discover_new_ats.py --mode weekly    # force a weekly run
    .venv/bin/python3 discover_new_ats.py --mode monthly   # force a monthly run
    .venv/bin/python3 discover_new_ats.py --status         # last runs and what's due; uses no searches
    .venv/bin/python3 discover_new_ats.py --dry-run        # print the searches; uses none
"""
import argparse
import asyncio
import json
import os
import threading
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

import httpx

import config_env
import discovered_targets as dt
from taxonomy import ATS_TARGETS

BASE = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.path.join(BASE, "discovery_state.json")

SERPAPI = "https://serpapi.com/search.json"
ACCOUNT = "https://serpapi.com/account.json"
SERPER = "https://google.serper.dev/search"
SERPER_ACCOUNT = "https://google.serper.dev/account"
SERPER_PAGES = 3           # Serper free plan returns 10 results a page; 1 credit each
RESERVE = 20               # searches / credits never spent by an automatic run
RECHECK_REJECTED_DAYS = 30

MODES: Dict[str, Dict[str, Any]] = {
    "weekly": {"providers": ("serpapi", "serper"), "recent": "qdr:w", "max": 30, "pages": 1},
    "monthly": {"providers": ("serper", "serpapi"), "recent": None, "max": 60, "pages": SERPER_PAGES},
}

# board host for the site: filter -> the ATS it belongs to
SITES = [
    ("job-boards.greenhouse.io", "greenhouse"),
    ("boards.greenhouse.io", "greenhouse"),
    ("jobs.ashbyhq.com", "ashby"),
    ("jobs.lever.co", "lever"),
    ("apply.workable.com", "workable"),
    ("recruitee.com", "recruitee"),
]

FEEDS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{s}/jobs",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{s}",
    "lever": "https://api.lever.co/v0/postings/{s}?mode=json&limit=1",
    "workable": "https://apply.workable.com/api/v1/widget/accounts/{s}",
    "recruitee": "https://{s}.recruitee.com/api/offers/",
}

_LOCK = threading.Lock()


# ---------- the index ----------

def load_state(path: Optional[str] = None) -> Dict[str, Any]:
    try:
        with open(path or STATE_PATH, "r", encoding="utf-8") as f:
            st = json.load(f)
    except Exception:
        st = {}
    st.setdefault("last_run", {})       # mode -> ISO time
    st.setdefault("runs", [])           # newest last, capped
    st.setdefault("rejected", {})       # board key -> ISO time it failed the feed check
    return st


def save_state(st: Dict[str, Any], path: Optional[str] = None) -> None:
    st["runs"] = st["runs"][-40:]
    tmp = (path or STATE_PATH) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=1)
    os.replace(tmp, path or STATE_PATH)


def due_mode(st: Dict[str, Any], now: Optional[datetime] = None) -> Optional[str]:
    """'monthly' on the first run of a new calendar month, else 'weekly' once 7 days have passed, else None."""
    now = now or datetime.now()
    last_m = st["last_run"].get("monthly")
    if not last_m or datetime.fromisoformat(last_m).strftime("%Y-%m") != now.strftime("%Y-%m"):
        return "monthly"
    last_w = st["last_run"].get("weekly")
    if not last_w or now - datetime.fromisoformat(last_w) >= timedelta(days=7):
        return "weekly"
    return None


# ---------- searching ----------

def build_queries(config: Dict, max_searches: int) -> List[Tuple[str, str]]:
    kws = [k.strip() for k in config.get("role_keywords", []) if k and k.strip()]
    groups = [kws[i:i + 6] for i in range(0, len(kws), 6)] or [["Program Manager"]]
    cities = []
    for p in config.get("profiles", []):
        if p.get("enabled", True) and p.get("id") != "us_national":
            c = (p.get("primary_location") or "").split(",")[0].strip()
            if c and c not in cities:
                cities.append(c)
    where = " OR ".join(f'"{c}"' for c in cities + ["Remote"])
    out = []
    # every board host gets the first keyword group before any host gets a second, so a small budget still covers all
    for g in groups:
        for host, ats in SITES:
            terms = " OR ".join(f'"{k}"' for k in g)
            out.append((ats, f"site:{host} ({terms}) ({where})"))
    return out[:max_searches]


def _key_for(provider: str) -> str:
    return os.environ.get("SERPER_API_KEY" if provider == "serper" else "SERPAPI_API_KEY", "").strip()


def searches_left(provider: str, key: str) -> int:
    if provider == "serper":
        r = httpx.get(SERPER_ACCOUNT, headers={"X-API-KEY": key}, timeout=20)
        r.raise_for_status()
        return int(r.json().get("balance", 0) or 0)
    r = httpx.get(ACCOUNT, params={"api_key": key}, timeout=20)
    r.raise_for_status()
    d = r.json()
    return int(d.get("plan_searches_left", d.get("total_searches_left", 0)) or 0)


def pick_provider(choice: str, order: Tuple[str, ...] = ("serpapi", "serper")):
    """(provider, key) for the first provider in `order` with a key (or the one asked for)."""
    for prov in ([choice] if choice in ("serper", "serpapi") else list(order)):
        key = _key_for(prov)
        if key:
            return prov, key
    return None, ""


def pick_with_budget(order: Tuple[str, ...], reserve: int) -> Tuple[Optional[str], str, int]:
    """First provider in `order` that has a key and more than `reserve` searches left."""
    for prov in order:
        key = _key_for(prov)
        if not key:
            continue
        try:
            left = searches_left(prov, key)
        except Exception as e:
            print(f"[discovery] {prov} balance check failed: {type(e).__name__}")
            continue
        if left > reserve:
            return prov, key, left
        print(f"[discovery] {prov} has {left} left (reserve {reserve}); trying the next provider")
    return None, "", 0


async def search(client: httpx.AsyncClient, provider: str, key: str, q: str, page: int = 1,
                 recent: Optional[str] = None) -> List[str]:
    """Result links for one search (one credit)."""
    if provider == "serper":
        body: Dict[str, Any] = {"q": q, "page": page}
        if recent:
            body["tbs"] = recent
        r = await client.post(SERPER, headers={"X-API-KEY": key, "Content-Type": "application/json"}, json=body, timeout=60)
        r.raise_for_status()
        return [o.get("link", "") for o in r.json().get("organic", [])]
    params: Dict[str, Any] = {"engine": "google", "q": q, "num": 100, "api_key": key}
    if recent:
        params["tbs"] = recent
    r = await client.get(SERPAPI, params=params, timeout=60)
    r.raise_for_status()
    return [o.get("link", "") for o in r.json().get("organic_results", [])]


async def verify(client: httpx.AsyncClient, ats: str, slug: str) -> bool:
    try:
        r = await client.get(FEEDS[ats].format(s=slug), timeout=10)
        return r.status_code == 200
    except Exception:
        return False


async def run(mode: str = "weekly", provider_choice: str = "auto", max_searches: Optional[int] = None,
              reserve: int = RESERVE, dry_run: bool = False) -> Dict[str, Any]:
    import database
    spec = MODES[mode]
    config = database.get_config()
    max_searches = max_searches or spec["max"]
    queries = build_queries(config, 10 ** 6)
    if dry_run:
        for _, q in queries[:max_searches]:
            print(q, f"[tbs={spec['recent']}]" if spec["recent"] else "")
        return {"mode": mode, "searches": 0, "added": []}

    config_env.load_env_file(os.path.join(BASE, ".env"))
    order = (provider_choice,) if provider_choice in ("serper", "serpapi") else spec["providers"]
    provider, key, left = pick_with_budget(order, reserve)
    st = load_state()
    started = datetime.now()
    if not provider:
        print(f"[discovery] {mode}: no provider with searches to spare; nothing searched.")
        st["runs"].append({"mode": mode, "at": started.isoformat(timespec="seconds"), "provider": None,
                           "searches": 0, "found": 0, "added": 0, "note": "no provider with searches to spare"})
        save_state(st)
        return {"mode": mode, "searches": 0, "added": []}
    budget = max(0, min(max_searches, left - reserve))
    pages = spec["pages"] if provider == "serper" else 1
    print(f"[discovery] {mode} via {provider}: {left} left, using up to {budget}"
          + (", past week only" if spec["recent"] else ", full search"))

    cutoff = started - timedelta(days=RECHECK_REJECTED_DAYS)
    rejected_recently = {k for k, t in st["rejected"].items() if datetime.fromisoformat(t) > cutoff}
    data = dt.load()
    known = {dt._key(a, t) for a in dt.SLUG_ATS + ("workday",) for t in list(ATS_TARGETS.get(a, [])) + data.get(a, [])}
    known |= set(data["_meta"]) | rejected_recently
    found: Dict[str, Tuple[str, str]] = {}
    used = 0
    async with httpx.AsyncClient(follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"}) as client:
        for ats, q in queries:
            if used >= budget:
                break
            links: List[str] = []
            for page in range(1, pages + 1):
                if used >= budget:
                    break
                try:
                    got = await search(client, provider, key, q, page, spec["recent"])
                except Exception as e:
                    print(f"  search error {type(e).__name__}: {str(e)[:80]} <- {q[:60]}")
                    got = []
                used += 1
                links += got
                if len(got) < 10:
                    break
            new_here = 0
            for link in links:
                a, slug = dt.extract_target(link)
                if a != ats or not slug:
                    continue
                k = dt._key(a, slug)
                if k in known or k in found:
                    continue
                found[k] = (a, slug)
                new_here += 1
            print(f"  {len(links):3d} results, {new_here:2d} new boards  <- {q[:90]}")

        added = []
        checks = await asyncio.gather(*(verify(client, a, s) for a, s in found.values()))
        now_iso = datetime.now().isoformat(timespec="seconds")
        for (k, (a, slug)), ok in zip(found.items(), checks):
            if not ok:
                st["rejected"][k] = now_iso
                continue
            data[a].append(slug)
            data["_meta"][k] = {"company": slug, "first_seen": now_iso, "from": f"{provider} search ({mode})"}
            added.append(k)
    if added:
        dt._save(data)
    st["last_run"][mode] = started.isoformat(timespec="seconds")
    if mode == "monthly":
        st["last_run"]["weekly"] = st["last_run"]["monthly"]    # a full search covers that week too
    st["runs"].append({"mode": mode, "at": started.isoformat(timespec="seconds"), "provider": provider,
                       "searches": used, "found": len(found), "added": len(added), "left_after": left - used})
    save_state(st)
    print(f"[discovery] {mode}: {used} searches, {len(found)} new boards found, {len(added)} passed the feed check and were added.")
    return {"mode": mode, "provider": provider, "searches": used, "added": added}


def run_if_due(now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """What the scheduler calls every hour: runs the due mode, if any. Never two runs at once."""
    if not _LOCK.acquire(blocking=False):
        return None
    try:
        mode = due_mode(load_state(), now)
        if not mode:
            return None
        return asyncio.run(run(mode))
    except Exception as e:
        print(f"[discovery] skipped: {type(e).__name__}: {str(e)[:120]}")
        return None
    finally:
        _LOCK.release()


def status() -> Dict[str, Any]:
    st = load_state()
    return {"last_run": st["last_run"], "due_now": due_mode(st), "recent_runs": st["runs"][-6:],
            "rejected_boards": len(st["rejected"])}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--mode", choices=("auto", "weekly", "monthly"), default="auto", help="auto = whatever is due")
    ap.add_argument("--provider", choices=("auto", "serper", "serpapi"), default="auto")
    ap.add_argument("--max", type=int, default=None, help="most searches (credits) this run")
    ap.add_argument("--status", action="store_true", help="show the index; uses no searches")
    ap.add_argument("--dry-run", action="store_true", help="print the searches; use none")
    a = ap.parse_args()
    if a.status:
        print(json.dumps(status(), indent=1))
    elif a.mode == "auto" and not a.dry_run:
        print(run_if_due() or "Nothing due.")
    else:
        asyncio.run(run("weekly" if a.mode == "auto" else a.mode, a.provider, a.max, dry_run=a.dry_run))
