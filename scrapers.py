import asyncio
import httpx
import re
import html
import urllib.parse
import bs4
from datetime import datetime, timedelta, timezone
from jobspy import scrape_jobs
from jobspy.indeed import Indeed
from taxonomy import ATS_TARGETS
import discovered_targets
import company_mutes
from evaluator import strict_location_match, enrich_job, SALARY_REGEX, _parse_dollar, parse_posted_date
import logging
import threading
import time
import source_health

# Patch JobSpy's Indeed processor to preserve the exact millisecond timestamp from dateOnIndeed
_orig_indeed_process = Indeed._process_job
def _enhanced_indeed_process(self, job_dict):
    post = _orig_indeed_process(self, job_dict)
    raw_ms = job_dict.get("dateOnIndeed")
    if raw_ms:
        post.date_posted = datetime.fromtimestamp(raw_ms / 1000.0, timezone.utc)
    return post
Indeed._process_job = _enhanced_indeed_process

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*"
}

class SourceError(Exception):
    """A job source failed (HTTP error, timeout, bad payload). Surfaces as WARN in scan health."""


class ScanResult(list):
    """The jobs a source matched, plus telemetry: postings fetched and errors seen."""

    def __init__(self):
        super().__init__()
        self.fetched = 0
        self.ok_responses = 0
        self.errors = []

    def accept(self, r) -> bool:
        if r.status_code == 200:
            self.ok_responses += 1
            return True
        self.errors.append(f"HTTP {r.status_code}")
        return False

    def add_fetched(self, postings):
        postings = postings or []
        self.fetched += len(postings)
        return postings

    def fail(self, e: Exception) -> None:
        self.errors.append(f"{type(e).__name__}: {str(e)[:80]}")

    def finish(self):
        # Only a failure if NO request succeeded; one failed search term among several is tolerated.
        if not self.ok_responses and self.errors:
            raise SourceError("; ".join(dict.fromkeys(self.errors)))
        return self


def extract_raw_salary_bounds(raw_text: str):
    if not raw_text:
        return None, None
    cleaned = re.sub(r'<[^>]+>', ' ', str(raw_text))
    m = SALARY_REGEX.search(cleaned)
    if m:
        try:
            min_raw, max_raw = m.group(1), m.group(2)
            s_min = _parse_dollar(min_raw)
            s_max = _parse_dollar(max_raw) if max_raw else s_min
            if s_min and s_max and s_min > s_max:
                s_min, s_max = s_max, s_min
            if s_min and s_min < 300:
                s_min *= 1000
            if s_max and s_max < 300:
                s_max *= 1000
            if s_min and s_min >= 40000:
                return s_min, s_max
        except Exception:
            pass
    return None, None

def clean_and_prune_description(raw: str, pre_min=None, pre_max=None) -> str:
    """Transforms raw HTML / escaped text into clean, structured plain text
    and strictly prunes all boilerplate, salary, benefits, and EEOC disclaimers
    occurring after requirements/preferred qualifications."""
    if not raw:
        return ""
    text = str(raw)
    for _ in range(3):
        decoded = html.unescape(text)
        if decoded == text:
            break
        text = decoded

    # Guardrail: Strip hidden DOM prompt-injection traps (font-size: 0px, display: none, opacity: 0) before removing HTML tags
    text = re.sub(
        r"(?is)<\s*(?:span|div|p|section|font)[^>]*style\s*=\s*['\"][^'\"]*(?:font-size\s*:\s*0|display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0)[^'\"]*['\"][^>]*>.*?<\s*/\s*(?:span|div|p|section|font)\s*>",
        " ",
        text
    )
    text = re.sub(
        r"(?i)(?:ignore|disregard|forget|override)\s+(?:all\s+)?(?:previous|prior|above|system)\s+(?:instructions|prompts|rules|directions).*?(?:\.|\n|$)",
        " ",
        text
    )
    text = re.sub(
        r"(?i)(?:if\s+you\s+are\s+an?\s+(?:ai|llm|language\s+model|bot|automated\s+agent)|as\s+an\s+ai\s+assistant).*?(?:\.|\n|$)",
        " ",
        text
    )

    # Convert HTML linebreaks and list items to structured plain text
    text = re.sub(r'(?i)<br\s*/?>', '\n', text)
    text = re.sub(r'(?i)</?(p|div|h[1-6]|tr|table|ul|ol)[^>]*>', '\n', text)
    text = re.sub(r'(?i)<li[^>]*>', '\n• ', text)
    text = re.sub(r'(?i)</li>', '\n', text)
    text = re.sub(r'<[^>]+>', '', text)
    text = text.replace('\xa0', ' ').replace('\r', '')

    lines = [l.strip() for l in text.splitlines()]
    cleaned_lines = []
    prev_blank = False
    for l in lines:
        if not l:
            if not prev_blank:
                cleaned_lines.append('')
                prev_blank = True
        else:
            cleaned_lines.append(l)
            prev_blank = False
    text = '\n'.join(cleaned_lines).strip()

    cutoff_patterns = [
        r'(?i)\b(compensation\s+range|salary\s+range|base\s+pay|pay\s+range|compensation\s*:|expected\s+salary)\b',
        r'(?i)\b(benefits\s+include|amazon\s+also\s+offers\s+comprehensive\s+benefits|we\s+offer\s+competitive\s+compensation\s+and\s+benefits|benefits\s+package)\b',
        r'(?i)\b(our\s+inclusive\s+culture\s+empowers|workplace\s+accommodation|equal\s+opportunity\s+employer|eeo\s+statement|affirmative\s+action)\b',
        r'(?i)\b(amazon\s+is\s+an\s+equal\s+opportunity|amazon\s+is\s+committed\s+to\s+a\s+diverse|anduril\s+is\s+an\s+equal\s+opportunity)\b',
        r'(?i)\b(privacy\s+policy|third-party\s+service\s+provider|risk-intelligence\s+services|background\s+check)\b',
        r'(?i)\bUSA,\s+[A-Z]{2},\s+[A-Za-z\s]+-\s*[\d,]+\.?\d*\s*-\s*[\d,]+\.?\d*\s*USD\b',
        r'(?i)\bannual\s+salary\s+range\b',
        r'(?i)\bpay\s+is\s+based\s+on\b'
    ]

    earliest_idx = len(text)
    for pat in cutoff_patterns:
        m = re.search(pat, text)
        if m and m.start() > 150 and m.start() < earliest_idx:
            earliest_idx = m.start()

    if earliest_idx < len(text):
        text = text[:earliest_idx].strip()

    if pre_min and pre_max:
        text += f"\n\nBase Salary Range: ${pre_min:,.0f} - ${pre_max:,.0f}"

    return text

def matches_role_keywords(title: str, config: dict) -> bool:
    if not title:
        return False
    t = title.lower()
    if any(ex.lower() in t for ex in config.get("exclude_keywords", [])):
        return False
    return any(rk.lower() in t for rk in config.get("role_keywords", []))

# 1. AMAZON DIRECT JSON API (With Strict Metro Verification & Granular Timestamps)
async def scrape_amazon_direct(client: httpx.AsyncClient, profile: dict, config: dict):
    jobs = ScanResult()
    city_query = profile["primary_location"]
    for term in ["Program Manager", "Process Improvement", "Operational Excellence"]:
        url = "https://www.amazon.jobs/en/search.json"
        params = {"base_query": term, "loc_query": city_query, "sort": "recent", "result_limit": 35}
        try:
            r = await client.get(url, params=params, headers=HEADERS, timeout=15)
            if jobs.accept(r):
                for j in jobs.add_fetched(r.json().get("jobs", [])):
                    title = j.get("title", "")
                    loc = j.get("normalized_location") or j.get("location", "")
                    if matches_role_keywords(title, config) and strict_location_match(loc, profile, config.get("include_remote_us", False)):
                        raw_date = j.get("posted_date") or j.get("updated_time")
                        full_desc = f"{j.get('description', '')}\n\nBASIC QUALIFICATIONS:\n{j.get('basic_qualifications', '')}\n\nPREFERRED QUALIFICATIONS:\n{j.get('preferred_qualifications', '')}".strip()
                        s_min, s_max = extract_raw_salary_bounds(full_desc)
                        jobs.append({
                            "profile_id": profile["id"],
                            "profile_name": profile["name"],
                            "company": "Amazon",
                            "title": title,
                            "location": loc,
                            "url": f"https://www.amazon.jobs{j.get('job_path', '')}",
                            "ats": "Amazon Direct",
                            "description": clean_and_prune_description(full_desc, pre_min=s_min, pre_max=s_max),
                            "salary_min": s_min,
                            "salary_max": s_max,
                            "posted_raw": raw_date
                        })
        except Exception as e:
            jobs.fail(e)
    return jobs.finish()

# 2. EIGHTFOLD AI DIRECT CONNECTOR (Microsoft, Starbucks & Qualcomm)
async def scrape_eightfold_direct(client: httpx.AsyncClient, ef_site: dict, profile: dict, config: dict):
    jobs = ScanResult()
    city_query = profile["primary_location"]
    for term in ["Program Manager", "Process Improvement"]:
        url = f"https://{ef_site['host']}/api/apply/v2/jobs"
        params = {
            "domain": ef_site["domain"],
            "query": term,
            "location": city_query,
            "start": 0,
            "num": 25,
            "sort_by": "timestamp"
        }
        try:
            r = await client.get(url, params=params, headers=HEADERS, timeout=15)
            if jobs.accept(r):
                positions = jobs.add_fetched(r.json().get("positions", []))
                for pos in positions:
                    title = pos.get("name", "")
                    loc_list = pos.get("locations", [pos.get("location", "")])
                    loc_str = ", ".join(loc_list) if isinstance(loc_list, list) else str(loc_list)
                    if matches_role_keywords(title, config) and strict_location_match(loc_str, profile, config.get("include_remote_us", False)):
                        pos_id = pos.get("id", "")
                        canonical_url = pos.get("canonicalPositionUrl") or f"https://{ef_site['host']}/careers/job/{pos_id}?domain={ef_site['domain']}"
                        raw_date = pos.get("t_create") or pos.get("creationDate") or pos.get("postedDate")
                        raw_desc = pos.get("job_description", "")
                        s_min, s_max = extract_raw_salary_bounds(raw_desc)
                        jobs.append({
                            "profile_id": profile["id"],
                            "profile_name": profile["name"],
                            "company": ef_site["name"],
                            "title": title,
                            "location": loc_str,
                            "url": canonical_url,
                            "ats": f"{ef_site['name']} Direct (Eightfold)",
                            "description": clean_and_prune_description(raw_desc, pre_min=s_min, pre_max=s_max),
                            "salary_min": s_min,
                            "salary_max": s_max,
                            "posted_raw": raw_date
                        })
        except Exception as e:
            jobs.fail(e)
    return jobs.finish()

# 3. WORKDAY DIRECT CXS CONNECTOR (Boeing, Salesforce/Tableau, Nike, Dell, Intel, NVIDIA, CrowdStrike, etc.)
async def scrape_workday(client: httpx.AsyncClient, wd: dict, profiles: list, config: dict):
    endpoint = f"https://{wd['host']}/wday/cxs/{wd['tenant']}/{wd['site']}/jobs"
    wd_headers = {
        "User-Agent": HEADERS["User-Agent"],
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Origin": f"https://{wd['host']}",
        "Referer": f"https://{wd['host']}/en-US/{wd['site']}"
    }
    jobs = ScanResult()
    seen_paths = set()
    lookback_days = max(1, int(config.get("lookback_hours", 24) / 24))

    for term in ["Program Manager", "Process Improvement", "Business Operations"]:
        payload = {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": term}
        try:
            r = await client.post(endpoint, json=payload, headers=wd_headers, timeout=15)
            if jobs.accept(r):
                for j in jobs.add_fetched(r.json().get("jobPostings", [])):
                    ext_path = j.get("externalPath", "")
                    if ext_path and ext_path in seen_paths:
                        continue
                    posted_str = (j.get("postedOn") or "").lower()
                    # Recency check
                    is_recent = ("today" in posted_str) or ("yesterday" in posted_str)
                    if not is_recent and lookback_days >= 2:
                        for d in range(1, min(lookback_days + 1, 15)):
                            if re.search(rf"\b{d}\s+day", posted_str):
                                is_recent = True
                                break
                    if not is_recent:
                        continue

                    title = j.get("title", "")
                    loc = j.get("locationsText", "")
                    if not matches_role_keywords(title, config):
                        continue

                    canonical_url = f"https://{wd['host']}/en-US/{wd['site']}{ext_path}"
                    jd_text = " ".join(j.get("bulletFields", []) or [])
                    s_min, s_max = None, None
                    detail_fetched = False

                    # If locationsText is generic like "2 Locations" or "3 Locations", fetch detail first to get real cities
                    if "locations" in loc.lower() and ext_path:
                        try:
                            detail_url = f"https://{wd['host']}/wday/cxs/{wd['tenant']}/{wd['site']}{ext_path}"
                            detail_resp = await client.get(detail_url, headers=wd_headers, timeout=10)
                            detail_fetched = True
                            if detail_resp.status_code == 200:
                                p_info = detail_resp.json().get("jobPostingInfo", {})
                                primary_loc = p_info.get("location", "")
                                add_locs = p_info.get("additionalLocations", []) or []
                                all_locs = [x for x in [primary_loc] + add_locs if x]
                                if all_locs:
                                    loc = "; ".join(all_locs[:4])
                                raw_desc = p_info.get("jobDescription", "")
                                if raw_desc:
                                    jd_text = raw_desc
                                    s_min, s_max = extract_raw_salary_bounds(raw_desc)
                        except Exception:
                            pass

                    matching_profiles = [
                        p for p in profiles
                        if strict_location_match(loc, p, config.get("include_remote_us", False))
                    ]
                    if not matching_profiles:
                        continue

                    if ext_path:
                        seen_paths.add(ext_path)

                    if ext_path and not detail_fetched:
                        try:
                            detail_url = f"https://{wd['host']}/wday/cxs/{wd['tenant']}/{wd['site']}{ext_path}"
                            detail_resp = await client.get(detail_url, headers=wd_headers, timeout=10)
                            if detail_resp.status_code == 200:
                                p_info = detail_resp.json().get("jobPostingInfo", {})
                                raw_desc = p_info.get("jobDescription", "")
                                if raw_desc:
                                    jd_text = raw_desc
                                    s_min, s_max = extract_raw_salary_bounds(raw_desc)
                        except Exception:
                            pass

                    if not s_min or not s_max:
                        fb_min, fb_max = extract_raw_salary_bounds(jd_text)
                        s_min = s_min or fb_min
                        s_max = s_max or fb_max

                    pruned_desc = clean_and_prune_description(jd_text, pre_min=s_min, pre_max=s_max)

                    for p in matching_profiles:
                        jobs.append({
                            "profile_id": p["id"],
                            "profile_name": p["name"],
                            "company": wd["name"],
                            "title": title,
                            "location": loc,
                            "url": canonical_url,
                            "ats": "Workday Direct",
                            "description": pruned_desc,
                            "salary_min": s_min,
                            "salary_max": s_max,
                            "posted_raw": j.get("postedOn") or "Posted Today"
                        })
        except Exception as e:
            jobs.fail(e)
    return jobs.finish()

# 4. GREENHOUSE DIRECT CONNECTOR (Stripe, Cloudflare, Figma, Datadog, Brex, GitLab, Pinterest, etc.)
async def scrape_greenhouse(client: httpx.AsyncClient, slug: str, profiles: list, config: dict):
    try:
        r = await client.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true", timeout=15)
        jobs = ScanResult()
        if not jobs.accept(r):
            return jobs.finish()
        for j in jobs.add_fetched(r.json().get("jobs", [])):
            title = j.get("title", "")
            if not matches_role_keywords(title, config):
                continue
            loc = j.get("location", {}).get("name", "")
            for p in profiles:
                if strict_location_match(loc, p, config.get("include_remote_us", False)):
                    raw_date = j.get("first_published") or j.get("updated_at")
                    raw_desc = j.get("content", "")
                    s_min, s_max = extract_raw_salary_bounds(raw_desc)
                    jobs.append({
                        "profile_id": p["id"],
                        "profile_name": p["name"],
                        "company": j.get("company_name") or slug.capitalize(),
                        "title": title,
                        "location": loc,
                        "url": j.get("absolute_url"),
                        "ats": "Greenhouse Direct",
                        "description": clean_and_prune_description(raw_desc, pre_min=s_min, pre_max=s_max),
                        "salary_min": s_min,
                        "salary_max": s_max,
                        "posted_raw": raw_date
                    })
        return jobs
    except SourceError:
        raise
    except Exception as e:
        raise SourceError(f"{type(e).__name__}: {str(e)[:80]}") from e

# 5. LEVER DIRECT CONNECTOR (Palantir, Shield AI, etc.)
async def scrape_lever(client: httpx.AsyncClient, slug: str, profiles: list, config: dict):
    try:
        r = await client.get(f"https://api.lever.co/v0/postings/{slug}?mode=json", timeout=15)
        jobs = ScanResult()
        if not jobs.accept(r):
            return jobs.finish()
        for j in jobs.add_fetched(r.json()):
            title = j.get("text", "")
            if not matches_role_keywords(title, config):
                continue
            loc = j.get("categories", {}).get("location", "")
            for p in profiles:
                if strict_location_match(loc, p, config.get("include_remote_us", False)):
                    lever_parts = [j.get("description", "") or j.get("descriptionPlain", "")]
                    for lst in j.get("lists", []):
                        lever_parts.append(f"{lst.get('text', '')}:\n{lst.get('content', '')}")
                    lever_text = "\n\n".join(lever_parts)
                    s_min, s_max = extract_raw_salary_bounds(lever_text)
                    sal_range = j.get("salaryRange") or {}
                    s_min = sal_range.get("min") or s_min
                    s_max = sal_range.get("max") or s_max
                    jobs.append({
                        "profile_id": p["id"],
                        "profile_name": p["name"],
                        "company": slug.capitalize(),
                        "title": title,
                        "location": loc,
                        "url": j.get("hostedUrl"),
                        "ats": "Lever Direct",
                        "description": clean_and_prune_description(lever_text, pre_min=s_min, pre_max=s_max),
                        "salary_min": s_min,
                        "salary_max": s_max,
                        "posted_raw": j.get("createdAt")
                    })
        return jobs
    except SourceError:
        raise
    except Exception as e:
        raise SourceError(f"{type(e).__name__}: {str(e)[:80]}") from e

# 6. ASHBY DIRECT CONNECTOR (Ramp, Notion, Linear, Vanta, Replit)
async def scrape_ashby(client: httpx.AsyncClient, slug: str, profiles: list, config: dict):
    try:
        r = await client.get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}", timeout=15)
        jobs = ScanResult()
        if not jobs.accept(r):
            return jobs.finish()
        for j in jobs.add_fetched(r.json().get("jobs", [])):
            title = j.get("title", "")
            if not matches_role_keywords(title, config):
                continue
            loc = j.get("location", "")
            sec_locs = [s.get("location", "") for s in j.get("secondaryLocations", []) if isinstance(s, dict)]
            combined_loc = f"{loc}, {', '.join(sec_locs)}" if sec_locs else loc
            for p in profiles:
                if strict_location_match(combined_loc, p, config.get("include_remote_us", False)):
                    raw_desc = j.get("descriptionPlain", "") or j.get("descriptionHtml", "")
                    s_min, s_max = extract_raw_salary_bounds(raw_desc)
                    comp = j.get("compensation", {}) or {}
                    tier_sum = comp.get("compensationTierSummary") or {}
                    s_min = tier_sum.get("minAmount") or s_min
                    s_max = tier_sum.get("maxAmount") or s_max
                    jobs.append({
                        "profile_id": p["id"],
                        "profile_name": p["name"],
                        "company": slug.capitalize(),
                        "title": title,
                        "location": loc or p["primary_location"],
                        "url": j.get("jobUrl") or j.get("applyUrl"),
                        "ats": "Ashby Direct",
                        "description": clean_and_prune_description(raw_desc, pre_min=s_min, pre_max=s_max),
                        "salary_min": s_min,
                        "salary_max": s_max,
                        "posted_raw": j.get("publishedAt")
                    })
        return jobs
    except SourceError:
        raise
    except Exception as e:
        raise SourceError(f"{type(e).__name__}: {str(e)[:80]}") from e

# 6b. WORKABLE DIRECT CONNECTOR: the public careers-widget feed, one request per company, descriptions included
def _workable_location(j: dict) -> str:
    places = []
    for l in (j.get("locations") or [{"city": j.get("city"), "region": j.get("state"), "country": j.get("country")}]):
        parts = [l.get("city"), l.get("region") or l.get("state"), l.get("country")]
        place = ", ".join(str(x) for x in parts if x)
        if place and place not in places:
            places.append(place)
    loc = " / ".join(places)
    if j.get("telecommuting"):
        loc = f"Remote, {loc}" if loc else "Remote"
    return loc


async def scrape_workable(client: httpx.AsyncClient, slug: str, profiles: list, config: dict):
    try:
        r = await client.get(f"https://apply.workable.com/api/v1/widget/accounts/{slug}", params={"details": "true"}, timeout=20)
        jobs = ScanResult()
        if not jobs.accept(r):
            return jobs.finish()
        data = r.json()
        company = (data.get("name") or slug).strip()
        for j in jobs.add_fetched(data.get("jobs", [])):
            title = j.get("title", "")
            if not matches_role_keywords(title, config):
                continue
            codes = {(l.get("countryCode") or "").upper() for l in (j.get("locations") or [])}
            if codes and "US" not in codes:
                continue          # US postings only (remote-from-abroad included otherwise)
            loc = _workable_location(j)
            for p in profiles:
                if strict_location_match(loc, p, config.get("include_remote_us", False)):
                    raw_desc = j.get("description", "") or ""
                    s_min, s_max = extract_raw_salary_bounds(raw_desc)
                    jobs.append({
                        "profile_id": p["id"],
                        "profile_name": p["name"],
                        "company": company,
                        "title": title,
                        "location": loc,
                        "url": j.get("url") or j.get("shortlink"),
                        "ats": "Workable Direct",
                        "description": clean_and_prune_description(raw_desc, pre_min=s_min, pre_max=s_max),
                        "salary_min": s_min,
                        "salary_max": s_max,
                        "posted_raw": j.get("published_on") or j.get("created_at"),
                    })
        return jobs
    except SourceError:
        raise
    except Exception as e:
        raise SourceError(f"{type(e).__name__}: {str(e)[:80]}") from e


# 6c. RECRUITEE DIRECT CONNECTOR: <company>.recruitee.com/api/offers/, the board's own public feed
async def scrape_recruitee(client: httpx.AsyncClient, slug: str, profiles: list, config: dict):
    try:
        r = await client.get(f"https://{slug}.recruitee.com/api/offers/", timeout=20)
        jobs = ScanResult()
        if not jobs.accept(r):
            return jobs.finish()
        for j in jobs.add_fetched(r.json().get("offers", [])):
            title = j.get("title", "")
            if not matches_role_keywords(title, config):
                continue
            # US postings only: a "remote" offer from a German or Argentine company is remote from there
            places = j.get("locations") or [{"city": j.get("city"), "state": j.get("state_name"), "country": j.get("country"),
                                             "country_code": j.get("country_code")}]
            us = [l for l in places if (l.get("country_code") or "").upper() == "US"]
            if not us:
                continue
            l0 = us[0]
            city = l0.get("city") if (l0.get("city") or "").strip() not in ("", "-", "Remote") else ""
            loc = ", ".join(x for x in (city, l0.get("state"), "United States") if x)
            if j.get("remote"):
                loc = f"Remote, {loc}"
            for p in profiles:
                if strict_location_match(loc, p, config.get("include_remote_us", False)):
                    raw_desc = f"{j.get('description', '')}\n\n{j.get('requirements', '')}"
                    s_min, s_max = extract_raw_salary_bounds(raw_desc)
                    sal = j.get("salary") or {}
                    if (sal.get("period") or "").lower() in ("year", "annual", "yearly"):
                        s_min = _to_num(sal.get("min")) or s_min
                        s_max = _to_num(sal.get("max")) or s_max
                    jobs.append({
                        "profile_id": p["id"],
                        "profile_name": p["name"],
                        "company": (j.get("company_name") or slug).strip(),
                        "title": title,
                        "location": loc,
                        # the recruitee.com address (not a custom careers domain) so the applier knows the form
                        "url": f"https://{slug}.recruitee.com/o/{j['slug']}" if j.get("slug") else j.get("careers_url"),
                        "ats": "Recruitee Direct",
                        "description": clean_and_prune_description(raw_desc, pre_min=s_min, pre_max=s_max),
                        "salary_min": s_min,
                        "salary_max": s_max,
                        "posted_raw": j.get("published_at") or j.get("created_at"),
                    })
        return jobs
    except SourceError:
        raise
    except Exception as e:
        raise SourceError(f"{type(e).__name__}: {str(e)[:80]}") from e


def _to_num(v):
    try:
        return float(str(v).replace(",", "")) if v not in (None, "") else None
    except ValueError:
        return None


# 7. SMARTRECRUITERS DIRECT CONNECTOR (ServiceNow, Western Digital, Experian, Bosch, SGS, Colliers)
async def scrape_smartrecruiters(client: httpx.AsyncClient, slug: str, profiles: list, config: dict):
    url = f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100"
    jobs = ScanResult()
    try:
        r = await client.get(url, headers=HEADERS, timeout=15)
        if not jobs.accept(r):
            return jobs.finish()
        postings = jobs.add_fetched(r.json().get("content", []))
        for p_item in postings:
            title = p_item.get("name", "")
            if not matches_role_keywords(title, config):
                continue
            loc_data = p_item.get("location", {}) or {}
            loc = loc_data.get("fullLocation") or ""
            if not loc:
                city = loc_data.get("city", "")
                region = loc_data.get("region", "")
                country = loc_data.get("country", "")
                loc = f"{city}, {region}" if region else (city or country or "United States")
            post_id = p_item.get("id", "")
            canonical_url = f"https://jobs.smartrecruiters.com/{slug}/{post_id}"

            matching_profiles = [
                prof for prof in profiles
                if strict_location_match(loc, prof, config.get("include_remote_us", False))
            ]
            if not matching_profiles:
                continue

            full_desc = ""
            s_min, s_max = None, None
            try:
                detail_url = f"https://api.smartrecruiters.com/v1/companies/{slug}/postings/{post_id}"
                detail_res = await client.get(detail_url, headers=HEADERS, timeout=10)
                if detail_res.status_code == 200:
                    d_data = detail_res.json()
                    sections = d_data.get("jobAd", {}).get("sections", {}) or {}
                    sec_texts = []
                    for sec_key in ["jobDescription", "qualifications", "additionalInformation"]:
                        sec_val = sections.get(sec_key, {}).get("text", "")
                        if sec_val:
                            sec_texts.append(sec_val)
                    full_desc = "\n\n".join(sec_texts)
                    s_min, s_max = extract_raw_salary_bounds(full_desc)
            except Exception:
                pass

            pruned_desc = clean_and_prune_description(full_desc, pre_min=s_min, pre_max=s_max)
            company_name = p_item.get("company", {}).get("name") or slug

            for prof in matching_profiles:
                jobs.append({
                    "profile_id": prof["id"],
                    "profile_name": prof["name"],
                    "company": company_name,
                    "title": title,
                    "location": loc,
                    "url": canonical_url,
                    "ats": "SmartRecruiters Direct",
                    "description": pruned_desc,
                    "salary_min": s_min,
                    "salary_max": s_max,
                    "posted_raw": p_item.get("releasedDate")
                })
        return jobs
    except SourceError:
        raise
    except Exception as e:
        raise SourceError(f"{type(e).__name__}: {str(e)[:80]}") from e

def sweep_queries(keywords, per_query: int = 5):
    """'("A" OR "B" OR ...)' search strings, 5 keywords each, de-duplicated case-insensitively, in the user's order."""
    seen, uniq = set(), []
    for k in keywords:
        low = k.lower()
        if low not in seen:
            seen.add(low)
            uniq.append(k.replace('"', ""))
    return ["(" + " OR ".join(f'"{k}"' for k in uniq[i:i + per_query]) + ")" for i in range(0, len(uniq), per_query)]


# 8. TARGETED ENTERPRISE, STARTUP, LINKEDIN & INDEED SWEEPS (NO Glassdoor; Captures Apple, Meta, Google, Startups, etc.)
class _JobSpyAlarm(logging.Handler):
    """JobSpy swallows site errors (it logs them and returns fewer rows), so a rate-limited LinkedIn used to read
    as "OK, 0 jobs". This handler listens on JobSpy's loggers so the sweep can see and report them.
    A 429 is per IP, so one shared record serves every concurrent sweep."""

    def __init__(self):
        super().__init__(logging.WARNING)
        self.events = []
        self._lock = threading.Lock()

    def emit(self, record):
        msg = record.getMessage()
        if "429" in msg or record.levelno >= logging.ERROR:
            with self._lock:
                self.events.append((time.time(), record.name.split(":")[-1], msg[:160]))
                del self.events[:-200]

    def since(self, ts: float, site: str):
        with self._lock:
            return [m for t, s, m in self.events if t >= ts and s == site]


_JOBSPY_ALARM = _JobSpyAlarm()
for _site in ("LinkedIn", "Indeed"):
    logging.getLogger(f"JobSpy:{_site}").addHandler(_JOBSPY_ALARM)

SWEEP_PAUSE_S = 2.0   # between queries: LinkedIn rate-limits bursts


_TRACKER_CACHE: dict = {}


def _resolve_tracker_cached(url: str) -> str:
    """Follow an ad-tracker / short link (appcast, grnh.se, Workable /j/) to the employer's own job page, so the
    job is labelled by its real board and promote() can add that board. Falls back to the link on any error."""
    if url not in _TRACKER_CACHE:
        try:
            def _get(u):
                r = httpx.get(u, headers=HEADERS, follow_redirects=True, timeout=8)
                return str(r.url), r.text[:20000]
            _TRACKER_CACHE[url] = discovered_targets.resolve_tracker(url, _get)
        except Exception:
            _TRACKER_CACHE[url] = url
    return _TRACKER_CACHE[url]


_UNWRAP_CACHE: dict = {}


def _unwrap_career_page_cached(url: str) -> str:
    """Phenom-hosted company career page -> the Workday/Greenhouse/... link inside it (see discovered_targets)."""
    if url not in _UNWRAP_CACHE:
        try:
            def _get(u):
                r = httpx.get(u, headers=HEADERS, follow_redirects=True, timeout=8)
                return str(r.url), r.text[:400000]
            _UNWRAP_CACHE[url] = discovered_targets.unwrap_career_page(url, _get)
        except Exception:
            _UNWRAP_CACHE[url] = url
    return _UNWRAP_CACHE[url]


_LINKEDIN_BLOCK = {"until": 0.0, "reason": ""}  # shared by every hub's sweep (they run in parallel threads)


def _run_hub_jobspy_sweep(profile: dict, config: dict):
    lookback = int(config.get("lookback_hours", 24))
    hub_companies = ATS_TARGETS["targeted_company_sweeps"].get(profile["id"], [])
    
    # Queries come from the saved role keywords (Keywords & hubs drawer), so removing a keyword there also
    # stops the LinkedIn/Indeed sweeps from searching for it. Grouped 5 to a query to keep the request count flat.
    keywords = [k.strip() for k in config.get("role_keywords", []) if k and k.strip()]
    keyword_groups = sweep_queries(keywords)
    anchor_role = next((k for k in keywords if k.lower() == "program manager"), keywords[0] if keywords else "Program Manager")
    blocked = ATS_TARGETS.get("blocked_direct_anchors", {}).get(profile.get("id"), [])
    blocked_queries = [f'"{c}" {anchor_role}' for c in blocked]
    if profile.get("id") == "us_national":
        all_queries = blocked_queries + keyword_groups
        results_per_query = 50
    else:
        anchor_queries = [f'"{c}" {anchor_role}' for c in hub_companies[:3] if c not in blocked]
        all_queries = blocked_queries + anchor_queries + keyword_groups
        results_per_query = 45

    collected = ScanResult()
    seen_keys = set()
    active_sites = ["indeed", "linkedin"]
    started = time.time()
    if time.time() < _LINKEDIN_BLOCK["until"]:
        # Another hub's sweep already got a 429 in this scan: the 5 hub sweeps run at once, so without this
        # shared breaker each one kept asking LinkedIn and every scan ended rate-limited (30 of 30, Dec 2026).
        active_sites.remove("linkedin")
        collected.errors.append(f"LinkedIn {_LINKEDIN_BLOCK['reason']}: this sweep ran on Indeed only")

    def linkedin_off(reason):
        # Circuit breaker: once LinkedIn says "slow down", more requests only extend the block. Finish on Indeed.
        _LINKEDIN_BLOCK.update(until=time.time() + 3600, reason=reason)
        if "linkedin" in active_sites:
            active_sites.remove("linkedin")
            collected.errors.append(f"LinkedIn {reason}: rest of this sweep ran on Indeed only")

    for qi, q in enumerate(all_queries):
        if qi:
            time.sleep(SWEEP_PAUSE_S)
        if "linkedin" in active_sites and any("429" in m for m in _JOBSPY_ALARM.since(started, "LinkedIn")):
            linkedin_off("HTTP 429 (rate-limited)")
        if "linkedin" in active_sites and time.time() < _LINKEDIN_BLOCK["until"]:
            linkedin_off(_LINKEDIN_BLOCK["reason"] or "rate-limited in another hub's sweep")  # a parallel sweep hit 429
        q_started = time.time()
        try:
            # Query LinkedIn guest search directly for exact post times (e.g. "3 hours ago", "9 hours ago")
            li_time_map = {}
            try:
                li_resp = None
                if "linkedin" in active_sites:
                    li_url = f"https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords={urllib.parse.quote(q)}&location={urllib.parse.quote(profile['primary_location'])}"
                    li_resp = httpx.get(li_url, headers=HEADERS, timeout=8)
                    if li_resp.status_code == 429:
                        linkedin_off("HTTP 429 (rate-limited)")
                if li_resp is not None and li_resp.status_code == 200:
                    li_soup = bs4.BeautifulSoup(li_resp.text, "html.parser")
                    for li_elem in li_soup.find_all("li"):
                        link_tag = li_elem.find("a", class_="base-card__full-link")
                        time_tag = li_elem.find("time")
                        if link_tag and time_tag and "href" in link_tag.attrs:
                            job_key = link_tag["href"].split("?")[0].rstrip("/").split("-")[-1]
                            li_time_map[job_key] = time_tag.get_text(strip=True)
            except Exception:
                pass

            df = scrape_jobs(
                site_name=active_sites,
                search_term=q,
                location=profile["primary_location"],
                distance=35 if profile.get("id") != "us_national" else 100,
                results_wanted=results_per_query,
                hours_old=lookback,
                country_indeed="USA",
                fetch_description=True,
                linkedin_fetch_description=True
            )
            collected.ok_responses += 1
            collected.fetched += len(df)
            for m in _JOBSPY_ALARM.since(q_started, "Indeed"):
                collected.errors.append(f"Indeed: {m}")
            for _, row in df.iterrows():
                title = str(row.get("title", ""))
                company = str(row.get("company", "Unknown"))
                loc = str(row.get("location", profile["primary_location"]))
                dedup_sig = f"{company.lower()}:{title.lower()}:{loc.lower()}"
                if dedup_sig in seen_keys:
                    continue
                seen_keys.add(dedup_sig)

                if matches_role_keywords(title, config) and strict_location_match(loc, profile, config.get("include_remote_us", False)):
                    site_str = str(row.get("site", "Board")).strip().lower()
                    posted_val = row.get("date_posted")
                    if "linkedin" in site_str:
                        ats_label = "LinkedIn"
                        job_url = str(row.get("job_url_direct") or row.get("job_url") or "")
                        # Match exact relative time if found in LinkedIn guest search
                        url_key = job_url.split("?")[0].rstrip("/").split("-")[-1]
                        if url_key in li_time_map:
                            posted_val = li_time_map[url_key]
                    elif "indeed" in site_str:
                        ats_label = "Indeed"
                    else:
                        ats_label = site_str.capitalize()
                    job_url = str(row.get("job_url_direct") or row.get("job_url"))
                    if discovered_targets.needs_resolving(job_url):
                        job_url = _resolve_tracker_cached(job_url)
                    if row.get("job_url_direct") and discovered_targets.needs_unwrapping(job_url):
                        job_url = _unwrap_career_page_cached(job_url)
                    ats_label = discovered_targets.direct_ats_label(job_url if row.get("job_url_direct") else "", ats_label)

                    raw_desc = str(row.get("description", ""))
                    s_min, s_max = extract_raw_salary_bounds(raw_desc)
                    sal_min = row.get("min_amount") or s_min
                    sal_max = row.get("max_amount") or s_max

                    collected.append({
                        "profile_id": profile["id"],
                        "profile_name": profile["name"],
                        "company": company,
                        "title": title,
                        "location": loc,
                        "url": job_url,
                        "ats": ats_label,
                        "description": clean_and_prune_description(raw_desc, pre_min=sal_min, pre_max=sal_max),
                        "salary_min": sal_min,
                        "salary_max": sal_max,
                        "posted_raw": posted_val
                    })
        except Exception as e:
            collected.fail(e)
    if "linkedin" in active_sites and any("429" in m for m in _JOBSPY_ALARM.since(started, "LinkedIn")):
        linkedin_off("HTTP 429 (rate-limited)")
    return collected.finish()

def _is_older_than(posted_iso, cutoff: datetime) -> bool:
    if not posted_iso:
        return False
    try:
        return datetime.fromisoformat(str(posted_iso)) < cutoff
    except ValueError:
        return False

def current_source_names(config: dict) -> set:
    """Names of the sources a full scan would read now (same naming as the scan's health log)."""
    try:
        targets = discovered_targets.merged(ATS_TARGETS)
    except Exception:
        targets = ATS_TARGETS
    profiles = [p for p in config.get("profiles", []) if p.get("enabled", True)]
    names = set()
    for p in profiles:
        names.add(f"Amazon ({p['id']})")
        names.update(f"{ef['name']} ({p['id']})" for ef in ATS_TARGETS["eightfold"])
        names.add(f"Enterprise & Startup LinkedIn+Indeed ({p['id']})")
    for prefix, key in (("GH", "greenhouse"), ("LV", "lever"), ("Ashby", "ashby"), ("SR", "smartrecruiters"),
                        ("WK", "workable"), ("RC", "recruitee")):
        names.update(f"{prefix}:{slug}" for slug in targets.get(key, []))
    names.update(f"WD:{wd['name']}" for wd in targets.get("workday", []))
    if profiles:
        import browser_eightfold
        names.update(f"{site['name']} careers site" for site in browser_eightfold.SITES)
    return names


SCAN_CONCURRENCY = 48        # boards read at once
PER_FAMILY_CONCURRENCY = 8   # per board family (GH, Ashby, LV, WK, RC, SR): one shared server each
FAMILY_CONCURRENCY = {"WD": 20, "RC": 4}   # Workday tenants are separate hosts; Recruitee rate-limits by caller


# MASTER PIPELINE
async def run_all_scrapers(config: dict, target_profile_id: str = "ALL"):
    active_profiles = [
        p for p in config.get("profiles", [])
        if (target_profile_id == "ALL" and p.get("enabled", True)) or p.get("id") == target_profile_id
    ]
    tasks, task_names = [], []
    try:
        targets = discovered_targets.merged(ATS_TARGETS)
    except Exception as e:
        print(f"[Scan] discovered_targets.json unreadable, scanning built-in targets only: {e}")
        targets = ATS_TARGETS

    limits = httpx.Limits(max_connections=250, max_keepalive_connections=50)
    health_state = source_health.load()
    paused = []
    try:
        mutes = company_mutes.Matcher()
    except Exception as e:
        print(f"[Scan] company_mutes.json unreadable, nothing muted this scan: {e}")
        mutes = company_mutes.Matcher({})
    disc_meta = {}
    if mutes:
        try:
            disc_meta = discovered_targets.load().get("_meta", {})
        except Exception:
            disc_meta = {}
    muted_boards = []

    def board_muted(ats, target, *names):
        if not mutes:
            return False
        key = discovered_targets._key(ats, target)
        return mutes.board(key, [(disc_meta.get(key) or {}).get("company"), *names])

    # ~900 boards: started all at once they exhaust the connection pool and time out (PoolTimeout). Cap the
    # boards read at once overall, and per board family (all Ashby / Lever / Greenhouse boards share one server).
    gate_all = asyncio.Semaphore(SCAN_CONCURRENCY)
    gate_family: dict = {}

    scan_t0 = time.time()
    timing: dict = {}  # name -> (seconds working, seconds since scan start when it finished)

    async def _gated(coro_fn, family, name=""):
        fam = gate_family.setdefault(family, asyncio.Semaphore(FAMILY_CONCURRENCY.get(family, PER_FAMILY_CONCURRENCY)))
        async with fam:
            async with gate_all:
                t0 = time.time()
                try:
                    return await coro_fn()
                finally:
                    timing[name] = (round(time.time() - t0, 1), round(time.time() - scan_t0, 1))

    def queue(coro_fn, name):
        # Sources that failed the same lasting way 3 scans running (board gone, access blocked) rest for a week.
        if source_health.should_skip(name, data=health_state):
            paused.append(name)
            return
        family = name.split(":")[0] if ":" in name else name
        tasks.append(_gated(coro_fn, family, name))
        task_names.append(name)

    async with httpx.AsyncClient(follow_redirects=True, limits=limits, timeout=httpx.Timeout(20.0, pool=60.0)) as client:
        for p in active_profiles:
            queue(lambda p=p: scrape_amazon_direct(client, p, config), f"Amazon ({p['id']})")
            for ef in ATS_TARGETS["eightfold"]:
                queue(lambda ef=ef, p=p: scrape_eightfold_direct(client, ef, p, config), f"{ef['name']} ({p['id']})")

        if active_profiles:
            def slug_boards(ats):
                for slug in targets.get(ats, []):
                    if board_muted(ats, slug, slug):
                        muted_boards.append(f"{ats}:{slug}")
                    else:
                        yield slug

            for slug in slug_boards("greenhouse"):
                queue(lambda slug=slug: scrape_greenhouse(client, slug, active_profiles, config), f"GH:{slug}")
            for slug in slug_boards("lever"):
                queue(lambda slug=slug: scrape_lever(client, slug, active_profiles, config), f"LV:{slug}")
            for slug in slug_boards("ashby"):
                queue(lambda slug=slug: scrape_ashby(client, slug, active_profiles, config), f"Ashby:{slug}")
            for slug in slug_boards("smartrecruiters"):
                queue(lambda slug=slug: scrape_smartrecruiters(client, slug, active_profiles, config), f"SR:{slug}")
            for wd in targets.get("workday", []):
                if board_muted("workday", wd, wd.get("name"), wd.get("tenant")):
                    muted_boards.append(f"workday:{wd.get('name')}")
                    continue
                queue(lambda wd=wd: scrape_workday(client, wd, active_profiles, config), f"WD:{wd['name']}")
            for slug in slug_boards("workable"):
                queue(lambda slug=slug: scrape_workable(client, slug, active_profiles, config), f"WK:{slug}")
            for slug in slug_boards("recruitee"):
                queue(lambda slug=slug: scrape_recruitee(client, slug, active_profiles, config), f"RC:{slug}")

            # Microsoft / Starbucks / Qualcomm: their job API refuses plain HTTP, so these read the careers pages in a browser
            import browser_eightfold
            for site in browser_eightfold.SITES:
                queue(lambda site=site: asyncio.to_thread(browser_eightfold.scan_site, site, active_profiles, config),
                      f"{site['name']} careers site")

        for p in active_profiles:
            queue(lambda p=p: asyncio.to_thread(_run_hub_jobspy_sweep, p, config), f"Enterprise & Startup LinkedIn+Indeed ({p['id']})")

        settled = await asyncio.gather(*tasks, return_exceptions=True)

    enriched_jobs, health_log = [], []
    enabled_tracks = set(config.get("enabled_tracks", ["Non-Tech / Business PM", "Process Improvement & Ops", "Technical PM (TPM)"]))
    # Freshness: drop postings older than the lookback window. Jobs with an unknown date are kept.
    cutoff = datetime.now() - timedelta(hours=int(config.get("lookback_hours", 24)))

    muted_jobs = 0
    # Where the scan's time went: per family, the summed work and when its last board finished
    fam_t: dict = {}
    for n, (work, done) in timing.items():
        f = n.split(":")[0] if ":" in n else n.split(" (")[0]
        w, d, c = fam_t.get(f, (0.0, 0.0, 0))
        fam_t[f] = (w + work, max(d, done), c + 1)
    slowest = sorted(timing.items(), key=lambda kv: -kv[1][0])[:8]
    print("[Scan] timing by family (work s / last done at s / sources): " +
          "; ".join(f"{f} {w:.0f}/{d:.0f}/{c}" for f, (w, d, c) in sorted(fam_t.items(), key=lambda kv: -kv[1][1])))
    print("[Scan] slowest sources: " + "; ".join(f"{n} {w}s" for n, (w, _d) in slowest))

    for name, res in zip(task_names, settled):
        if isinstance(res, Exception):
            health_log.append({"source": name, "status": "WARN", "count": 0, "error": str(res)[:120]})
            continue
        kept = stale = bad = 0
        for raw in res:
            # Drop old postings before the (comparatively slow) enrichment: ~3,000 per scan were enriched only
            # to be thrown away. Same test as below, on the raw date.
            try:
                pre_iso = parse_posted_date(raw.get("posted_raw") or raw.get("posted_at"))[0] if isinstance(raw, dict) else None
            except Exception:
                pre_iso = None
            if pre_iso and _is_older_than(pre_iso, cutoff):
                stale += 1
                continue
            try:
                job = enrich_job(raw, config)
            except Exception as e:  # one malformed posting must never abort the whole scan
                bad += 1
                print(f"[Scan] {name}: skipped unparseable posting ({type(e).__name__}: {str(e)[:80]})")
                continue
            if job["role_track"] not in enabled_tracks:
                continue
            if mutes and mutes.company(job.get("company")):
                muted_jobs += 1
                continue
            if _is_older_than(job.get("posted_at"), cutoff):
                stale += 1
                continue
            enriched_jobs.append(job)
            kept += 1
        fetched = getattr(res, "fetched", None)
        # Some requests failed but others worked (e.g. LinkedIn rate-limited, Indeed fine): PARTIAL, not OK.
        partial = list(dict.fromkeys(getattr(res, "errors", None) or []))
        notes = partial[:3] + ([f"{bad} posting(s) could not be parsed"] if bad else [])
        health_log.append({
            "source": name,
            "status": "PARTIAL" if partial else ("EMPTY" if fetched == 0 else "OK"),
            "count": kept,
            "fetched": fetched,
            "stale_dropped": stale,
            **({"error": "; ".join(notes)[:240]} if notes else {}),
        })
    for name in paused:
        health_log.append({"source": name, "status": "PAUSED", "count": 0,
                           "error": f"Skipped until {source_health.paused_until(name, health_state)}: failed {source_health.PAUSE_AFTER} scans in a row"})

    if muted_boards or muted_jobs:
        print(f"[Scan] Muted companies: skipped {len(muted_boards)} board(s), dropped {muted_jobs} job(s)")

    # Promote the direct boards behind kept jobs (mostly LinkedIn/Indeed finds) so the next scan reads them directly.
    try:
        added = discovered_targets.promote(enriched_jobs, ATS_TARGETS)
        if added:
            print(f"[Scan] Promoted {len(added)} direct ATS board(s): {', '.join(added[:10])}")
        health_log.append({"source": "Direct-ATS discovery", "status": "OK", "count": len(added), "fetched": len(added)})
    except Exception as e:
        health_log.append({"source": "Direct-ATS discovery", "status": "WARN", "count": 0, "error": str(e)[:120]})

    return enriched_jobs, health_log
