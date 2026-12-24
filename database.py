import sqlite3
import json
import hashlib
import os
import re
import shutil
import threading
from contextlib import contextmanager
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse
from datetime import datetime, timezone
from taxonomy import DEFAULT_CONFIG

try:
    import fcntl
except ImportError:
    fcntl = None

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "career_radar_v4.db")
LEDGER_JSON_PATH = os.path.join(BASE_DIR, "auto_applier", "applied_jobs_ledger.json")
LEDGER_BAK_PATH = LEDGER_JSON_PATH + ".bak"
LEDGER_LOCK_PATH = LEDGER_JSON_PATH + ".lock"
RUN_HISTORY_JSON_PATH = os.path.join(BASE_DIR, "auto_applier", "logs", "run_history.json")
WORKDAY_ACCOUNTS_JSON_PATH = os.path.join(BASE_DIR, "auto_applier", "workday_accounts.json")

_LEDGER_THREAD_LOCK = threading.Lock()

# Query parameters that identify a specific job requisition (preserved during canonicalization)
_KEEP_JOB_QUERY_PARAMS = {"gh_jid", "jk", "jobid", "job_id", "requisitionid", "reqid"}


def _connect_db(isolation_level="DEFERRED") -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=15.0, isolation_level=isolation_level)
    try:
        conn.execute("PRAGMA busy_timeout = 5000")
    except Exception:
        pass
    return conn


@contextmanager
def _ledger_file_lock():
    os.makedirs(os.path.dirname(LEDGER_LOCK_PATH), exist_ok=True)
    with _LEDGER_THREAD_LOCK:
        lock_fh = open(LEDGER_LOCK_PATH, "a+", encoding="utf-8")
        try:
            if fcntl is not None:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            if fcntl is not None:
                try:
                    fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
                except Exception:
                    pass
            lock_fh.close()


def _clean_url_for_ledger(url: str) -> str:
    u = (url or "").strip()
    if not u:
        return ""
    u = re.sub(r"#.*$", "", u)
    return u.rstrip("/")


def _canonicalize_url_for_dedup(url: str) -> str:
    """Strips fragments, trailing slashes, and tracking query params while preserving job-ID params."""
    u = _clean_url_for_ledger(url)
    if not u:
        return ""
    try:
        p = urlparse(u)
        if not p.scheme or not p.netloc:
            return u
        path = re.sub(r"/apply(?:/.*)?$", "", p.path or "").rstrip("/")
        kept_qs = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=False) if k.lower() in _KEEP_JOB_QUERY_PARAMS]
        kept_qs.sort()
        new_query = urlencode(kept_qs)
        return urlunparse((p.scheme.lower(), p.netloc.lower(), path, "", new_query, ""))
    except Exception:
        return u


def _extract_workday_req_key(url: str) -> str:
    u = _canonicalize_url_for_dedup(url)
    if not u or "myworkday" not in u.lower():
        return ""
    try:
        p = urlparse(u)
        host = (p.netloc or "").lower()
        path = (p.path or "").rstrip("/")
    except Exception:
        return ""
    m = re.search(r"_([A-Z0-9][A-Z0-9_-]*?)(?:/apply(?:/.*)?)?$", path, re.I)
    if m:
        return f"wd_req::{host}::{m.group(1).lower()}"
    return ""


def _extract_ats_job_key(url: str) -> str:
    """Extracts a canonical ATS requisition/job key when present so distinct reqs with identical titles aren't conflated."""
    u = _clean_url_for_ledger(url)
    if not u:
        return ""
    wreq = _extract_workday_req_key(u)
    if wreq:
        return wreq
    try:
        p = urlparse(u)
        host = (p.netloc or "").lower()
        path = (p.path or "").rstrip("/")
        qs = {k.lower(): v for k, v in parse_qsl(p.query)}
    except Exception:
        return ""
    if "gh_jid" in qs and qs["gh_jid"]:
        if "greenhouse.io" in host:  # boards. / job-boards. / embed copies of one job share one key
            m = re.search(r"^/(?:embed/)?([^/]+)", path)
            if m and m.group(1).lower() not in ("embed", "job_app", "jobs"):
                return f"gh::{m.group(1).lower()}::{qs['gh_jid']}"
        return f"gh::{host}::{qs['gh_jid']}"
    if "greenhouse.io" in host and path.endswith("/embed/job_app") and qs.get("token", "").isdigit():
        return f"gh::{(qs.get('for') or host).lower()}::{qs['token']}"
    if "greenhouse.io" in host:
        m = re.search(r"/([^/]+)/jobs/(\d+)", path)
        if m:
            return f"gh::{m.group(1).lower()}::{m.group(2)}"
    if "ashbyhq.com" in host:
        m = re.search(r"/([^/]+)/([0-9a-f]{8}-[0-9a-f-]{27,})", path, re.I)
        if m:
            return f"ashby::{m.group(1).lower()}::{m.group(2).lower()}"
    if "lever.co" in host:
        m = re.search(r"/([^/]+)/([0-9a-f]{8}-[0-9a-f-]{27,})", path, re.I)
        if m:
            return f"lever::{m.group(1).lower()}::{m.group(2).lower()}"
    if "smartrecruiters.com" in host:
        m = re.search(r"/([^/]+)/(\d+)", path)
        if m:
            return f"sr::{m.group(1).lower()}::{m.group(2)}"
        m_pub = re.search(r"/company/([^/]+)/publication/([0-9a-f-]+)", path, re.I)
        if m_pub:
            return f"sr::{m_pub.group(1).lower()}::{m_pub.group(2).lower()}"
    if "rippling.com" in host:
        m = re.search(r"/([^/]+)/jobs/([0-9a-f-]{8,})", path, re.I)
        if m:
            return f"rippling::{m.group(1).lower()}::{m.group(2).lower()}"
    if "icims.com" in host:
        m = re.search(r"/jobs/(\d+)", path)
        if m:
            return f"icims::{host}::{m.group(1)}"
    if "linkedin.com" in host:
        m = re.search(r"/jobs/view/(\d+)", path)
        if m:
            return f"li::{m.group(1)}"
    if "indeed.com" in host and qs.get("jk"):
        return f"indeed::{qs['jk']}"
    return ""


_GENERIC_URL_RE = re.compile(r"^chrome-error:|^about:|/embed/job_(?:app|board)$|/(?:login|signin|sign-in)$|/userhome$", re.I)


def _is_generic_url(u: str) -> bool:
    """A page address that names no job (Greenhouse's post-submit /embed/job_app, a Workday /login,
    chrome-error://): it must never become a ledger key, or every job reducing to it looks applied."""
    if not u or "::" in u or not _GENERIC_URL_RE.search(u):
        return False
    return not _extract_ats_job_key(u)


def _ats_id(key: str) -> str:
    """Greenhouse job ids are global: 'gh::<host-or-board>::123' -> 'ghid::123'. Other keys unchanged."""
    m = re.match(r"gh::[^:]+::(\d+)$", key or "")
    return f"ghid::{m.group(1)}" if m else (key or "")


def _primary_ats_key(url: str = "", original_url: str = "") -> str:
    """The job's ATS id from either link, skipping LinkedIn/Indeed ids (an aggregator copy of a direct job)."""
    for u in (url, original_url):
        k = _ats_id(_extract_ats_job_key(u))
        if k and not k.startswith(("li::", "indeed::")):
            return k
    return ""


def _url_keys_for_job(url: str = "", original_url: str = "") -> list:
    keys = []
    for raw in (url, original_url):
        for cand in (_clean_url_for_ledger(raw), _canonicalize_url_for_dedup(raw), _extract_ats_job_key(raw)):
            if cand and not _is_generic_url(cand) and cand not in keys:
                keys.append(cand)
            gid = _ats_id(cand) if cand else ""
            if gid.startswith("ghid::") and gid not in keys:
                keys.append(gid)
    return keys


def _norm_key_conflicts_on_req(url_a: str, url_b: str) -> bool:
    """Returns True if both URLs carry distinct ATS job/req IDs (meaning they are genuinely different requisitions)."""
    ka = _ats_id(_extract_ats_job_key(url_a))
    kb = _ats_id(_extract_ats_job_key(url_b))
    # Only ids from the same system can disagree: a LinkedIn/Indeed id next to an ATS id says nothing.
    return bool(ka and kb and ka.split("::")[0] == kb.split("::")[0] and ka != kb)


def _make_norm_job_key(company: str, title: str) -> str:
    comp_clean = re.sub(r"(?i)\s+(industries|llc|inc\.?|corp\.?|corporation|group|international)\b", "", (company or "")).strip().lower()
    comp_clean = re.sub(r"\s*\(.*?\)", "", comp_clean).strip()
    norm_t = _normalize_title_for_dedup(title or "")
    if not comp_clean and not norm_t:
        return ""
    return f"{comp_clean}::{norm_t}"


def _read_ledger_unlocked() -> dict:
    for path in (LEDGER_JSON_PATH, LEDGER_BAK_PATH):
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict) and "by_norm_key" in data and "by_url" in data:
                        return data
            except Exception:
                continue
    return {"by_norm_key": {}, "by_url": {}}


def load_applied_ledger() -> dict:
    with _ledger_file_lock():
        return _read_ledger_unlocked()


def _write_ledger_unlocked(ledger: dict) -> None:
    os.makedirs(os.path.dirname(LEDGER_JSON_PATH), exist_ok=True)
    tmp_path = f"{LEDGER_JSON_PATH}.tmp.{os.getpid()}.{threading.get_ident()}"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(ledger, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        # Keep a known-good .bak snapshot before swapping
        if os.path.exists(LEDGER_JSON_PATH) and os.path.getsize(LEDGER_JSON_PATH) > 2:
            try:
                with open(LEDGER_JSON_PATH, "r", encoding="utf-8") as prev_f:
                    prev_data = json.load(prev_f)
                if isinstance(prev_data, dict) and "by_norm_key" in prev_data:
                    shutil.copy2(LEDGER_JSON_PATH, LEDGER_BAK_PATH)
            except Exception:
                pass
        os.replace(tmp_path, LEDGER_JSON_PATH)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass


def save_applied_ledger(ledger: dict) -> None:
    try:
        with _ledger_file_lock():
            _write_ledger_unlocked(ledger)
    except Exception:
        pass


def record_job_in_persistent_ledger(
    company: str,
    title: str,
    url: str,
    status: str,
    resume_catered: int = 1,
    reason: str = "",
    original_url: str = ""
) -> None:
    if status not in ("APPLIED", "HIDDEN") and not resume_catered:
        return
    with _ledger_file_lock():
        ledger = _read_ledger_unlocked()
        nk = _make_norm_job_key(company, title)
        u_clean = _clean_url_for_ledger(url)
        u_orig_clean = _clean_url_for_ledger(original_url)
        now_iso = datetime.now(timezone.utc).isoformat()
        if nk:
            existing = ledger["by_norm_key"].get(nk, {})
            conflicts_existing_applied = (
                existing.get("status") == "APPLIED"
                and status != "APPLIED"
                and _norm_key_conflicts_on_req(u_clean or u_orig_clean, existing.get("url") or existing.get("original_url") or "")
            )
            if not conflicts_existing_applied:
                # Never downgrade APPLIED to HIDDEN or NEW
                final_status = "APPLIED" if (existing.get("status") == "APPLIED" or status == "APPLIED") else (
                    "HIDDEN" if (existing.get("status") == "HIDDEN" or status == "HIDDEN") else existing.get("status", status)
                )
                ledger["by_norm_key"][nk] = {
                    "company": company or existing.get("company", ""),
                    "title": title or existing.get("title", ""),
                    "url": u_clean or existing.get("url", ""),
                    "original_url": u_orig_clean or existing.get("original_url", ""),
                    "status": final_status,
                    "resume_catered": 1 if (resume_catered or existing.get("resume_catered") or final_status == "APPLIED") else 0,
                    "reason": reason or existing.get("reason", ""),
                    "updated_at": now_iso,
                    # set once, when the entry first becomes APPLIED (updated_at moves on every touch)
                    "applied_at": existing.get("applied_at") or (now_iso if final_status == "APPLIED" and existing.get("status") != "APPLIED" else ""),
                }
        for candidate_u in _url_keys_for_job(u_clean, u_orig_clean):
            if candidate_u and status in ("APPLIED", "HIDDEN"):
                if ledger["by_url"].get(candidate_u) != "APPLIED":
                    ledger["by_url"][candidate_u] = status
        _write_ledger_unlocked(ledger)


def remove_job_from_persistent_ledger(company: str, title: str, url: str = "", original_url: str = "") -> None:
    """Explicitly removes an un-marked job from applied_jobs_ledger.json when user confirms un-marking APPLIED."""
    with _ledger_file_lock():
        ledger = _read_ledger_unlocked()
        changed = False
        for k in _url_keys_for_job(url, original_url):
            if k in ledger.get("by_url", {}):
                del ledger["by_url"][k]
                changed = True
        nk = _make_norm_job_key(company, title)
        if nk and nk in ledger.get("by_norm_key", {}):
            entry = ledger["by_norm_key"][nk]
            if not _norm_key_conflicts_on_req(url or original_url, entry.get("url") or entry.get("original_url") or ""):
                del ledger["by_norm_key"][nk]
                changed = True
        if changed:
            _write_ledger_unlocked(ledger)


def is_already_applied(company: str = "", title: str = "", url: str = "", original_url: str = "") -> dict:
    """
    Single-source-of-truth duplicate guard across applied_jobs_ledger.json and SQLite.
    Matches canonical URL and ATS Req/Job ID first; only falls back to (company, normalized_title)
    when the two URLs do NOT carry conflicting distinct ATS Job/Req IDs.
    """
    cand_keys = _url_keys_for_job(url, original_url)
    nk = _make_norm_job_key(company, title)
    primary_url = url or original_url

    # 1. Check persistent applied_jobs_ledger.json (covers purged DB rows & cross-session history)
    ledger = load_applied_ledger()
    by_url = ledger.get("by_url") or {}
    for k in cand_keys:
        if by_url.get(k) == "APPLIED":
            return {"applied": True, "reason": "ledger_url_or_req_id", "matched_key": k}
    cand_gh = {k for k in cand_keys if k.startswith("ghid::")}
    if cand_gh:  # older ledger keys carry the host ('gh::boards.greenhouse.io::123'): compare the job id
        for k, v in by_url.items():
            if v == "APPLIED" and k.startswith("gh::") and _ats_id(k) in cand_gh:
                return {"applied": True, "reason": "ledger_url_or_req_id", "matched_key": k}
    if nk:
        entry = (ledger.get("by_norm_key") or {}).get(nk)
        if entry and entry.get("status") == "APPLIED":
            entry_url = entry.get("url") or entry.get("original_url") or ""
            if not _norm_key_conflicts_on_req(primary_url, entry_url):
                return {"applied": True, "reason": "ledger_norm_key", "matched_key": nk}

    # 2. Check SQLite jobs table (status == 'APPLIED')
    if os.path.exists(DB_PATH):
        try:
            with _connect_db() as conn:
                rows = conn.execute(
                    "SELECT dedup_key, company, title, url, coalesce(original_url, '') FROM jobs WHERE status = 'APPLIED'"
                ).fetchall()
            cand_set = set(cand_keys)
            for dk, r_comp, r_tit, r_url, r_orig in rows:
                r_keys = _url_keys_for_job(r_url or "", r_orig or "")
                if cand_set and cand_set.intersection(r_keys):
                    return {"applied": True, "reason": "db_url_or_req_id", "matched_key": dk}
                if nk:
                    r_nk = _make_norm_job_key(r_comp or "", r_tit or "")
                    if r_nk == nk and not _norm_key_conflicts_on_req(primary_url, r_url or r_orig or ""):
                        return {"applied": True, "reason": "db_norm_key", "matched_key": dk}
        except Exception:
            pass

    return {"applied": False, "reason": "", "matched_key": ""}


SAME_TITLE_HOLD_DAYS = 60


def recent_title_applications(days: int = SAME_TITLE_HOLD_DAYS) -> dict:
    """{company+title key: (newest application time ISO, url)} for applications in the last `days` days. Owner rule
    (2026-12-22): a second posting of a title already applied to at that company in this window is held in Staged,
    never auto-applied (Crusoe and Fivetran each got two applications from different requisitions). Dates come from
    apply_events.jsonl (submits and marked_applied); ledger entries with no event fall back to the ledger's date."""
    from datetime import timedelta
    cutoff = (datetime.now() - timedelta(days=days)).isoformat()
    out = {}
    def add(company, title, ts, url, approx=False):
        nk = _make_norm_job_key(company or "", title or "")
        ts = str(ts or "")[:26]
        if nk and ts >= cutoff and (nk not in out or ts > out[nk][0]):
            out[nk] = (ts, url or "", approx)
    seen = set()
    try:
        import sys as _sys
        _aa = os.path.join(BASE_DIR, "auto_applier")
        if _aa not in _sys.path:
            _sys.path.insert(0, _aa)
        import apply_events
        with open(apply_events.PATH, "r", encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except Exception:
                    continue
                if e.get("status") == "submitted" or e.get("kind") == "marked_applied":
                    add(e.get("company"), e.get("title"), e.get("ts"), e.get("url"))
                    seen.add(_make_norm_job_key(e.get("company") or "", e.get("title") or ""))
    except Exception:
        pass
    try:
        for e in (_read_ledger_unlocked().get("by_norm_key") or {}).values():
            if str(e.get("status") or "").upper() == "APPLIED":
                nk = _make_norm_job_key(e.get("company") or "", e.get("title") or "")
                if nk not in seen:  # ledger stamps are UTC: compare as naive local
                    # applied_at when recorded; else the last-touch time, which is NOT the application date (approx):
                    # still held (the safe side) but shown as "date not recorded"
                    stamp, approx = (e.get("applied_at"), False) if e.get("applied_at") else (e.get("updated_at"), True)
                    try:
                        ts = datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).astimezone().replace(tzinfo=None).isoformat()
                    except Exception:
                        continue
                    add(e.get("company"), e.get("title"), ts, e.get("url"), approx)
    except Exception:
        pass
    return out


def same_title_hold(job: dict, recent: dict = None) -> str:
    """Date (YYYY-MM-DD) of the earlier application that holds this job ("date not recorded" for old ledger entries
    with no event), or "" when it may be auto-applied."""
    if (job.get("status") or "") == "APPLIED":
        return ""
    recent = recent_title_applications() if recent is None else recent
    hit = recent.get(_make_norm_job_key(job.get("company") or "", job.get("title") or ""))
    if not hit:
        return ""
    mine = {(job.get("url") or "").split("#")[0], (job.get("original_url") or "").split("#")[0]} - {""}
    if hit[1] and hit[1].split("#")[0] in mine:  # the same posting (its own application is the hit)
        return ""
    return "date not recorded" if (len(hit) > 2 and hit[2]) else hit[0][:10]


def get_recent_blocked_map() -> dict:
    """Read-only summary of recent non-submitted (validation_blocked/staged_ready/error) attempts from run_history.json."""
    summary = {}
    if not os.path.exists(RUN_HISTORY_JSON_PATH):
        return summary
    try:
        with open(RUN_HISTORY_JSON_PATH, "r", encoding="utf-8") as f:
            runs = json.load(f)
    except Exception:
        return summary
    for r in runs:
        st = (r.get("status") or "").strip()
        u = r.get("original_url") or r.get("url") or ""
        comp = r.get("company") or ""
        tit = r.get("job_title") or ""
        keys = _url_keys_for_job(u)
        nk = _make_norm_job_key(comp, tit)
        if nk:
            keys.append(nk)
        if st in ("submitted", "already_applied"):
            for k in keys:
                summary.pop(k, None)
        elif st in ("validation_blocked", "staged_ready", "error", "auth_failed", "rate_limited", "custom_auth_wall"):
            err = (r.get("error_summary") or (r.get("errors") or [""])[0] or st)[:160]
            for k in keys:
                prev = summary.get(k)
                cnt = (prev["count"] + 1) if prev else 1
                summary[k] = {"status": st, "count": cnt, "last_error": err}
    return summary


def sync_persistent_applied_ledger() -> dict:
    """
    Reconciles auto_applier/applied_jobs_ledger.json with:
    1. auto_applier/logs/run_history.json (all submitted, already_applied, closed_or_expired, rate_limited, skipped_cover_letter_required runs)
    2. auto_applier/workday_accounts.json (all 52+ historical applied_job_urls)
    3. Current career_radar_v4.db rows where status IN ('APPLIED', 'HIDDEN') or resume_catered = 1
    And immediately updates career_radar_v4.db so any matching job is permanently marked APPLIED / HIDDEN!
    """
    ledger = load_applied_ledger()
    now_iso = datetime.now(timezone.utc).isoformat()

    # 1. Backfill from run_history.json
    if os.path.exists(RUN_HISTORY_JSON_PATH):
        try:
            with open(RUN_HISTORY_JSON_PATH, "r", encoding="utf-8") as f:
                runs = json.load(f)
            for r in runs:
                comp = (r.get("company") or "").strip()
                tit = (r.get("job_title") or "").strip()
                u_orig = _clean_url_for_ledger(r.get("original_url") or "")
                u_fin = _clean_url_for_ledger(r.get("final_url") or "")
                st = r.get("status") or ""
                ts = r.get("timestamp") or now_iso
                nk = _make_norm_job_key(comp, tit)
                if st in ("submitted", "already_applied"):
                    if nk:
                        ledger["by_norm_key"][nk] = {
                            "company": comp,
                            "title": tit,
                            "url": u_orig or u_fin,
                            "status": "APPLIED",
                            "resume_catered": 1,
                            "reason": st,
                            "updated_at": ts,
                            "applied_at": ledger["by_norm_key"].get(nk, {}).get("applied_at") or ts,
                        }
                    for u in _url_keys_for_job(u_orig, u_fin):
                        if u:
                            ledger["by_url"][u] = "APPLIED"
                elif st in ("closed_or_expired", "skipped_cover_letter_required"):
                    if nk and ledger["by_norm_key"].get(nk, {}).get("status") != "APPLIED":
                        ledger["by_norm_key"][nk] = {
                            "company": comp,
                            "title": tit,
                            "url": u_orig or u_fin,
                            "status": "HIDDEN",
                            "resume_catered": 1 if r.get("resume_pdf") else 0,
                            "reason": st,
                            "updated_at": ts,
                        }
                    for u_cand in _url_keys_for_job(u_orig, u_fin):
                        if u_cand and ledger["by_url"].get(u_cand) != "APPLIED":
                            ledger["by_url"][u_cand] = "HIDDEN"
        except Exception:
            pass

    # 2. Backfill from workday_accounts.json
    if os.path.exists(WORKDAY_ACCOUNTS_JSON_PATH):
        try:
            with open(WORKDAY_ACCOUNTS_JSON_PATH, "r", encoding="utf-8") as f:
                wd = json.load(f)
            for host, info in (wd.get("tenants_by_host") or {}).items():
                if isinstance(info, dict):
                    for u in info.get("applied_job_urls") or []:
                        uc = _clean_url_for_ledger(u)
                        if uc:
                            ledger["by_url"][uc] = "APPLIED"
                            ubase = re.sub(r"/apply(?:/.*)?$", "", uc)
                            if ubase:
                                ledger["by_url"][ubase] = "APPLIED"
                            wreq = _extract_workday_req_key(uc)
                            if wreq:
                                ledger["by_url"][wreq] = "APPLIED"
            for k, info in wd.items():
                if k != "tenants_by_host" and isinstance(info, dict):
                    for u in info.get("applied_job_urls") or []:
                        uc = _clean_url_for_ledger(u)
                        if uc:
                            ledger["by_url"][uc] = "APPLIED"
                            ubase = re.sub(r"/apply(?:/.*)?$", "", uc)
                            if ubase:
                                ledger["by_url"][ubase] = "APPLIED"
                            wreq = _extract_workday_req_key(uc)
                            if wreq:
                                ledger["by_url"][wreq] = "APPLIED"
        except Exception:
            pass

    # 3. Sync with career_radar_v4.db (both directions: DB -> Ledger and Ledger -> DB)
    if os.path.exists(DB_PATH):
        try:
            with _connect_db() as conn:
                cur_cols = {r[1] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
                if "original_url" not in cur_cols:
                    conn.execute("ALTER TABLE jobs ADD COLUMN original_url TEXT")
                rows = conn.execute("SELECT dedup_key, company, title, url, status, coalesce(resume_catered, 0), coalesce(original_url, '') FROM jobs").fetchall()
                for dk, comp, tit, url, st, cat, orig_url in rows:
                    nk = _make_norm_job_key(comp or "", tit or "")
                    uc = _clean_url_for_ledger(url or "")
                    u_orig_c = _clean_url_for_ledger(orig_url or "")
                    wreq = _extract_workday_req_key(uc) or _extract_workday_req_key(u_orig_c)
                    if st in ("APPLIED", "HIDDEN") or cat == 1:
                        existing = ledger["by_norm_key"].get(nk, {})
                        conflicts_existing_applied = (
                            existing.get("status") == "APPLIED"
                            and st != "APPLIED"
                            and _norm_key_conflicts_on_req(uc or u_orig_c, existing.get("url") or existing.get("original_url") or "")
                        )
                        if not conflicts_existing_applied:
                            final_st = "APPLIED" if (st == "APPLIED" or existing.get("status") == "APPLIED") else (
                                "HIDDEN" if (st == "HIDDEN" or existing.get("status") == "HIDDEN") else existing.get("status", st)
                            )
                            if nk and final_st in ("APPLIED", "HIDDEN"):
                                ledger["by_norm_key"][nk] = {
                                    "company": comp,
                                    "title": tit,
                                    "url": uc,
                                    "original_url": u_orig_c or existing.get("original_url", ""),
                                    "status": final_st,
                                    "resume_catered": 1 if (cat or existing.get("resume_catered") or final_st == "APPLIED") else 0,
                                    "updated_at": now_iso,
                                    "applied_at": existing.get("applied_at") or (now_iso if final_st == "APPLIED" and existing.get("status") != "APPLIED" else ""),
                                }
                            url_write_st = final_st
                        else:
                            # Distinct req with same company+title: never overwrite existing APPLIED norm_key or promote this req's URL to APPLIED
                            url_write_st = st
                        for candidate_u in _url_keys_for_job(uc, u_orig_c):
                            if candidate_u and url_write_st in ("APPLIED", "HIDDEN") and ledger["by_url"].get(candidate_u) != "APPLIED":
                                ledger["by_url"][candidate_u] = url_write_st

                # Now apply Ledger -> DB so any reset/re-scraped jobs in DB are immediately marked APPLIED / HIDDEN
                for dk, comp, tit, url, st, cat, orig_url in rows:
                    nk = _make_norm_job_key(comp or "", tit or "")
                    uc = _clean_url_for_ledger(url or "")
                    u_orig_c = _clean_url_for_ledger(orig_url or "")
                    cand_keys = _url_keys_for_job(uc, u_orig_c)
                    led_entry = ledger["by_norm_key"].get(nk)
                    if led_entry and _norm_key_conflicts_on_req(uc or u_orig_c, led_entry.get("url") or led_entry.get("original_url") or ""):
                        led_entry = None
                    url_statuses = {ledger["by_url"].get(k) for k in cand_keys if k}
                    url_st = "APPLIED" if "APPLIED" in url_statuses else ("HIDDEN" if "HIDDEN" in url_statuses else None)
                    target_st = None
                    if (led_entry and led_entry.get("status") == "APPLIED") or url_st == "APPLIED":
                        target_st = "APPLIED"
                    elif (led_entry and led_entry.get("status") == "HIDDEN") or url_st == "HIDDEN":
                        if st != "APPLIED":
                            target_st = "HIDDEN"
                    target_cat = 1 if (cat == 1 or target_st == "APPLIED" or (led_entry and led_entry.get("resume_catered"))) else 0
                    if (target_st and target_st != st) or (target_cat != cat):
                        conn.execute(
                            "UPDATE jobs SET status = ?, resume_catered = ? WHERE dedup_key = ?",
                            (target_st or st, target_cat, dk)
                        )
                        if target_st == "APPLIED" and nk and nk not in ledger["by_norm_key"]:
                            ledger["by_norm_key"][nk] = {
                                "company": comp,
                                "title": tit,
                                "url": uc,
                                "original_url": u_orig_c,
                                "status": "APPLIED",
                                "resume_catered": 1,
                                "reason": "ats_req_id_match",
                                "updated_at": now_iso,
                                "applied_at": now_iso,
                            }

                # Deduplicate cross-hub rows that share the same URL or (company, normalized_title) without merging distinct ATS Req IDs!
                # Priority: APPLIED > HIDDEN > SAVED > NEW, while preserving upgraded direct/unwrapped URLs and ATS labels.
                st_rank = {"APPLIED": 4, "HIDDEN": 3, "SAVED": 2, "NEW": 1}
                for pass_mode in ("by_url", "by_norm_key"):
                    all_rows = conn.execute(
                        "SELECT dedup_key, company, title, url, status, coalesce(resume_catered, 0), ats, coalesce(original_url, ''), coalesce(description, '') FROM jobs"
                    ).fetchall()
                    groups = {}
                    for r_tup in all_rows:
                        dk, comp, tit, url, st, cat, ats, orig_u, desc = r_tup
                        uc = _canonicalize_url_for_dedup(url or "")
                        nk = _make_norm_job_key(comp or "", tit or "")
                        # The ATS id from either link (Greenhouse ids normalized); LinkedIn/Indeed ids only as a fallback
                        ats_key = _primary_ats_key(url or "", orig_u or "")
                        agg_key = _ats_id(_extract_ats_job_key(url or "") or _extract_ats_job_key(orig_u or ""))
                        if pass_mode == "by_url":
                            g_key = ats_key or agg_key or uc or dk
                        else:
                            # Preserve distinct ATS Req IDs (and distinct LinkedIn/Indeed ids) that share company + title
                            any_key = ats_key or agg_key
                            g_key = f"{nk}||{any_key}" if (nk and any_key) else (nk or uc or dk)
                        groups.setdefault(g_key, []).append(r_tup)
                    if pass_mode == "by_norm_key":
                        # When a title has exactly one direct-ATS group, its LinkedIn/Indeed/keyless copies join it
                        # (an aggregator copy of that job). Never merge two aggregator ids with each other.
                        nks = {k.split("||")[0] for k in groups}
                        for base in nks:
                            ats_groups = [k for k in groups if k.startswith(base + "||") and not k.split("||", 1)[1].startswith(("li::", "indeed::"))]
                            if len(ats_groups) != 1:
                                continue
                            agg_groups = [k for k in groups if k == base or (k.startswith(base + "||") and k.split("||", 1)[1].startswith(("li::", "indeed::")))]
                            for k in agg_groups:
                                groups[ats_groups[0]].extend(groups.pop(k))

                    for g_key, grp in groups.items():
                        if len(grp) > 1:
                            # Sort for winner row by: direct/unwrapped ATS first, then status rank, then resume_catered
                            def _row_prio(item):
                                a_str = (item[6] or "").lower()
                                is_unwrapped_or_direct = 2 if ("easy apply" in a_str or (item[7] and item[7] != item[3])) else (1 if _is_direct_ats(item[6] or "") else 0)
                                return (st_rank.get(item[4], 0), is_unwrapped_or_direct, item[5], len(item[8] or ""))

                            grp_sorted = sorted(grp, key=_row_prio, reverse=True)
                            winner = grp_sorted[0]
                            winner_dk = winner[0]
                            best_st = max((x[4] for x in grp), key=lambda s: st_rank.get(s, 0))
                            best_cat = 1 if (best_st == "APPLIED" or any(x[5] == 1 for x in grp)) else 0

                            # Ensure winner inherits any unwrapped/direct URL & ATS from a sibling if winner had an aggregator ATS
                            best_url = winner[3]
                            best_ats = winner[6]
                            best_orig_url = winner[7]
                            best_desc = winner[8]
                            for sib in grp:
                                sib_a = (sib[6] or "").lower()
                                if ("easy apply" in sib_a or _is_direct_ats(sib[6] or "")) and not ("easy apply" in (best_ats or "").lower() or _is_direct_ats(best_ats or "")):
                                    best_url = sib[3]
                                    best_ats = sib[6]
                                    best_orig_url = sib[7] or best_orig_url
                                if len(sib[8] or "") > len(best_desc or ""):
                                    best_desc = sib[8]

                            for loser in grp_sorted[1:]:
                                conn.execute("DELETE FROM jobs WHERE dedup_key = ?", (loser[0],))
                            conn.execute(
                                "UPDATE jobs SET status = ?, resume_catered = ?, url = ?, ats = ?, original_url = ?, description = ? WHERE dedup_key = ?",
                                (best_st, best_cat, best_url, best_ats, best_orig_url, best_desc, winner_dk)
                            )
                conn.commit()
        except Exception:
            pass

    save_applied_ledger(ledger)
    return ledger

def init_db():
    with _connect_db() as conn:
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
        except Exception:
            pass
        conn.execute("""
            CREATE TABLE IF NOT EXISTS jobs (
                dedup_key TEXT PRIMARY KEY,
                profile_id TEXT,
                profile_name TEXT,
                company TEXT,
                sub_brand TEXT,
                tier TEXT,
                title TEXT,
                role_track TEXT,
                seniority TEXT,
                work_mode TEXT,
                location TEXT,
                salary_min INTEGER,
                salary_max INTEGER,
                salary_display TEXT,
                fit_score INTEGER,
                matched_skills TEXT,
                url TEXT,
                ats TEXT,
                status TEXT DEFAULT 'NEW',
                first_seen TEXT,
                posted_at TEXT,
                posted_display TEXT,
                has_exact_time INTEGER DEFAULT 0,
                description TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS app_state (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)
        
        # Schema migration check for existing tables
        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(jobs)")
        existing_cols = {row[1] for row in cursor.fetchall()}
        if "posted_at" not in existing_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN posted_at TEXT")
        if "posted_display" not in existing_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN posted_display TEXT")
        if "has_exact_time" not in existing_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN has_exact_time INTEGER DEFAULT 0")
        if "description" not in existing_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN description TEXT")
        if "resume_catered" not in existing_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN resume_catered INTEGER DEFAULT 0")
        if "resume_catered_at" not in existing_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN resume_catered_at TEXT")
        if "original_url" not in existing_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN original_url TEXT")
        if "fit_detail" not in existing_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN fit_detail TEXT")

        # Purge any Glassdoor entries as requested
        conn.execute("DELETE FROM jobs WHERE ats LIKE '%glassdoor%' OR ats LIKE '%Glassdoor%' OR company LIKE '%Glassdoor%'")
        # Consolidate existing duplicate rows and migrate dedup_keys
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM jobs")
        col_names = [c[0] for c in cursor.description]
        rows = cursor.fetchall()
        groups = {}
        for r in rows:
            d = dict(zip(col_names, r))
            norm_t = _normalize_title_for_dedup(d.get("title", ""))
            key = hashlib.sha256(f"{d.get('profile_id', '')}_{d.get('company', '')}_{norm_t}".lower().encode()).hexdigest()[:24]
            groups.setdefault(key, []).append(d)

        for new_key, grp in groups.items():
            if len(grp) > 1:
                is_applied = any(item.get("status") == "APPLIED" for item in grp)
                is_saved = any(item.get("status") == "SAVED" for item in grp)
                is_catered = 1 if any(item.get("resume_catered") == 1 for item in grp) else 0

                def prio(item):
                    direct = 1 if _is_direct_ats(item.get("ats", "")) else 0
                    ts = item.get("posted_at") or item.get("first_seen") or ""
                    return (direct, ts)

                sorted_grp = sorted(grp, key=prio, reverse=True)
                winner = sorted_grp[0]
                final_status = "APPLIED" if is_applied else ("SAVED" if is_saved else winner.get("status", "NEW"))

                upgraded_url = winner.get("url")
                upgraded_ats = winner.get("ats")
                upgraded_desc = winner.get("description", "")
                if not _is_direct_ats(winner.get("ats", "")):
                    for other in sorted_grp[1:]:
                        if _is_direct_ats(other.get("ats", "")):
                            upgraded_url = other.get("url")
                            upgraded_ats = other.get("ats")
                            if len(other.get("description") or "") > len(upgraded_desc or ""):
                                upgraded_desc = other.get("description")
                            break

                for other in sorted_grp[1:]:
                    conn.execute("DELETE FROM jobs WHERE dedup_key = ?", (other["dedup_key"],))

                conn.execute("""
                    UPDATE jobs SET status = ?, resume_catered = ?, url = ?, ats = ?, description = ?
                    WHERE dedup_key = ?
                """, (final_status, is_catered, upgraded_url, upgraded_ats, upgraded_desc, winner["dedup_key"]))

        # Ensure all rows use the normalized dedup_key
        rows_now = conn.execute("SELECT dedup_key, profile_id, company, title FROM jobs").fetchall()
        for r in rows_now:
            dk, pid, comp, tit = r[0], r[1], r[2], r[3]
            norm_t = _normalize_title_for_dedup(tit or "")
            new_k = hashlib.sha256(f"{pid or ''}_{comp or ''}_{norm_t}".lower().encode()).hexdigest()[:24]
            if dk != new_k:
                conn.execute("UPDATE jobs SET dedup_key = ? WHERE dedup_key = ?", (new_k, dk))

        # Ensure any records with null or 'Recently' posted_display are properly computed
        rows = conn.execute("SELECT dedup_key, coalesce(posted_at, first_seen) FROM jobs WHERE posted_display IS NULL OR posted_display = 'Recently'").fetchall()
        for k, pat in rows:
            if pat:
                from evaluator import parse_posted_date
                iso, disp, has_time = parse_posted_date(pat)
                conn.execute("UPDATE jobs SET posted_at = ?, posted_display = ?, has_exact_time = ? WHERE dedup_key = ?", (iso, disp, 1 if has_time else 0, k))
    sync_persistent_applied_ledger()

def rescore_fit(force: bool = False, only_missing: bool = False) -> int:
    """Recomputes fit_score / matched_skills / fit_detail from each job's stored description.
    Runs once per fit_requirements.SCORING_VERSION (and for rows scored before fit_detail existed). Returns rows updated."""
    from evaluator import score_fit
    from fit_requirements import SCORING_VERSION
    kb_text = get_config().get("knowledge_bank_text", "")
    with _connect_db() as conn:
        row = conn.execute("SELECT value FROM app_state WHERE key = 'fit_scoring_version'").fetchone()
        stale = force or not row or row[0] != SCORING_VERSION
        if not stale and not only_missing:
            return 0
        where = "" if stale else " WHERE fit_detail IS NULL OR fit_detail = ''"
        rows = conn.execute(f"SELECT dedup_key, title, description, role_track, tier FROM jobs{where}").fetchall()
        for key, title, desc, track, tier in rows:
            score, matched, detail = score_fit(title or "", desc or "", track or "", tier or "", kb_text)
            conn.execute("UPDATE jobs SET fit_score = ?, matched_skills = ?, fit_detail = ? WHERE dedup_key = ?",
                         (score, ", ".join(matched), json.dumps(detail, ensure_ascii=False), key))
        conn.execute("INSERT OR REPLACE INTO app_state (key, value) VALUES ('fit_scoring_version', ?)", (SCORING_VERSION,))
        return len(rows)


def get_config() -> dict:
    with _connect_db() as conn:
        row = conn.execute("SELECT value FROM app_state WHERE key = 'config'").fetchone()
        if row:
            saved = json.loads(row[0])
            merged = {**DEFAULT_CONFIG, **saved}
            removed = saved.get("removed_defaults") or {}
            existing_pids = {p["id"] for p in merged.get("profiles", [])}
            for def_p in DEFAULT_CONFIG.get("profiles", []):
                if def_p["id"] not in existing_pids and def_p["id"] not in removed.get("profiles", []):
                    merged.setdefault("profiles", []).append(def_p)

            # Auto-merge any missing role_keywords and exclude_keywords
            saved_role_kws = list(merged.get("role_keywords", []))
            changed = False
            for rk in DEFAULT_CONFIG.get("role_keywords", []):
                if rk not in saved_role_kws and rk not in removed.get("role_keywords", []):
                    saved_role_kws.append(rk)
                    changed = True
            merged["role_keywords"] = saved_role_kws

            saved_ex_kws = list(merged.get("exclude_keywords", []))
            for ek in DEFAULT_CONFIG.get("exclude_keywords", []):
                if ek not in saved_ex_kws and ek not in removed.get("exclude_keywords", []):
                    saved_ex_kws.append(ek)
                    changed = True
            merged["exclude_keywords"] = saved_ex_kws

            if changed:
                conn.execute("INSERT OR REPLACE INTO app_state (key, value) VALUES ('config', ?)", (json.dumps(merged),))
            return merged
        save_config(DEFAULT_CONFIG)
        return DEFAULT_CONFIG

def _track_removed_defaults(cfg: dict) -> dict:
    """Records default keywords/profiles the user deleted, so get_config() doesn't silently re-add them."""
    cfg = dict(cfg)
    removed = {k: set(v) for k, v in (cfg.get("removed_defaults") or {}).items()}
    for key in ("role_keywords", "exclude_keywords"):
        if key in cfg:
            present = set(cfg.get(key) or [])
            gone = removed.setdefault(key, set())
            for d in DEFAULT_CONFIG.get(key, []):
                (gone.discard if d in present else gone.add)(d)
    if "profiles" in cfg:
        present_ids = {p.get("id") for p in cfg.get("profiles") or []}
        gone = removed.setdefault("profiles", set())
        for d in DEFAULT_CONFIG.get("profiles", []):
            (gone.discard if d["id"] in present_ids else gone.add)(d["id"])
    cfg["removed_defaults"] = {k: sorted(v) for k, v in removed.items()}
    return cfg


def save_config(cfg: dict):
    cfg = _track_removed_defaults(cfg)
    with _connect_db() as conn:
        conn.execute("INSERT OR REPLACE INTO app_state (key, value) VALUES ('config', ?)", (json.dumps(cfg),))

def save_meta(meta: dict):
    with _connect_db() as conn:
        conn.execute("INSERT OR REPLACE INTO app_state (key, value) VALUES ('last_meta', ?)", (json.dumps(meta),))

def get_meta() -> dict:
    with _connect_db() as conn:
        row = conn.execute("SELECT value FROM app_state WHERE key = 'last_meta'").fetchone()
        return json.loads(row[0]) if row else {}

def _normalize_title_for_dedup(title: str) -> str:
    if not title:
        return ""
    t = title.lower()
    t = re.sub(r'[\(\[\{].*?[\)\]\}]', ' ', t)
    t = re.sub(r'\bsr\.?\b', 'senior', t)
    t = re.sub(r'\bmgr\.?\b', 'manager', t)
    t = re.sub(r'\bdir\.?\b', 'director', t)
    t = re.sub(r'\bvp\.?\b', 'vice president', t)
    t = re.sub(r'\bops\.?\b', 'operations', t)
    t = re.sub(r'\bprog\.?\b', 'program', t)
    t = re.sub(r'\btech\.?\b', 'technical', t)
    t = re.sub(r'[^a-z0-9\s]', ' ', t)
    return ' '.join(t.split())

def _is_direct_ats(ats: str) -> bool:
    if not ats:
        return False
    a = ats.lower()
    return not any(agg in a for agg in ("linkedin", "indeed", "glassdoor", "ziprecruiter", "jobspy"))

def upsert_jobs(jobs: list) -> int:
    new_count = 0
    now_iso = datetime.now(timezone.utc).isoformat()
    ledger = sync_persistent_applied_ledger()
    with _connect_db() as conn:
        for j in jobs:
            comp_str = j.get("company") or ""
            tit_str = j.get("title") or ""
            url_str = j.get("url") or ""
            norm_title = _normalize_title_for_dedup(tit_str)
            raw_id = f"{j.get('profile_id')}_{comp_str}_{norm_title}".lower()
            dedup_key = hashlib.sha256(raw_id.encode()).hexdigest()[:24]

            # Check persistent applied_jobs_ledger.json so previously applied or hidden roles NEVER re-appear as 'NEW'!
            nk = _make_norm_job_key(comp_str, tit_str)
            uc = _clean_url_for_ledger(url_str)
            u_orig_c = _clean_url_for_ledger(j.get("original_url") or "")
            cand_keys = _url_keys_for_job(uc, u_orig_c)
            led_entry = ledger["by_norm_key"].get(nk)
            if led_entry and _norm_key_conflicts_on_req(uc or u_orig_c, led_entry.get("url") or led_entry.get("original_url") or ""):
                led_entry = None
            url_statuses = {ledger["by_url"].get(k) for k in cand_keys if k}
            url_st = "APPLIED" if "APPLIED" in url_statuses else ("HIDDEN" if "HIDDEN" in url_statuses else None)
            initial_status = "NEW"
            initial_catered = 0
            if (led_entry and led_entry.get("status") == "APPLIED") or url_st == "APPLIED":
                initial_status = "APPLIED"
                initial_catered = 1
            elif (led_entry and led_entry.get("status") == "HIDDEN") or url_st == "HIDDEN":
                initial_status = "HIDDEN"
                initial_catered = 1 if (led_entry and led_entry.get("resume_catered")) else 0

            existing = conn.execute(
                "SELECT ats, url, description, salary_min, salary_max, salary_display, status, coalesce(original_url, '') FROM jobs WHERE dedup_key = ?",
                (dedup_key,)
            ).fetchone()
            if not existing:
                conn.execute("""
                    INSERT INTO jobs (
                        dedup_key, profile_id, profile_name, company, sub_brand, tier, title,
                        role_track, seniority, work_mode, location, salary_min, salary_max,
                        salary_display, fit_score, matched_skills, url, ats, status, first_seen,
                        posted_at, posted_display, has_exact_time, description, resume_catered, original_url, fit_detail
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    dedup_key, j.get("profile_id"), j.get("profile_name"), comp_str,
                    j.get("sub_brand", ""), j.get("tier"), tit_str, j.get("role_track"),
                    j.get("seniority"), j.get("work_mode"), j.get("location"), j.get("salary_min", 0),
                    j.get("salary_max", 0), j.get("salary_display"), j.get("fit_score", 50),
                    j.get("matched_skills", ""), url_str, j.get("ats"), initial_status, now_iso,
                    j.get("posted_at", now_iso), j.get("posted_display", f"Today, {datetime.now().strftime('%I:%M %p').lstrip('0')}"),
                    1 if j.get("has_exact_time") else 0, j.get("description", ""), initial_catered,
                    j.get("original_url") or url_str, j.get("fit_detail")
                ))
                if initial_status == "NEW":
                    new_count += 1
            else:
                old_ats = existing[0] or ""
                old_orig_url = existing[7] or ""
                # Upgrade to direct ATS if old record was from an aggregator (LinkedIn/Indeed/JobSpy),
                # and never downgrade an already-unwrapped URL back to its original wrapper URL!
                already_unwrapped = bool(old_orig_url and _clean_url_for_ledger(old_orig_url) == uc) or ("easy apply" in old_ats.lower())
                should_upgrade_ats = (not already_unwrapped) and (not _is_direct_ats(old_ats)) and _is_direct_ats(j.get("ats", ""))

                up_url = j.get("url") if should_upgrade_ats and j.get("url") else None
                up_ats = j.get("ats") if should_upgrade_ats and j.get("ats") else None

                # Check salary upgrade if existing has 0 and incoming has salary
                old_sal_min, old_sal_max = existing[3] or 0, existing[4] or 0
                new_sal_min, new_sal_max = j.get("salary_min", 0), j.get("salary_max", 0)
                should_upgrade_salary = (old_sal_min == 0 and old_sal_max == 0) and (new_sal_min > 0 or new_sal_max > 0)

                conn.execute("""
                    UPDATE jobs SET posted_at = coalesce(?, posted_at),
                                    posted_display = coalesce(?, posted_display),
                                    has_exact_time = coalesce(?, has_exact_time),
                                    description = case when length(description) < 10 or (? and length(?) > length(description)) then ? else description end,
                                    url = coalesce(?, url),
                                    ats = coalesce(?, ats),
                                    salary_min = case when ? then ? else salary_min end,
                                    salary_max = case when ? then ? else salary_max end,
                                    salary_display = case when ? then ? else salary_display end,
                                    status = case when ? in ('APPLIED', 'HIDDEN') then ? else status end,
                                    resume_catered = case when ? = 1 then 1 else resume_catered end
                    WHERE dedup_key = ?
                """, (
                    j.get("posted_at"), j.get("posted_display"), 1 if j.get("has_exact_time") else 0,
                    should_upgrade_ats, j.get("description", ""), j.get("description", ""),
                    up_url, up_ats,
                    should_upgrade_salary, new_sal_min,
                    should_upgrade_salary, new_sal_max,
                    should_upgrade_salary, j.get("salary_display"),
                    initial_status, initial_status,
                    initial_catered,
                    dedup_key
                ))
        conn.commit()
    sync_persistent_applied_ledger()
    return new_count

def list_jobs() -> list:
    from evaluator import parse_posted_date
    # Strictly read-only: never write applied_jobs_ledger.json on GET /api/state polls!
    blocked_map = get_recent_blocked_map()
    recent_titles = recent_title_applications()
    with _connect_db() as conn:
        conn.row_factory = sqlite3.Row
        # Order by posted_at DESC (most recent first) by default
        rows = conn.execute("SELECT * FROM jobs ORDER BY posted_at DESC, first_seen DESC").fetchall()
        jobs_list = []
        for r in rows:
            d = dict(r)
            if d.get("posted_at"):
                iso, dynamic_disp, has_time = parse_posted_date(d["posted_at"])
                d["posted_at"] = iso or d["posted_at"]  # local time, so mixed time-zone offsets sort correctly
                d["posted_display"] = dynamic_disp
                d["has_exact_time"] = 1 if has_time else 0
            # Attach read-only blocked attempt info for active/saved cards
            b_info = None
            if d.get("status") != "APPLIED":
                for k in _url_keys_for_job(d.get("url") or "", d.get("original_url") or ""):
                    if k in blocked_map:
                        b_info = blocked_map[k]
                        break
                if not b_info:
                    nk = _make_norm_job_key(d.get("company") or "", d.get("title") or "")
                    if nk and nk in blocked_map:
                        b_info = blocked_map[nk]
            d["blocked_count"] = b_info["count"] if b_info else 0
            d["last_attempt_status"] = b_info["status"] if b_info else ""
            d["last_attempt_error"] = b_info["last_error"] if b_info else ""
            d["same_title_hold"] = same_title_hold(d, recent_titles)
            jobs_list.append(d)
        jobs_list.sort(key=lambda d: d.get("posted_at") or "", reverse=True)
        return jobs_list

def get_job_status(dedup_key: str) -> str:
    with _connect_db() as conn:
        row = conn.execute("SELECT status FROM jobs WHERE dedup_key = ?", (dedup_key,)).fetchone()
    return row[0] if row else ""


def update_job_status(dedup_key: str, status: str):
    with _connect_db() as conn:
        cur_cols = {r[1] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
        if "original_url" not in cur_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN original_url TEXT")
        row = conn.execute("SELECT company, title, url, coalesce(resume_catered, 0), coalesce(original_url, ''), status FROM jobs WHERE dedup_key = ?", (dedup_key,)).fetchone()
        conn.execute("UPDATE jobs SET status = ? WHERE dedup_key = ?", (status, dedup_key))
        if row:
            target_nk = _make_norm_job_key(row[0] or "", row[1] or "")
            target_keys = set(_url_keys_for_job(row[2] or "", row[4] or ""))
            target_primary = row[2] or row[4] or ""
            all_rows = conn.execute("SELECT dedup_key, company, title, url, coalesce(original_url, '') FROM jobs").fetchall()
            for r_dk, r_comp, r_tit, r_url, r_orig in all_rows:
                if r_dk == dedup_key:
                    continue
                r_nk = _make_norm_job_key(r_comp or "", r_tit or "")
                r_keys = set(_url_keys_for_job(r_url or "", r_orig or ""))
                same_url_or_req = bool(target_keys and target_keys.intersection(r_keys))
                same_norm_no_conflict = bool(target_nk and r_nk == target_nk and not _norm_key_conflicts_on_req(target_primary, r_url or r_orig or ""))
                if same_url_or_req or same_norm_no_conflict:
                    # Starring or hiding a copy must not pull an already-APPLIED sibling back into the queue
                    conn.execute("UPDATE jobs SET status = ? WHERE dedup_key = ? AND (status != 'APPLIED' OR ? = 'NEW')",
                                 (status, r_dk, status))
        if row and status == "APPLIED" and row[5] != "APPLIED":
            try:
                import sys as _sys
                _aa = os.path.join(os.path.dirname(os.path.abspath(__file__)), "auto_applier")
                if _aa not in _sys.path:
                    _sys.path.insert(0, _aa)
                import apply_events  # same module object the applier uses (one log, one lock)
                apply_events.record("marked_applied", company=row[0], title=row[1], url=row[2] or row[4])
            except Exception:
                pass
        if row and status in ("APPLIED", "HIDDEN"):
            record_job_in_persistent_ledger(
                company=row[0] or "",
                title=row[1] or "",
                url=row[2] or "",
                status=status,
                resume_catered=1 if status == "APPLIED" else int(row[3] or 0),
                original_url=row[4] or "",
            )
        elif row and row[5] == "APPLIED" and status == "NEW":
            # User explicitly confirmed un-marking an APPLIED job -> keep ledger consistent
            remove_job_from_persistent_ledger(
                company=row[0] or "",
                title=row[1] or "",
                url=row[2] or "",
                original_url=row[4] or "",
            )


def mark_url_applied_in_db(company: str, title: str, url: str, reason: str = "submitted") -> int:
    """Records an applied job (e.g. from /api/auto-apply-by-url) in both applied_jobs_ledger.json and matching SQLite rows."""
    record_job_in_persistent_ledger(
        company=company or "",
        title=title or "",
        url=url or "",
        status="APPLIED",
        resume_catered=1,
        reason=reason,
    )
    updated = 0
    if not os.path.exists(DB_PATH):
        return updated
    target_keys = set(_url_keys_for_job(url or ""))
    target_nk = _make_norm_job_key(company or "", title or "")
    with _connect_db() as conn:
        rows = conn.execute("SELECT dedup_key, company, title, url, coalesce(original_url, ''), status FROM jobs").fetchall()
        for r_dk, r_comp, r_tit, r_url, r_orig, r_st in rows:
            if r_st == "APPLIED":
                continue
            r_keys = set(_url_keys_for_job(r_url or "", r_orig or ""))
            r_nk = _make_norm_job_key(r_comp or "", r_tit or "")
            same_url_or_req = bool(target_keys and target_keys.intersection(r_keys))
            same_norm_no_conflict = bool(target_nk and r_nk == target_nk and not _norm_key_conflicts_on_req(url or "", r_url or r_orig or ""))
            if same_url_or_req or same_norm_no_conflict:
                conn.execute("UPDATE jobs SET status = 'APPLIED', resume_catered = 1 WHERE dedup_key = ?", (r_dk,))
                updated += 1
        conn.commit()
    try:  # the dashboard path logs this in update_job_status; the Staged page path didn't (metrics undercounted)
        if reason != "submitted":
            raise StopIteration  # "already applied" finds are not new applications
        import sys as _sys
        _aa = os.path.join(os.path.dirname(os.path.abspath(__file__)), "auto_applier")
        if _aa not in _sys.path:
            _sys.path.insert(0, _aa)
        import apply_events
        apply_events.record("marked_applied", company=company, title=title, url=url)
    except Exception:
        pass
    return updated

def update_resume_catered(dedup_key: str):
    now_iso = datetime.now(timezone.utc).isoformat()
    with _connect_db() as conn:
        cur_cols = {r[1] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
        if "original_url" not in cur_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN original_url TEXT")
        conn.execute("UPDATE jobs SET resume_catered = 1, resume_catered_at = ? WHERE dedup_key = ?", (now_iso, dedup_key))
        row = conn.execute("SELECT company, title, url, status, coalesce(original_url, '') FROM jobs WHERE dedup_key = ?", (dedup_key,)).fetchone()
        if row and row[3] == "APPLIED":
            record_job_in_persistent_ledger(row[0] or "", row[1] or "", row[2] or "", "APPLIED", resume_catered=1, original_url=row[4] or "")

def clear_jobs_db(keep_saved: bool = True) -> dict:
    # Always persist all APPLIED and HIDDEN jobs to auto_applier/applied_jobs_ledger.json BEFORE clearing SQLite!
    sync_persistent_applied_ledger()
    with _connect_db() as conn:
        cursor = conn.cursor()
        if keep_saved:
            cursor.execute("DELETE FROM jobs WHERE (status NOT IN ('SAVED', 'APPLIED')) AND coalesce(resume_catered, 0) = 0")
        else:
            # Even on a full reset, preserve APPLIED rows (or let sync_persistent_applied_ledger restore them on next scan)
            cursor.execute("DELETE FROM jobs WHERE status != 'APPLIED'")
        deleted_count = cursor.rowcount
        conn.commit()
        remaining_count = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    try:
        with _connect_db(isolation_level=None) as vconn:
            vconn.execute("VACUUM")
    except Exception:
        pass
    return {"status": "ok", "deleted": deleted_count, "remaining": remaining_count}
