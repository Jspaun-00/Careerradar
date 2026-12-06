"""Find more employer job boards through Google (SerpApi), and add the ones that check out to the direct scan list.

    .venv/bin/python3 discover_new_ats.py              # default budget: 60 searches (credits)
    .venv/bin/python3 discover_new_ats.py --max 10     # smaller run
    .venv/bin/python3 discover_new_ats.py --dry-run    # print the searches it would run; uses none

Each search is `site:<board host> ("keyword" OR ...) ("Seattle" OR ...)`, built from the saved role keywords and the
enabled hubs. Every board found is checked against its public job feed before it is added to discovered_targets.json
(the same file the scan reads), so a dead or mistyped board never enters the scan.

Search providers (keys in .env), tried in this order unless --provider says otherwise:
  Serper  (SERPER_API_KEY)   free plan: one-time credit balance, 10 results a search, 1 credit a page
  SerpApi (SERPAPI_API_KEY)  free plan: 250 searches a month, up to 100 results a search
The run stops early if the provider has fewer than --reserve searches/credits left; the balance check is free.
"""
import argparse
import asyncio
import os
import re
from datetime import datetime
from typing import Dict, List, Tuple

import httpx

import config_env
import discovered_targets as dt
from taxonomy import ATS_TARGETS

SERPAPI = "https://serpapi.com/search.json"
ACCOUNT = "https://serpapi.com/account.json"
SERPER = "https://google.serper.dev/search"
SERPER_ACCOUNT = "https://google.serper.dev/account"
SERPER_PAGES = 3          # Serper free plan returns 10 results a page; 1 credit each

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


def searches_left(provider: str, key: str) -> int:
    if provider == "serper":
        r = httpx.get(SERPER_ACCOUNT, headers={"X-API-KEY": key}, timeout=20)
        r.raise_for_status()
        return int(r.json().get("balance", 0) or 0)
    r = httpx.get(ACCOUNT, params={"api_key": key}, timeout=20)
    r.raise_for_status()
    d = r.json()
    return int(d.get("plan_searches_left", d.get("total_searches_left", 0)) or 0)


def pick_provider(choice: str):
    """(provider, key) for the first provider with a key, in Serper -> SerpApi order (or the one asked for)."""
    order = [choice] if choice in ("serper", "serpapi") else ["serper", "serpapi"]
    for prov in order:
        key = os.environ.get("SERPER_API_KEY" if prov == "serper" else "SERPAPI_API_KEY", "").strip()
        if key:
            return prov, key
    return None, ""


async def search(client: httpx.AsyncClient, provider: str, key: str, q: str, page: int = 1) -> List[str]:
    """Result links for one search (one credit)."""
    if provider == "serper":
        r = await client.post(SERPER, headers={"X-API-KEY": key, "Content-Type": "application/json"},
                              json={"q": q, "page": page}, timeout=60)
        r.raise_for_status()
        return [o.get("link", "") for o in r.json().get("organic", [])]
    r = await client.get(SERPAPI, params={"engine": "google", "q": q, "num": 100, "api_key": key}, timeout=60)
    r.raise_for_status()
    return [o.get("link", "") for o in r.json().get("organic_results", [])]


async def verify(client: httpx.AsyncClient, ats: str, slug: str) -> bool:
    try:
        r = await client.get(FEEDS[ats].format(s=slug), timeout=10)
        return r.status_code == 200
    except Exception:
        return False


async def run(max_searches: int, reserve: int, dry_run: bool, provider_choice: str = "auto") -> Dict:
    import database
    config = database.get_config()
    queries = build_queries(config, 10 ** 6)
    if dry_run:
        for _, q in queries[:max_searches]:
            print(q)
        return {"searches": 0, "added": []}

    config_env.load_env_file(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
    provider, key = pick_provider(provider_choice)
    if not provider:
        print("No SERPER_API_KEY or SERPAPI_API_KEY in .env; nothing searched.")
        return {"searches": 0, "added": []}
    left = searches_left(provider, key)
    budget = max(0, min(max_searches, left - reserve))
    print(f"{provider}: {left} searches left. Using up to {budget} (keeping {reserve} in reserve).")

    data = dt.load()
    known = {dt._key(a, t) for a in dt.SLUG_ATS + ("workday",) for t in list(ATS_TARGETS.get(a, [])) + data.get(a, [])}
    known |= set(data["_meta"])
    found: Dict[str, Tuple[str, str, str]] = {}
    used = 0
    async with httpx.AsyncClient(follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"}) as client:
        for ats, q in queries:
            links: List[str] = []
            for page in range(1, (SERPER_PAGES if provider == "serper" else 1) + 1):
                if used >= budget:
                    break
                try:
                    got = await search(client, provider, key, q, page)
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
                found[k] = (a, slug, slug)
                new_here += 1
            print(f"  {len(links):3d} results, {new_here:2d} new boards  <- {q[:90]}")
            if used >= budget:
                break

        added = []
        checks = await asyncio.gather(*(verify(client, a, s) for a, s, _ in found.values()))
        for (k, (a, slug, company)), ok in zip(found.items(), checks):
            if not ok:
                continue
            data[a].append(slug)
            data["_meta"][k] = {"company": company, "first_seen": datetime.now().isoformat(timespec="seconds"),
                                "from": "serpapi search"}
            added.append(k)
    if added:
        dt._save(data)
    print(f"\n{used} searches used. {len(found)} new boards found, {len(added)} passed the feed check and were added.")
    for k in sorted(added):
        print("  +", k, "|", data["_meta"][k]["company"])
    return {"searches": used, "added": added}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--max", type=int, default=60, help="most searches (credits) this run (default 60)")
    ap.add_argument("--reserve", type=int, default=20, help="searches to leave unused this month (default 20)")
    ap.add_argument("--dry-run", action="store_true", help="print the searches; use none")
    ap.add_argument("--provider", choices=("auto", "serper", "serpapi"), default="auto")
    a = ap.parse_args()
    asyncio.run(run(a.max, a.reserve, a.dry_run, a.provider))
