"""Direct-ATS boards discovered from scanned jobs, scanned alongside taxonomy.ATS_TARGETS.

Jobs found through LinkedIn/Indeed often link straight to the employer's own board (Greenhouse, Lever,
Ashby, SmartRecruiters, Workday). Scanning that board directly is faster, is not rate-limited by LinkedIn,
and applies on the employer's own form. After each scan, promote() adds every new board found in the
kept (role-matched, fresh) jobs to discovered_targets.json; merged() returns the built-in list plus those.

The file is git-ignored: which employers the candidate looks at is personal.
"""
import json
import os
import re
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "discovered_targets.json")

SLUG_ATS = ("greenhouse", "lever", "ashby", "smartrecruiters")
_IGNORED_SLUGS = {"embed", "jobs", "job", "search", "apply", "api", "v1", "boards", "oneclick-ui", "company", "en", "en-us"}
_LOCALE = re.compile(r"^[a-z]{2}(?:-[a-z]{2})?$", re.I)


def extract_target(url: str) -> Tuple[Optional[str], Any]:
    """('greenhouse', 'slug') / ('workday', {host, tenant, site}) for a direct ATS job URL, else (None, None)."""
    u = (url or "").strip()
    low = u.lower()
    m = re.search(r"(?:job-boards|boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_app\?for=)?([a-z0-9_-]+)", low)
    if m:
        return _slug("greenhouse", m.group(1))
    m = re.search(r"jobs(?:\.eu)?\.lever\.co/([a-z0-9_.-]+)", low)
    if m:
        return _slug("lever", m.group(1))
    m = re.search(r"jobs\.ashbyhq\.com/([^/?#]+)", u, re.I)
    if m:
        return _slug("ashby", re.sub(r"%20", " ", m.group(1)))
    m = re.search(r"(?:jobs|careers)\.smartrecruiters\.com/(?:oneclick-ui/company/)?([A-Za-z0-9_-]+)", u)
    if m:
        return _slug("smartrecruiters", m.group(1), keep_case=True)
    m = re.search(r"https?://([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/([^?#]*)", u, re.I)
    if m:
        tenant, wd_n = m.group(1).lower(), m.group(2).lower()
        segs = [s for s in m.group(3).split("/") if s]
        if segs and _LOCALE.match(segs[0]):
            segs = segs[1:]
        if segs and segs[0].lower() not in ("job", "jobs", "wday"):
            return "workday", {"host": f"{tenant}.{wd_n}.myworkdayjobs.com", "tenant": tenant, "site": segs[0]}
    return None, None


_DIRECT_LABELS = (
    (re.compile(r"greenhouse\.io|grnh\.se|[?&]gh_jid=", re.I), "Greenhouse Direct"),
    (re.compile(r"jobs(?:\.eu)?\.lever\.co/", re.I), "Lever Direct"),
    (re.compile(r"ashbyhq\.com/", re.I), "Ashby Direct"),
    (re.compile(r"smartrecruiters\.com/", re.I), "SmartRecruiters Direct"),
    (re.compile(r"myworkdayjobs\.com|myworkdaysite\.com", re.I), "Workday Direct"),
    (re.compile(r"amazon\.jobs/", re.I), "Amazon Direct"),
)


def direct_ats_label(url: str, fallback: str) -> str:
    """'Greenhouse Direct' etc. when a job found on LinkedIn/Indeed links straight to an employer ATS the applier
    fills natively, so direct-only batches include it; otherwise the board label (fallback)."""
    for rx, label in _DIRECT_LABELS:
        if rx.search(url or ""):
            return label
    return fallback


def _slug(ats: str, slug: str, keep_case: bool = False) -> Tuple[Optional[str], Any]:
    s = slug.strip()
    if not keep_case:
        s = s.lower()
    if len(s) < 2 or s.lower() in _IGNORED_SLUGS:
        return None, None
    return ats, s


def _key(ats: str, target: Any) -> str:
    if ats == "workday":
        return f"workday:{target['host'].lower()}/{target['site'].lower()}"
    return f"{ats}:{str(target).lower()}"


def load(path: Optional[str] = None) -> Dict[str, Any]:
    p = path or PATH
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        data = {}
    for ats in SLUG_ATS + ("workday",):
        data.setdefault(ats, [])
    data.setdefault("_meta", {})
    return data


def _save(data: Dict[str, Any], path: Optional[str] = None) -> None:
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "auto_applier"))
    from json_store import atomic_write_json
    atomic_write_json(path or PATH, data)


def merged(builtin: Dict[str, Any], path: Optional[str] = None) -> Dict[str, Any]:
    """builtin ATS targets plus discovered ones (no duplicates; built-in entries win)."""
    disc = load(path)
    out = {k: list(v) if isinstance(v, list) else v for k, v in builtin.items()}
    for ats in SLUG_ATS + ("workday",):
        have = {_key(ats, t) for t in out.get(ats, [])}
        for t in disc.get(ats, []):
            if _key(ats, t) not in have:
                out.setdefault(ats, []).append(t)
                have.add(_key(ats, t))
    return out


def promote(jobs: Iterable[Dict[str, Any]], builtin: Dict[str, Any], path: Optional[str] = None) -> List[str]:
    """Add the direct boards behind these jobs to the discovered file. Returns the keys added."""
    data = load(path)
    known = {_key(ats, t) for ats in SLUG_ATS + ("workday",) for t in list(builtin.get(ats, [])) + data.get(ats, [])}
    known |= {k for k, m in data["_meta"].items() if m.get("dead")}  # boards verified gone are never re-added
    added: List[str] = []
    for job in jobs:
        for url in (job.get("original_url"), job.get("url")):
            ats, target = extract_target(url or "")
            if not ats:
                continue
            k = _key(ats, target)
            if k not in known:
                company = str(job.get("company") or "").strip()
                if ats == "workday":
                    target = dict(target, name=company or target["tenant"])
                data[ats].append(target)
                data["_meta"][k] = {"company": company, "first_seen": datetime.now().isoformat(timespec="seconds"), "from": (url or "")[:200]}
                known.add(k)
                added.append(k)
            break
    if added:
        _save(data, path)
    return added
