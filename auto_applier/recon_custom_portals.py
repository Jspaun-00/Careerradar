import json
import os
import re
import sqlite3
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

import httpx

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(BASE_DIR)
DEFAULT_DB_PATH = os.path.join(PROJECT_ROOT, "career_radar_v4.db")

# 0ms Hard Enterprise Auth-Wall Blocklist (Bucket B)
ENTERPRISE_AUTH_WALL_DOMAINS: Tuple[str, ...] = (
    "amazon.jobs",
    "careers.google.com",
    "google.com/about/careers",
    "microsoft.com",
    "careers.microsoft.com",
    "jobs.careers.microsoft.com",
    "linkedin.com",
    "taleo.net",
    "icims.com",
    "oraclecloud.com",
    "sapsf.com",
    "successfactors.com",
    "successfactors.eu",
    "ultipro.com",
    "ukg.net",
    "dayforcehcm.com",
    "adp.com",
    "governmentjobs.com",
    "brassring.com",
    "paycomonline.net",
    "contacthr.com",
    "wmujobs.org",
    "jobs.lbl.gov",
    "usajobs.gov",
    "pageuppeople.com",
    "avature.net",
    "eightfold.ai",
)

# Locked Umbrella 1 Native ATS Domains
UMBRELLA_1_DOMAINS: Tuple[Tuple[str, str], ...] = (
    ("greenhouse.io", "Greenhouse Direct"),
    ("grnh.se", "Greenhouse Direct"),
    ("gh_jid=", "Greenhouse Direct"),
    ("lever.co", "Lever Direct"),
    ("ashbyhq.com", "Ashby Direct"),
    ("myworkdayjobs.com", "Workday Direct"),
    ("myworkdaysite.com", "Workday Direct"),
    ("smartrecruiters.com", "SmartRecruiters Direct"),
    ("workable.com", "Workable Direct"),
    ("bamboohr.com", "BambooHR Direct"),
)

# Umbrella 2 Boutique No-Login Guest ATS Domains
UMBRELLA_2_BOUTIQUE_DOMAINS: Tuple[Tuple[str, str], ...] = (
    ("pinpointhq.com", "Easy Apply (Pinpoint)"),
    ("breezy.hr", "Easy Apply (BreezyHR)"),
    ("applytojob.com", "Easy Apply (JazzHR)"),
    ("jazz.co", "Easy Apply (JazzHR)"),
    ("paylocity.com", "Easy Apply (Paylocity)"),
    ("dover.com", "Easy Apply (Dover)"),
    ("recruitee.com", "Easy Apply (Recruitee)"),
    ("personio.de", "Easy Apply (Personio)"),
    ("personio.com", "Easy Apply (Personio)"),
    ("rippling.com", "Easy Apply (Rippling)"),
)


def is_enterprise_auth_wall_url(url: str) -> bool:
    u = (url or "").lower().strip()
    if not u:
        return False
    return any(dom in u for dom in ENTERPRISE_AUTH_WALL_DOMAINS)


def normalize_boutique_apply_url(url: str) -> Tuple[str, Optional[str]]:
    """
    Normalizes known Boutique Guest-ATS job detail URLs into their direct 1-page application URLs
    and returns (normalized_url, ats_label).
    """
    u = (url or "").strip()
    u_low = u.lower()

    if "pinpointhq.com" in u_low:
        clean = re.sub(r"[?#].*$", "", u).rstrip("/")
        if "/postings/" in clean and not clean.endswith("/applications/new"):
            clean = f"{clean}/applications/new"
        return clean, "Easy Apply (Pinpoint)"

    if "breezy.hr" in u_low:
        clean = re.sub(r"[?#].*$", "", u).rstrip("/")
        if re.search(r"/p/[a-zA-Z0-9_-]+$", clean) and not clean.endswith("/apply"):
            clean = f"{clean}/apply"
        return clean, "Easy Apply (BreezyHR)"

    if "applytojob.com" in u_low or "jazz.co" in u_low:
        return u, "Easy Apply (JazzHR)"

    if "paylocity.com" in u_low:
        # Convert /Recruiting/Jobs/Details/<id> -> /Recruiting/Jobs/Apply/<id>
        upgraded = re.sub(
            r"(?i)(/recruiting/jobs/)details/(\d+)",
            r"\1Apply/\2",
            u,
        )
        return upgraded, "Easy Apply (Paylocity)"

    if "dover.com" in u_low:
        return u, "Easy Apply (Dover)"

    if "recruitee.com" in u_low:
        return u, "Easy Apply (Recruitee)"

    if "personio.de" in u_low or "personio.com" in u_low:
        return u, "Easy Apply (Personio)"

    if "rippling.com" in u_low:
        return u, "Easy Apply (Rippling)"

    return u, None


def _extract_embedded_ats_from_html(html_text: str, base_url: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """
    Scans raw HTML for disguised Umbrella 1 or Umbrella 2 ATS links/embeds.
    Returns (target_url, new_ats_label, category) or (None, None, None).
    """
    if not html_text:
        return None, None, None

    # 1. Check for embedded Workday links (e.g. jobs.merck.com -> msd.wd5.myworkdayjobs.com)
    m_wd = re.search(
        r"https?://[a-zA-Z0-9._-]+\.myworkday(?:jobs|site)\.com/[^\s\"'<>\\]+",
        html_text,
        re.I,
    )
    if m_wd:
        wd_url = m_wd.group(0).replace("&amp;", "&").rstrip(".,;)")
        return wd_url, "Workday Direct", "umbrella1_unwrapped"

    # 2. Check for embedded Greenhouse links or iframes
    m_gh = re.search(
        r"https?://(?:boards|job-boards)\.greenhouse\.io/[^\s\"'<>\\]+",
        html_text,
        re.I,
    )
    if m_gh:
        gh_url = m_gh.group(0).replace("&amp;", "&").rstrip(".,;)")
        return gh_url, "Greenhouse Direct", "umbrella1_unwrapped"

    # 3. Check for embedded Ashby, Lever, SmartRecruiters, Workable, BambooHR
    patterns_u1 = [
        (r"https?://jobs\.ashbyhq\.com/[a-zA-Z0-9._/-]+", "Ashby Direct"),
        (r"https?://jobs\.lever\.co/[a-zA-Z0-9._/-]+", "Lever Direct"),
        (r"https?://jobs\.smartrecruiters\.com/[a-zA-Z0-9._/-]+", "SmartRecruiters Direct"),
        (r"https?://apply\.workable\.com/[a-zA-Z0-9._/-]+", "Workable Direct"),
        (r"https?://[a-zA-Z0-9_-]+\.bamboohr\.com/(?:careers|jobs)/[a-zA-Z0-9._/?=-]+", "BambooHR Direct"),
    ]
    for pat, label in patterns_u1:
        m = re.search(pat, html_text, re.I)
        if m:
            found_u = m.group(0).replace("&amp;", "&").rstrip(".,;)")
            return found_u, label, "umbrella1_unwrapped"

    # 4. Check for embedded Umbrella 2 Boutique ATS links (Paylocity, Pinpoint, BreezyHR, JazzHR, Dover, Recruitee)
    patterns_u2 = [
        (r"https?://recruiting\.paylocity\.com/recruiting/jobs/(?:Apply|Details)/\d+[^\s\"'<>\\]*", "Easy Apply (Paylocity)"),
        (r"https?://[a-zA-Z0-9_-]+\.pinpointhq\.com/[a-zA-Z0-9/_-]+", "Easy Apply (Pinpoint)"),
        (r"https?://[a-zA-Z0-9_-]+\.breezy\.hr/p/[a-zA-Z0-9_-]+(?:/apply)?", "Easy Apply (BreezyHR)"),
        (r"https?://[a-zA-Z0-9_-]+\.applytojob\.com/apply/[a-zA-Z0-9/_-]+", "Easy Apply (JazzHR)"),
        (r"https?://app\.dover\.com/apply/[a-zA-Z0-9/_-]+", "Easy Apply (Dover)"),
        (r"https?://[a-zA-Z0-9_-]+\.recruitee\.com/o/[a-zA-Z0-9/_-]+", "Easy Apply (Recruitee)"),
        (r"https?://ats\.rippling\.com/[a-zA-Z0-9/_-]+", "Easy Apply (Rippling)"),
    ]
    for pat, label in patterns_u2:
        m = re.search(pat, html_text, re.I)
        if m:
            found_u = m.group(0).replace("&amp;", "&").rstrip(".,;)")
            norm_u, norm_lbl = normalize_boutique_apply_url(found_u)
            return norm_u, norm_lbl or label, "umbrella2_boutique"

    return None, None, None


def inspect_and_unwrap_url(
    url: str,
    company: str = "",
    title: str = "",
    client: Optional[httpx.Client] = None,
) -> Dict[str, Any]:
    """
    Inspects a single non-standard job URL and classifies it into:
      - 'umbrella1_native': Already a locked Umbrella 1 URL
      - 'umbrella1_unwrapped': Disguised wrapper unwrapped to direct Greenhouse/Workday/Lever/Ashby
      - 'umbrella2_boutique': Boutique No-Login Guest ATS (Pinpoint, BreezyHR, JazzHR, Paylocity, Dover, Recruitee)
      - 'umbrella2_guest_form': Direct corporate guest form (<input type="file"> present, 0 password inputs)
      - 'auth_wall_blocked': Enterprise login wall (iCIMS, Taleo, OracleCloud, UKG, Amazon, Microsoft, etc.)
      - 'dead_404': Confirmed 404 / expired job posting
      - 'unqualified': Marketing page or multi-click portal without direct guest form
    """
    orig_url = (url or "").strip()
    u_low = orig_url.lower()
    result: Dict[str, Any] = {
        "original_url": orig_url,
        "unwrapped_url": orig_url,
        "new_ats": None,
        "category": "unqualified",
        "reason": "",
    }

    if not orig_url:
        result["reason"] = "empty_url"
        return result

    # 1. Check if already Umbrella 1
    for dom, label in UMBRELLA_1_DOMAINS:
        if dom in u_low:
            result["category"] = "umbrella1_native"
            result["new_ats"] = label
            return result

    # 2. 0ms Enterprise Auth-Wall Check
    if is_enterprise_auth_wall_url(orig_url):
        result["category"] = "auth_wall_blocked"
        result["reason"] = "matched_enterprise_auth_wall_domain"
        return result

    # 3. Direct Boutique Guest ATS URL Check (Pinpoint, BreezyHR, JazzHR, Paylocity, Dover, Recruitee)
    norm_u, boutique_label = normalize_boutique_apply_url(orig_url)
    if boutique_label:
        result["unwrapped_url"] = norm_u
        result["new_ats"] = boutique_label
        result["category"] = "umbrella2_boutique"
        result["reason"] = f"direct_boutique_ats:{boutique_label}"
        return result

    # 4. Special Disguised Greenhouse Wrapper Check (e.g. dropbox.jobs/en/jobs/8366660/...)
    m_dropbox = re.search(r"dropbox\.jobs/(?:[a-z]{2}/)?jobs/(\d+)", orig_url, re.I)
    if m_dropbox:
        gh_id = m_dropbox.group(1)
        try:
            from playwright_fillers import fetch_greenhouse_api_schema
        except ImportError:
            from auto_applier.playwright_fillers import fetch_greenhouse_api_schema
        is_live, schema, _ = fetch_greenhouse_api_schema("dropbox", gh_id)
        if is_live and schema:
            result["unwrapped_url"] = f"https://job-boards.greenhouse.io/embed/job_app?for=dropbox&token={gh_id}"
            result["new_ats"] = "Greenhouse Direct"
            result["category"] = "umbrella1_unwrapped"
            result["reason"] = f"dropbox_greenhouse_api_verified:{gh_id}"
            return result

    # 5. Fast HTTP Fetch to follow redirects and inspect HTML
    own_client = False
    if client is None:
        client = httpx.Client(
            follow_redirects=True,
            timeout=10.0,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
                )
            },
        )
        own_client = True

    try:
        resp = client.get(orig_url)
        result["http_status"] = resp.status_code
        final_url = str(resp.url)
        final_low = final_url.lower()

        # Check 404 or dead redirect
        if resp.status_code in (404, 410) or "/404/" in final_low or final_low.endswith("/404"):
            result["unwrapped_url"] = final_url
            result["category"] = "dead_404"
            result["reason"] = f"http_{resp.status_code}_or_404_redirect"
            return result

        # Check if redirect landed on Enterprise Auth Wall
        if is_enterprise_auth_wall_url(final_url):
            result["unwrapped_url"] = final_url
            result["category"] = "auth_wall_blocked"
            result["reason"] = f"redirected_to_auth_wall:{ urllib.parse.urlsplit(final_url).netloc }"
            return result

        # Check if redirect landed on Umbrella 1
        for dom, label in UMBRELLA_1_DOMAINS:
            if dom in final_low:
                result["unwrapped_url"] = final_url
                result["new_ats"] = label
                result["category"] = "umbrella1_unwrapped"
                result["reason"] = f"redirected_to_umbrella1:{label}"
                return result

        # Check if redirect landed on Boutique Umbrella 2
        norm_fin, fin_boutique = normalize_boutique_apply_url(final_url)
        if fin_boutique:
            result["unwrapped_url"] = norm_fin
            result["new_ats"] = fin_boutique
            result["category"] = "umbrella2_boutique"
            result["reason"] = f"redirected_to_boutique:{fin_boutique}"
            return result

        html_body = resp.text or ""

        # Check HTML for embedded Umbrella 1 or Umbrella 2 links
        emb_url, emb_ats, emb_cat = _extract_embedded_ats_from_html(html_body, final_url)
        if emb_url and emb_ats and emb_cat:
            result["unwrapped_url"] = emb_url
            result["new_ats"] = emb_ats
            result["category"] = emb_cat
            result["reason"] = f"html_embedded:{emb_ats}"
            return result

        # Check if generic corporate page has a direct guest application form (<input type="file"> and no password input)
        has_file_input = bool(re.search(r"<input[^>]+type=[\"']?file[\"']?", html_body, re.I))
        has_pw_input = bool(re.search(r"<input[^>]+type=[\"']?password[\"']?", html_body, re.I))
        if has_file_input and not has_pw_input:
            result["unwrapped_url"] = final_url
            result["new_ats"] = "Easy Apply (Direct Form)"
            result["category"] = "umbrella2_guest_form"
            result["reason"] = "direct_html_file_input_no_password"
            return result

    except Exception as e:
        result["reason"] = f"http_error:{type(e).__name__}"
    finally:
        if own_client and client is not None:
            client.close()

    return result


RECHECK_DAYS = 7
RECON_CACHE_PATH = os.path.join(BASE_DIR, "logs", "recon_cache.json")


def _load_recon_cache() -> Dict[str, Any]:
    try:
        with open(RECON_CACHE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_recon_cache(cache: Dict[str, Any], keep_urls: set) -> None:
    """Keeps only URLs still in the DB's candidate set, so the file can't grow forever."""
    try:
        from json_store import atomic_write_json
        atomic_write_json(RECON_CACHE_PATH, {u: v for u, v in cache.items() if u in keep_urls})
    except Exception as e:
        print(f"[recon] cache not saved: {e}")


def recon_custom_portals_in_db(db_path: str = DEFAULT_DB_PATH) -> Dict[str, Any]:
    """
    Audits all non-Umbrella-1 active jobs in career_radar_v4.db, unwraps disguised Umbrella 1 links
    (e.g. Dropbox -> Greenhouse, Merck -> Workday), qualifies Umbrella 2 Boutique/Guest-Form portals
    (Pinpoint, BreezyHR, JazzHR, Paylocity, Dover, Recruitee, Direct Form), preserves `original_url`
    for dual-URL deduplication, and hides confirmed 404 links.
    """
    summary: Dict[str, Any] = {
        "total_custom_audited": 0,
        "umbrella1_unwrapped_count": 0,
        "umbrella2_qualified_count": 0,
        "total_new_auto_applies_gained": 0,
        "auth_wall_count": 0,
        "dead_404_hidden_count": 0,
        "unwrapped_umbrella1_jobs": [],
        "qualified_umbrella2_jobs": [],
        "dead_404_jobs": [],
    }

    if not os.path.exists(db_path):
        return summary

    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        cur_cols = {r[1] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
        if "original_url" not in cur_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN original_url TEXT")
            conn.commit()

        rows = conn.execute(
            "SELECT dedup_key, company, title, url, coalesce(original_url, '') AS original_url, ats, status "
            "FROM jobs WHERE status NOT IN ('APPLIED', 'HIDDEN')"
        ).fetchall()

    # Filter to rows that are not already native Umbrella 1
    candidates: List[Dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        u_low = (d.get("url") or "").lower()
        a_low = (d.get("ats") or "").lower()
        is_u1 = any(
            k in u_low
            for k in (
                "greenhouse.io",
                "grnh.se",
                "gh_jid=",
                "lever.co",
                "ashbyhq.com",
                "myworkdayjobs.com",
                "myworkdaysite.com",
                "smartrecruiters.com",
                "workable.com",
                "bamboohr.com",
            )
        ) or any(k in a_low for k in ("greenhouse", "lever", "ashby", "workday", "smartrecruiters"))
        if not is_u1:
            candidates.append(d)

    summary["total_custom_audited"] = len(candidates)

    # Probe each unique URL once, and only when it wasn't checked in the last RECHECK_DAYS: before this cache
    # every scan re-requested ~500 links one at a time (most of the 3 -> 11+ minute scan growth, Dec 2026).
    import time as _time
    from concurrent.futures import ThreadPoolExecutor
    cache = _load_recon_cache()
    now = _time.time()
    unique_urls: Dict[str, Dict[str, Any]] = {}
    to_probe: Dict[str, Dict[str, Any]] = {}
    for item in candidates:
        u = item.get("url") or ""
        if u in unique_urls or u in to_probe:
            continue
        hit = cache.get(u)
        hs = int(((hit or {}).get("res") or {}).get("http_status") or 0)
        ttl_days = 1 if (hs >= 400 and hs not in (404, 410)) else RECHECK_DAYS  # refusals (Indeed 403s) retried daily
        if hit and now - float(hit.get("at") or 0) < ttl_days * 86400 and isinstance(hit.get("res"), dict):
            unique_urls[u] = hit["res"]
        else:
            to_probe[u] = item
    summary["probed_now"] = len(to_probe)
    summary["from_cache"] = len(unique_urls)
    if to_probe:
        with httpx.Client(
            follow_redirects=True,
            timeout=10.0,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
                )
            },
        ) as client:
            def _probe(pair):
                u, item = pair
                try:
                    return u, inspect_and_unwrap_url(u, company=item.get("company") or "", title=item.get("title") or "", client=client)
                except Exception as e:
                    return u, {"category": "error", "reason": f"probe_error:{type(e).__name__}"}
            with ThreadPoolExecutor(max_workers=8) as pool:
                for u, res in pool.map(_probe, list(to_probe.items())):
                    unique_urls[u] = res
                    if not str(res.get("reason") or "").startswith(("http_error", "probe_error")):
                        cache[u] = {"at": now, "res": res}  # network errors are retried next scan
    _save_recon_cache(cache, keep_urls=set(unique_urls))

    with sqlite3.connect(db_path) as conn:
        for item in candidates:
            dk = item["dedup_key"]
            comp = item.get("company") or ""
            tit = item.get("title") or ""
            cur_url = item.get("url") or ""
            orig_url = item.get("original_url") or cur_url
            res = unique_urls.get(cur_url) or {}
            cat = res.get("category")
            new_url = res.get("unwrapped_url") or cur_url
            new_ats = res.get("new_ats")

            if cat == "umbrella1_unwrapped" and new_ats:
                conn.execute(
                    "UPDATE jobs SET original_url = ?, url = ?, ats = ? WHERE dedup_key = ?",
                    (orig_url, new_url, new_ats, dk),
                )
                summary["umbrella1_unwrapped_count"] += 1
                summary["unwrapped_umbrella1_jobs"].append(
                    {
                        "dedup_key": dk,
                        "company": comp,
                        "title": tit,
                        "original_url": orig_url,
                        "unwrapped_url": new_url,
                        "new_ats": new_ats,
                    }
                )
            elif cat in ("umbrella2_boutique", "umbrella2_guest_form") and new_ats:
                conn.execute(
                    "UPDATE jobs SET original_url = ?, url = ?, ats = ? WHERE dedup_key = ?",
                    (orig_url, new_url, new_ats, dk),
                )
                summary["umbrella2_qualified_count"] += 1
                summary["qualified_umbrella2_jobs"].append(
                    {
                        "dedup_key": dk,
                        "company": comp,
                        "title": tit,
                        "original_url": orig_url,
                        "unwrapped_url": new_url,
                        "new_ats": new_ats,
                    }
                )
            elif cat == "auth_wall_blocked":
                summary["auth_wall_count"] += 1
            elif cat == "dead_404":
                conn.execute(
                    "UPDATE jobs SET status = 'HIDDEN', original_url = ? WHERE dedup_key = ? AND status != 'APPLIED'",
                    (orig_url, dk),
                )
                summary["dead_404_hidden_count"] += 1
                summary["dead_404_jobs"].append(
                    {"dedup_key": dk, "company": comp, "title": tit, "url": cur_url}
                )
        conn.commit()

    # Sync persistent ledger so dual-URL mapping & cross-hub deduplication are up to date
    try:
        import sys
        if PROJECT_ROOT not in sys.path:
            sys.path.insert(0, PROJECT_ROOT)
        from database import sync_persistent_applied_ledger
        sync_persistent_applied_ledger()
    except Exception:
        pass

    summary["total_new_auto_applies_gained"] = (
        summary["umbrella1_unwrapped_count"] + summary["umbrella2_qualified_count"]
    )
    return summary


if __name__ == "__main__":
    out = recon_custom_portals_in_db()
    print(json.dumps(out, indent=2))
