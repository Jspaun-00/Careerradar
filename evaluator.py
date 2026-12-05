import re
import html
import json
import bs4
from datetime import datetime, date, timezone, timedelta
from taxonomy import normalize_company

SALARY_REGEX = re.compile(
    r"\$\s?(\d{2,3}(?:,\d{3})+(?:\.\d{2})?|\d{2,3}[kK])\s*(?:-|to|–|—)\s*\$\s?(\d{2,3}(?:,\d{3})+(?:\.\d{2})?|\d{2,3}[kK])",
    re.IGNORECASE
)

STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "your", "will", "have", "are",
    "work", "team", "role", "experience", "years", "ability", "skills", "including", "our"
}

# Tokens that describe "anywhere in the US" rather than a specific metro.
_GENERIC_LOCATION_TOKENS = {"remote", "us", "usa", "u.s.", "united states"}
_US_TOKENS = {"us", "usa", "u.s.", "united states"}
# Non-US places that must never match on their own (applies to every hub, on top of profile forbidden_tokens).
_FOREIGN_TOKENS = (
    "canada", "uk", "united kingdom", "england", "india", "europe", "emea", "apac", "latam",
    "germany", "france", "ireland", "netherlands", "spain", "portugal", "poland", "italy", "sweden",
    "switzerland", "belgium", "denmark", "norway", "finland", "austria", "czech", "romania", "ukraine",
    "russia", "israel", "uae", "dubai", "australia", "new zealand", "singapore", "japan", "china",
    "hong kong", "taiwan", "korea", "philippines", "vietnam", "indonesia", "malaysia", "thailand",
    "mexico", "brazil", "argentina", "chile", "colombia", "costa rica", "south africa",
    "london", "toronto", "ontario", "british columbia", "quebec", "bangalore", "bengaluru", "hyderabad",
    "sydney", "melbourne, australia", "tokyo", "dublin", "berlin", "munich", "paris", "amsterdam", "tel aviv",
)


_US_STATES = {
    "AL": "alabama", "AK": "alaska", "AZ": "arizona", "AR": "arkansas", "CA": "california", "CO": "colorado",
    "CT": "connecticut", "DE": "delaware", "DC": "district of columbia", "FL": "florida", "GA": "georgia",
    "HI": "hawaii", "ID": "idaho", "IL": "illinois", "IN": "indiana", "IA": "iowa", "KS": "kansas",
    "KY": "kentucky", "LA": "louisiana", "ME": "maine", "MD": "maryland", "MA": "massachusetts",
    "MI": "michigan", "MN": "minnesota", "MS": "mississippi", "MO": "missouri", "MT": "montana",
    "NE": "nebraska", "NV": "nevada", "NH": "new hampshire", "NJ": "new jersey", "NM": "new mexico",
    "NY": "new york", "NC": "north carolina", "ND": "north dakota", "OH": "ohio", "OK": "oklahoma",
    "OR": "oregon", "PA": "pennsylvania", "RI": "rhode island", "SC": "south carolina", "SD": "south dakota",
    "TN": "tennessee", "TX": "texas", "UT": "utah", "VT": "vermont", "VA": "virginia", "WA": "washington",
    "WV": "west virginia", "WI": "wisconsin", "WY": "wyoming",
}


def _normalize_states(low: str) -> str:
    """'Vancouver, Washington, United States' -> 'vancouver, wa, united states' so tokens like 'vancouver, wa' match."""
    for code, name in _US_STATES.items():
        low = re.sub(rf",\s*{name}(?![a-z])", f", {code.lower()}", low)
    return low


def _looks_like_us_location(loc_str: str) -> bool:
    """', TX' style state code or a full state name after a comma."""
    if any(m in _US_STATES for m in re.findall(r",\s*([A-Z]{2})\b", loc_str)):
        return True
    low = loc_str.lower()
    return any(re.search(rf",\s*{name}(?![a-z])", low) for name in _US_STATES.values())


def _has_token(low: str, token: str) -> bool:
    """Whole-word match, so 'us' doesn't match 'Austin'/'Australia' and 'kent' doesn't match 'Kentucky'."""
    return re.search(rf"(?<![a-z]){re.escape(token)}(?![a-z])", low) is not None


def strict_location_match(loc_str: str, profile: dict, include_remote_us: bool = False) -> bool:
    """True if a posting's location belongs to this hub profile."""
    if not loc_str:
        return False
    low = _normalize_states(loc_str.lower())
    city_tokens = [t.lower() for t in profile.get("city_tokens", [])]
    has_target_city = any(_has_token(low, t) for t in city_tokens if t not in _GENERIC_LOCATION_TOKENS)
    lists_us = any(_has_token(low, t) for t in _US_TOKENS if t in city_tokens)

    # 1. Block forbidden / foreign places, unless a multi-location string also lists a target city
    #    (or, for the national profile, explicitly lists the US). "Remote" alone never overrides this.
    forbidden = [b.lower() for b in profile.get("forbidden_tokens", [])] + list(_FOREIGN_TOKENS)
    if any(_has_token(low, b) for b in forbidden) and not (has_target_city or lists_us):
        return False

    # 2. Explicit metro city names (Seattle, Bellevue, Denver, Austin, ...)
    if has_target_city:
        return True

    # 3. National-style profiles (city_tokens include generic US tokens): any US location qualifies.
    if any(t in _GENERIC_LOCATION_TOKENS for t in city_tokens):
        if any(_has_token(low, t) for t in city_tokens if t in _GENERIC_LOCATION_TOKENS) or _looks_like_us_location(loc_str):
            return True

    # 4. Strict word-boundary state code (", WA" but never "New South Wales" or "Waltham")
    state_code = profile.get("state_code", "")
    if state_code and re.search(rf"(?:,\s*|\b){re.escape(state_code)}(?:\b|$)", loc_str):
        return True

    # 5. Optional US-remote for city hubs (off by default so remote jobs don't duplicate across hubs)
    return bool(include_remote_us and _has_token(low, "remote"))


def classify_strict_3way_track(title: str, description: str, config: dict) -> str:
    """
    Strictly separates:
    1. Technical PM (TPM) — quarantines any hardware/software/avionics/infra/AI engineering PM role
    2. Process Improvement & Ops — Six Sigma, Continuous Improvement, Kaizen, Operational Excellence
    3. Non-Tech / Business PM — Pure Business, Strategic, GTM, People, Compliance, Supply Chain, Ops PM
    """
    t_low = (title or "").lower()
    d_low = (description or "")[:1500].lower()

    # Step 1: Check if Title or Core Focus is Technical PM (Strict Quarantine)
    tech_tokens = config.get("technical_quarantine_keywords", [])
    if any(tok.lower() in t_low for tok in tech_tokens):
        return "Technical PM (TPM)"

    # Also quarantine if title says "Program Manager" alongside deep engineering hardware/software org tags
    if re.search(r"\b(asic|fpga|avionics|silicon|firmware|sw/fw|kernel|kubernetes|cloud infra|machine learning|llm|propulsion)\b", t_low + " " + d_low[:400]):
        return "Technical PM (TPM)"

    # Step 2: Check if Process Improvement / Operational Excellence
    pi_tokens = config.get("process_improvement_keywords", [])
    if any(tok.lower() in t_low for tok in pi_tokens):
        return "Process Improvement & Ops"
    if any(tok.lower() in d_low[:600] for tok in ["lean six sigma", "continuous improvement", "value stream mapping", "kaizen", "operational excellence"]):
        return "Process Improvement & Ops"

    # Step 3: Pure Non-Tech / Business Program Manager
    return "Non-Tech / Business PM"

def compute_knowledge_bank_match(title: str, description: str, track: str, kb_text: str):
    """Scores the job against the user's personal Knowledge Bank stories and returns matched keywords."""
    if not kb_text or not kb_text.strip():
        return 50, ["Standard Profile Match"]

    # Extract meaningful multi-word and single-word competencies from Knowledge Bank
    high_value_phrases = [
        "process improvement", "continuous improvement", "operational excellence", "lean six sigma",
        "program management", "cross-functional", "stakeholder management", "change management",
        "business operations", "cost reduction", "kpi", "kaizen", "value stream", "pmo",
        "transformation", "supply chain", "governance", "roadmap", "process re-engineering",
        "executive reporting", "risk management", "vendor management", "workflow automation"
    ]
    kb_low = kb_text.lower()
    job_blob = f"{title} {description}".lower()

    matched_Competencies = []
    for phrase in high_value_phrases:
        if phrase in kb_low and phrase in job_blob:
            matched_Competencies.append(phrase.title())

    # Token overlap fallback
    kb_words = {w for w in re.findall(r"[a-z]{4,}", kb_low) if w not in STOPWORDS}
    job_words = {w for w in re.findall(r"[a-z]{4,}", job_blob) if w not in STOPWORDS}
    overlap = kb_words.intersection(job_words)

    raw_ratio = min(1.0, (len(matched_Competencies) * 0.18) + (len(overlap) / max(12, len(kb_words) * 0.35)))
    kb_score = int(45 + (raw_ratio * 55))

    if track in ["Non-Tech / Business PM", "Process Improvement & Ops"]:
        kb_score = min(100, kb_score + 8)

    top_tags = matched_Competencies[:4] if matched_Competencies else [w.capitalize() for w in list(overlap)[:3]]
    return kb_score, (top_tags or ["Core PM Alignment"])

def _parse_dollar(val_str: str) -> int:
    clean = val_str.lower().replace(",", "").replace("$", "").strip()
    if clean.endswith("k"):
        return int(float(clean[:-1]) * 1000)
    return int(float(clean))

def extract_salary(text: str, est_base: str, min_from_board=None, max_from_board=None):
    try:
        if min_from_board and max_from_board and float(min_from_board) > 35000:
            lo, hi = int(float(min_from_board)), int(float(max_from_board))
            return lo, hi, f"${int(lo/1000)}k - ${int(hi/1000)}k (Verified)"
    except Exception:
        pass

    if text:
        match = SALARY_REGEX.search(text)
        if match:
            try:
                lo = _parse_dollar(match.group(1))
                hi = _parse_dollar(match.group(2))
                if 45000 <= lo <= 650000:
                    return lo, hi, f"${int(lo/1000)}k - ${int(hi/1000)}k (Posted)"
            except Exception:
                pass

    if est_base and est_base != "Not Listed":
        return 0, 0, f"{est_base} (Tier Est.)"
    return 0, 0, "Not Listed"

def classify_seniority(title: str) -> str:
    t = (title or "").lower()
    if any(k in t for k in ["principal", "director", "head of", "vp", "staff"]):
        return "Principal / Staff / Dir"
    if any(k in t for k in ["senior", "sr.", "sr ", "lead", "iii"]):
        return "Senior (Sr / L6)"
    return "Mid-Senior (L5 / II)"

UNKNOWN_DATE = (None, "Date unknown", False)


def _to_local_naive(dt: datetime) -> datetime:
    """Converts timezone-aware datetimes (e.g. UTC from Ashby/Greenhouse) to local wall-clock time.
    pandas Timestamps (JobSpy) are converted to plain datetimes first: Timestamp.astimezone() needs an argument."""
    if hasattr(dt, "to_pydatetime"):
        dt = dt.to_pydatetime()
    return dt.astimezone().replace(tzinfo=None) if dt.tzinfo is not None else dt


def parse_posted_date(val):
    """Returns (local_naive_iso | None, display, has_exact_time). Unparseable dates return UNKNOWN_DATE
    instead of pretending the job was posted right now."""
    now = datetime.now()
    today_date = now.date()

    if not val or str(val) in ("NaT", "nan", "None"):  # pandas NaT/NaN are truthy
        return UNKNOWN_DATE

    # 1. Numeric timestamp (Lever epoch ms)
    if isinstance(val, (int, float)):
        ts = val / 1000.0 if val > 1e11 else val
        try:
            dt = datetime.fromtimestamp(ts)
            has_time = True
            iso = dt.isoformat()
            if dt.date() == today_date:
                disp = f"Today, {dt.strftime('%I:%M %p').lstrip('0')}"
            elif dt.date() == today_date - timedelta(days=1):
                disp = f"Yesterday, {dt.strftime('%I:%M %p').lstrip('0')}"
            else:
                disp = dt.strftime("%b %d, %I:%M %p").replace(" 0", " ")
            return iso, disp, has_time
        except Exception:
            return UNKNOWN_DATE

    # 2. Python date or datetime object (e.g. from JobSpy / pandas)
    if isinstance(val, datetime):
        dt = _to_local_naive(val)
        has_time = not (dt.hour == 0 and dt.minute == 0 and dt.second == 0)
        iso = dt.isoformat()
        if has_time:
            time_str = dt.strftime("%I:%M %p").lstrip("0")
            if dt.date() == today_date:
                disp = f"Today, {time_str}"
            elif dt.date() == today_date - timedelta(days=1):
                disp = f"Yesterday, {time_str}"
            else:
                disp = dt.strftime("%b %d, ") + time_str
        else:
            if dt.date() == today_date:
                disp = f"Today ({dt.strftime('%b %d')})"
            elif dt.date() == today_date - timedelta(days=1):
                disp = f"Yesterday ({dt.strftime('%b %d')})"
            else:
                disp = dt.strftime("%b %d").replace(" 0", " ")
        return iso, disp, has_time

    if isinstance(val, date):
        d = val
        dt = datetime.combine(d, datetime.min.time())
        iso = dt.isoformat()
        if d == today_date:
            disp = f"Today ({d.strftime('%b %d')})"
        elif d == today_date - timedelta(days=1):
            disp = f"Yesterday ({d.strftime('%b %d')})"
        else:
            disp = d.strftime("%b %d").replace(" 0", " ")
        return iso, disp, False

    # 3. String parsing
    s = str(val).strip()

    # Relative time expressions (e.g. "3 hours ago", "42 hours ago", "15 minutes ago", "about 4 hours", "Active 24 hours ago")
    m_rel = re.search(r"(\d+)\s*(second|sec|minute|min|hour|hr|day|week|month)", s, re.IGNORECASE)
    if m_rel:
        num = int(m_rel.group(1))
        unit = m_rel.group(2).lower()
        if "sec" in unit:
            est_dt = now - timedelta(seconds=num)
            return est_dt.isoformat(), f"Today, {est_dt.strftime('%I:%M %p').lstrip('0')}", True
        elif "min" in unit:
            est_dt = now - timedelta(minutes=num)
            return est_dt.isoformat(), f"Today, {est_dt.strftime('%I:%M %p').lstrip('0')} ({num}m ago)", True
        elif "hour" in unit or "hr" in unit:
            est_dt = now - timedelta(hours=num)
            time_str = est_dt.strftime("%I:%M %p").lstrip("0")
            if est_dt.date() == today_date:
                disp = f"Today, {time_str} ({num}h ago)"
            elif est_dt.date() == today_date - timedelta(days=1):
                disp = f"Yesterday, {time_str} ({num}h ago)"
            else:
                disp = est_dt.strftime("%b %d, ") + f"{time_str} ({num}h ago)"
            return est_dt.isoformat(), disp, True
        elif "day" in unit:
            est_dt = now - timedelta(days=num)
            time_str = est_dt.strftime("%I:%M %p").lstrip("0")
            if num == 1:
                disp = f"Yesterday, ~{time_str}"
            else:
                disp = f"{num}d ago ({est_dt.strftime('%b %d')})"
            return est_dt.isoformat(), disp, True
        elif "week" in unit:
            est_dt = now - timedelta(weeks=num)
            disp = f"{num}w ago ({est_dt.strftime('%b %d')})"
            return est_dt.isoformat(), disp, False
        elif "month" in unit:
            est_dt = now - timedelta(days=num * 30)
            disp = f"{num}mo ago ({est_dt.strftime('%b %d')})"
            return est_dt.isoformat(), disp, False

    # Workday formats
    low = s.lower()
    if "just posted" in low or "moments ago" in low:
        return now.isoformat(), f"Today, {now.strftime('%I:%M %p').lstrip('0')}", True
    elif "today" in low:
        iso = datetime.combine(today_date, now.time()).isoformat()
        return iso, f"Today, {now.strftime('%I:%M %p').lstrip('0')}", True
    elif "yesterday" in low:
        yd = today_date - timedelta(days=1)
        iso = datetime.combine(yd, now.time()).isoformat()
        return iso, f"Yesterday, ~{now.strftime('%I:%M %p').lstrip('0')}", True
    m_days = re.search(r"(\d+)\+?\s+days?\s+ago", low)
    if m_days:
        num = int(m_days.group(1))
        d = today_date - timedelta(days=num)
        iso = datetime.combine(d, now.time()).isoformat()
        return iso, f"{num}d ago ({d.strftime('%b %d')})", False

    # ISO format (Greenhouse / Ashby / Workday)
    try:
        clean_s = s.replace("Z", "+00:00")
        dt = _to_local_naive(datetime.fromisoformat(clean_s))
        has_time = not (dt.hour == 0 and dt.minute == 0 and dt.second == 0)
        iso = dt.isoformat()
        d = dt.date()
        time_str = dt.strftime("%I:%M %p").lstrip("0")
        if has_time:
            if d == today_date:
                disp = f"Today, {time_str}"
            elif d == today_date - timedelta(days=1):
                disp = f"Yesterday, {time_str}"
            else:
                disp = dt.strftime("%b %d, ") + time_str
        else:
            if d == today_date:
                disp = f"Today ({d.strftime('%b %d')})"
            elif d == today_date - timedelta(days=1):
                disp = f"Yesterday ({d.strftime('%b %d')})"
            else:
                disp = d.strftime("%b %d").replace(" 0", " ")
        return iso, disp, has_time
    except Exception:
        pass

    # Formatted date strings (e.g. October 15, 2026 or 2026-10-15)
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(s, fmt)
            d = dt.date()
            iso = dt.isoformat()
            if d == today_date:
                disp = f"Today ({d.strftime('%b %d')})"
            elif d == today_date - timedelta(days=1):
                disp = f"Yesterday ({d.strftime('%b %d')})"
            else:
                disp = d.strftime("%b %d").replace(" 0", " ")
            return iso, disp, False
        except Exception:
            pass

    return UNKNOWN_DATE

def score_fit(title: str, description: str, track: str, tier: str, kb_text: str):
    """(fit_score, matched_skill_tags, fit_detail). fit_detail lists requirement gaps and alignments with evidence
    from the job description (see fit_requirements.py); the score is the profile match minus those gaps."""
    import fit_requirements as fr
    kb_score, matched_skills = compute_knowledge_bank_match(title, description, track, kb_text)
    tier = tier or ""
    tier_bonus = 12 if "Tier 1" in tier else 9 if "Tier 2" in tier else 6 if "Tier 3" in tier or "Tier 4" in tier else 0
    base = max(20, min(100, int(kb_score * 0.88) + tier_bonus))
    detail = fr.assess(title, description or "")
    final = fr.adjust_score(base, detail)
    detail.update(base=base, version=fr.SCORING_VERSION)
    return final, list(matched_skills), detail


def enrich_job(raw_job: dict, config: dict) -> dict:
    title = raw_job.get("title", "")
    desc = raw_job.get("description", "")
    raw_company = raw_job.get("company", "Unknown")

    canonical_comp, sub_brand, tier, est_base = normalize_company(raw_company)
    track = classify_strict_3way_track(title, desc, config)
    seniority = classify_seniority(title)
    sal_min, sal_max, sal_display = extract_salary(
        f"{title} {desc}", est_base, raw_job.get("salary_min"), raw_job.get("salary_max")
    )

    final_score, all_matched_skills, fit_detail = score_fit(
        title, desc, track, tier, config.get("knowledge_bank_text", "")
    )

    combined_loc = f"{title} {raw_job.get('location', '')} {desc[:300]}".lower()
    work_mode = "Remote" if "remote" in combined_loc else "Hybrid" if "hybrid" in combined_loc else "Onsite / Flex"

    # Parse posted date and time granularity
    raw_date = raw_job.get("posted_raw") or raw_job.get("posted_at")
    posted_iso, posted_display, has_exact_time = parse_posted_date(raw_date)

    raw_job.update({
        "company": canonical_comp,
        "sub_brand": sub_brand,
        "tier": tier,
        "role_track": track,
        "seniority": seniority,
        "work_mode": work_mode,
        "salary_min": sal_min,
        "salary_max": sal_max,
        "salary_display": sal_display,
        "fit_score": final_score,
        "matched_skills": ", ".join(all_matched_skills),
        "fit_detail": json.dumps(fit_detail, ensure_ascii=False),
        "posted_at": posted_iso,
        "posted_display": posted_display,
        "has_exact_time": 1 if has_exact_time else 0
    })
    return raw_job
