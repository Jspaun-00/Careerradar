"""Microsoft, Starbucks and Qualcomm careers (Eightfold) read through a real browser.

Their job APIs refuse plain HTTP clients (403), but the careers pages work for a visitor. This connector browses
like one: it opens the search page (newest first), steps through result pages with the page's own `start=` paging,
and opens the job page of each role that matches your keywords and locations to read the full description.
It only reads what the pages load; it never calls the site's API itself. Paced and capped per scan.
"""
import os
import time
from datetime import datetime, timezone
from typing import Dict, List

SITES = [
    {"name": "Microsoft", "host": "apply.careers.microsoft.com", "domain": "microsoft.com"},
    {"name": "Starbucks", "host": "starbucks.eightfold.ai", "domain": "starbucks.com"},
    {"name": "Qualcomm", "host": "careers.qualcomm.com", "domain": "qualcomm.com"},
]
MAX_PAGES_PER_QUERY = 4      # 10 roles a page, newest first
MAX_JOB_PAGES = 25           # job pages opened per site per scan
PAUSE_S = 1.2
SITE_BUDGET_S = 120          # one slow site (Starbucks took 377 s of a 454 s scan, Dec 2026) must not hold up the scan


def _queries(config: Dict) -> List[str]:
    kws = [k.strip() for k in config.get("role_keywords", []) if k and k.strip()]
    first = [k for k in kws if k.lower() == "program manager"] or kws[:1] or ["Program Manager"]
    rest = [k for k in kws if k not in first]
    return (first + rest)[:3]


def scan_site(site: Dict, profiles: List[Dict], config: Dict):
    # imported here so the module loads without a browser install (tests, app start-up)
    from patchright.sync_api import sync_playwright
    from urllib.parse import quote
    import scrapers
    from evaluator import strict_location_match

    result = scrapers.ScanResult()
    site_deadline = time.time() + SITE_BUDGET_S
    detail_timeouts = 0
    cutoff = time.time() - int(config.get("lookback_hours", 24)) * 3600
    include_remote = config.get("include_remote_us", False)
    seen, wanted = set(), []
    captured: List = []

    def on_resp(r):
        if "/api/pcsx/" in r.url and "json" in (r.headers.get("content-type") or ""):
            try:
                captured.append((r.url, r.status, r.json()))
            except Exception:
                pass

    def load(page, url, marker):
        """Open a page and wait (up to 30s) for the response the page itself makes for `marker`."""
        captured.clear()
        t0 = time.time()
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        if os.environ.get("EF_DEBUG"):
            print(f"  goto {time.time() - t0:.1f}s {url[-60:]}")
        deadline = time.time() + 30
        while time.time() < deadline:
            if any(marker in u for u, _, _ in captured):
                page.wait_for_timeout(300)
                return
            page.wait_for_timeout(250)
        raise TimeoutError(f"{marker.rsplit('/', 1)[-1]} did not load")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, channel="chrome")
        try:
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            page.on("response", on_resp)
            for q in _queries(config):
                if time.time() > site_deadline:
                    result.errors.append(f"search stopped at the {SITE_BUDGET_S}s time budget")
                    break
                for n in range(MAX_PAGES_PER_QUERY):
                    url = (f"https://{site['host']}/careers?query={quote(q)}&location={quote('United States')}"
                           f"&sort_by=timestamp&start={n * 10}")
                    try:
                        load(page, url, "/api/pcsx/search")
                    except Exception as e:
                        result.fail(e)
                        break
                    searches = [(u, s, j) for u, s, j in captured if "/api/pcsx/search" in u]
                    if not searches:
                        result.errors.append("search results did not load")
                        break
                    _, status, body = searches[-1]
                    if status != 200:
                        result.errors.append(f"HTTP {status}")
                        break
                    result.ok_responses += 1
                    positions = result.add_fetched((body.get("data") or {}).get("positions") or [])
                    if not positions:
                        break
                    for pos in positions:
                        pid = pos.get("id")
                        if pid in seen:
                            continue
                        seen.add(pid)
                        if (pos.get("postedTs") or 0) < cutoff:
                            continue
                        if not scrapers.matches_role_keywords(pos.get("name", ""), config):
                            continue
                        locs = list(pos.get("standardizedLocations") or pos.get("locations") or [])
                        if (pos.get("workLocationOption") or "").lower() == "remote":
                            locs.append("Remote, United States")
                        hits = [(prof, loc) for prof in profiles for loc in locs[:8]
                                if strict_location_match(loc, prof, include_remote)]
                        if hits:
                            wanted.append((pos, hits))
                    # newest first: once a page ends before the window, later pages are older still
                    if (positions[-1].get("postedTs") or 0) < cutoff:
                        break
                    time.sleep(PAUSE_S)

            for pos, hits in wanted[:MAX_JOB_PAGES]:
                job_url = f"https://{site['host']}{pos.get('positionUrl') or '/careers/job/' + str(pos.get('id'))}"
                desc, pay = "", ""
                # Out of time, or the details page keeps timing out: keep the role with what the search gave
                skip_details = time.time() > site_deadline or detail_timeouts >= 2
                try:
                    if skip_details:
                        raise StopIteration
                    load(page, job_url, "/api/pcsx/position_details")
                    det = next((j for u, s, j in captured if "/api/pcsx/position_details" in u and s == 200), None)
                    if det:
                        det = det.get("data") or det
                        desc = det.get("jobDescription") or ""
                        pay = det.get("efcustomTextPayRange") or det.get("efcustomTextPayRateRangeUs") or ""
                except StopIteration:
                    pass
                except Exception as e:
                    if isinstance(e, TimeoutError) or "Timeout" in type(e).__name__:
                        detail_timeouts += 1
                    result.fail(e)
                raw = f"{desc}\n\n{pay}".strip()
                s_min, s_max = scrapers.extract_raw_salary_bounds(raw)
                posted = datetime.fromtimestamp(pos.get("postedTs") or pos.get("creationTs") or 0, tz=timezone.utc).isoformat()
                title = pos.get("name", "")
                if title[:1].islower():
                    title = title[0].upper() + title[1:]
                done = set()
                for prof, loc in hits:
                    if prof["id"] in done:
                        continue
                    done.add(prof["id"])
                    result.append({
                        "profile_id": prof["id"], "profile_name": prof["name"],
                        "company": site["name"], "title": title, "location": loc,
                        "url": job_url, "ats": "Eightfold (browser)",
                        "description": scrapers.clean_and_prune_description(raw, pre_min=s_min, pre_max=s_max),
                        "salary_min": s_min, "salary_max": s_max, "posted_raw": posted,
                    })
                if not skip_details:
                    time.sleep(PAUSE_S)
            if time.time() > site_deadline or detail_timeouts >= 2:
                result.errors.append("job details skipped after timeouts / time budget (roles kept from search results)")
            if len(wanted) > MAX_JOB_PAGES:
                print(f"[Eightfold] {site['name']}: {len(wanted) - MAX_JOB_PAGES} more matching roles left for the next scan")
        finally:
            browser.close()
    return result.finish()
