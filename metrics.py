"""Numbers for the Metrics page (/metrics). Read-only: nothing here writes a file.

Sources, and what each can and cannot say:
- auto_applier/applied_jobs_ledger.json: every job marked Applied (auto or by hand). No dates.
- auto_applier/logs/apply_events.jsonl: dated events: each auto-apply run, each job marked Applied (from 2026-12-05;
  older runs back-filled from run_history.json, which only keeps the last 200 runs).
- auto_applier/compiled_resumes/*.pdf: one tailored resume per role; the file date is when it was last built.
- auto_applier/logs/correspondence.json: replies found in the mailbox (see auto_applier/correspondence.py).
- career_radar_v4.db: the ATS of each job, for the by-ATS breakdown.
"""
import glob
import json
import os
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple

ROOT = os.path.dirname(os.path.abspath(__file__))
AA = os.path.join(ROOT, "auto_applier")
if AA not in sys.path:
    sys.path.insert(0, AA)

LEDGER_PATH = os.path.join(AA, "applied_jobs_ledger.json")
RESUME_DIR = os.path.join(AA, "compiled_resumes")
DB_PATH = os.path.join(ROOT, "career_radar_v4.db")
SUBMITTED = "submitted"


def _key(company: str, title: str) -> str:
    n = lambda s: re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()
    return f"{n(company)}::{n(title)}"


def _local_date(ts: str) -> Optional[date]:
    """Calendar day (local time) of an ISO timestamp, naive timestamps being local already."""
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except Exception:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone()
    return dt.date()


def _ats_family(label: str) -> str:
    low = (label or "").lower()
    for fam in ("greenhouse", "ashby", "lever", "workday", "smartrecruiters", "amazon", "linkedin", "indeed"):
        if fam in low:
            return {"smartrecruiters": "SmartRecruiters"}.get(fam, fam.capitalize())
    return "Other" if low else "Unknown"


def _ledger(path: str) -> List[Dict[str, Any]]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            led = json.load(f) or {}
    except Exception:
        return []
    return [e for e in (led.get("by_norm_key") or {}).values() if str(e.get("status") or "").upper() == "APPLIED"]


def _db_ats(db_path: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
        for company, title, ats in con.execute("SELECT company, title, ats FROM jobs"):
            out.setdefault(_key(company, title), ats or "")
        con.close()
    except Exception:
        pass
    return out


def _resume_days(resume_dir: str) -> List[date]:
    days = []
    for p in glob.glob(os.path.join(resume_dir, "*.pdf")):
        try:
            days.append(datetime.fromtimestamp(os.path.getmtime(p)).date())
        except OSError:
            continue
    return days


def _series(counter: Counter, days: List[date]) -> List[int]:
    return [int(counter.get(d, 0)) for d in days]


def compute(today: Optional[date] = None, window_days: int = 30, ledger_path: str = LEDGER_PATH,
            events: Optional[List[Dict[str, Any]]] = None, resume_dir: str = RESUME_DIR, db_path: str = DB_PATH,
            correspondence: Optional[Dict[str, Any]] = None,
            mail_messages: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    import apply_events
    today = today or date.today()
    evs = events if events is not None else apply_events.load()

    # de-duplicate events (back-fill + live hook can both hold a run)
    seen, runs, marks = set(), [], []
    for e in evs:
        sig = (e.get("kind"), str(e.get("ts"))[:19], _key(e.get("company"), e.get("title")))
        if sig in seen:
            continue
        seen.add(sig)
        (runs if e.get("kind") == "run" else marks if e.get("kind") == "marked_applied" else []).append(e)

    applied = _ledger(ledger_path)
    applied_keys = {_key(e.get("company"), e.get("title")) for e in applied}

    # first dated submission per application: an auto run that submitted, or the moment it was marked Applied
    first_auto: Dict[str, date] = {}
    for r in runs:
        d = _local_date(r.get("ts"))
        if d and r.get("status") == SUBMITTED and r.get("mode", "LIVE_SUBMIT") == "LIVE_SUBMIT":
            k = _key(r.get("company"), r.get("title"))
            first_auto[k] = min(d, first_auto.get(k, d))
    first_mark: Dict[str, date] = {}
    for m in marks:
        d = _local_date(m.get("ts"))
        if d:
            k = _key(m.get("company"), m.get("title"))
            first_mark[k] = min(d, first_mark.get(k, d))
    manual_dated = {k: d for k, d in first_mark.items() if k not in first_auto}

    auto_keys = set(first_auto)
    total_applied = len(applied_keys | auto_keys | set(manual_dated))
    undated = len(applied_keys - auto_keys - set(manual_dated))

    auto_by_day = Counter(first_auto.values())
    manual_by_day = Counter(manual_dated.values())
    resume_days = _resume_days(resume_dir)
    resumes_by_day = Counter(resume_days)

    def window_sum(counter: Counter, start: date, end: date) -> int:
        return sum(v for d, v in counter.items() if start <= d <= end)

    monday = today - timedelta(days=today.weekday())
    last_monday = monday - timedelta(days=7)
    dated_apps = auto_by_day + manual_by_day
    first_dated = min(dated_apps) if dated_apps else today
    # the chart starts when dated logging began: earlier days are unknown, not zero (at least 7 days shown)
    first_any = min([first_dated] + [d for d in resume_days if d <= today])
    start = max(today - timedelta(days=window_days - 1), min(first_any, today - timedelta(days=6)))
    days = [start + timedelta(days=i) for i in range((today - start).days + 1)]
    span = max(1, (today - first_dated).days + 1)
    last14 = window_sum(dated_apps, today - timedelta(days=13), today)
    active_days = sum(1 for d, v in dated_apps.items() if v)

    # by company and ATS (all applications on record)
    company_names: Dict[str, str] = {}
    for e in applied:
        company_names.setdefault(_key(e.get("company"), ""), e.get("company") or "")
    for r in runs:
        if r.get("status") == SUBMITTED:
            company_names.setdefault(_key(r.get("company"), ""), r.get("company") or "")
    by_company = Counter()
    for k in applied_keys | auto_keys | set(manual_dated):
        ck = k.split("::")[0] + "::"
        by_company[company_names.get(ck) or k.split("::")[0].title()] += 1
    db_ats = _db_ats(db_path)
    run_ats = {_key(r.get("company"), r.get("title")): r.get("ats") for r in runs if r.get("status") == SUBMITTED}
    by_ats = Counter(_ats_family(run_ats.get(k) or db_ats.get(k) or "") for k in applied_keys | auto_keys | set(manual_dated))

    live_runs = [r for r in runs if r.get("mode", "LIVE_SUBMIT") == "LIVE_SUBMIT"]
    outcomes = Counter(r.get("status") or "unknown" for r in live_runs)
    run_success = (outcomes.get(SUBMITTED, 0) / len(live_runs)) if live_runs else None
    # per job: a retry that later went through counts once, as a success
    job_runs: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in live_runs:
        job_runs[_key(r.get("company"), r.get("title"))].append(r)  # same key as the Applications total
    jobs_submitted = sum(1 for rs in job_runs.values() if any(x.get("status") == SUBMITTED for x in rs))
    job_success = (jobs_submitted / len(job_runs)) if job_runs else None
    run_ats_success: Dict[str, Dict[str, int]] = defaultdict(lambda: {"runs": 0, "submitted": 0})
    for rs in job_runs.values():
        fam = _ats_family(rs[-1].get("ats") or "")
        run_ats_success[fam]["runs"] += 1
        run_ats_success[fam]["submitted"] += int(any(x.get("status") == SUBMITTED for x in rs))

    if correspondence is None:
        try:
            import correspondence as corr
            correspondence = corr.summarize()
        except Exception as e:
            correspondence = {"error": str(e)}
        if mail_messages is None:
            try:
                store = corr.load_json(corr.STORE_PATH, {}) or {}
                mail_messages = list((store.get("messages") or {}).values())
            except Exception:
                mail_messages = None
    sc = correspondence.get("status_counts") or {}
    # cross-check: an auto-submit counts as confirmed when that company emailed on or after the submit day
    email_confirmed = None
    if mail_messages is not None:
        from correspondence import norm_company
        mail_days: Dict[str, List[str]] = defaultdict(list)
        for msg in mail_messages:
            if msg.get("category") in ("received", "rejected", "interview", "assessment", "offer", "action"):
                mail_days[norm_company(msg.get("company") or "")].append(str(msg.get("date") or "")[:10])
        email_confirmed = 0
        for rs in job_runs.values():
            sub = [x for x in rs if x.get("status") == SUBMITTED]
            if sub:
                day = str(sub[0].get("ts"))[:10]
                email_confirmed += int(any(d >= day for d in mail_days.get(norm_company(sub[0].get("company") or ""), [])))
    heard = correspondence.get("heard_back") or 0

    return {
        "generated": datetime.now().astimezone().isoformat(timespec="seconds"),
        "kpis": {
            "applications": total_applied,
            "auto_submitted": len(auto_keys),
            "manual": total_applied - len(auto_keys),
            "undated_applications": undated,
            "resumes_generated": len(resume_days),
            "avg_per_day_14d": round(last14 / 14, 1),
            "avg_per_active_day": round(sum(dated_apps.values()) / active_days, 1) if active_days else 0,
            "first_dated_day": first_dated.isoformat() if dated_apps else None,
            "this_week": window_sum(dated_apps, monday, today),
            "last_week": window_sum(dated_apps, last_monday, monday - timedelta(days=1)),
            "resumes_this_week": window_sum(resumes_by_day, monday, today),
            "resumes_last_week": window_sum(resumes_by_day, last_monday, monday - timedelta(days=1)),
            "auto_runs": len(live_runs),
            "run_success_rate": round(run_success, 3) if run_success is not None else None,
            "jobs_attempted": len(job_runs),
            "jobs_submitted": jobs_submitted,
            "job_success_rate": round(job_success, 3) if job_success is not None else None,
            "email_confirmed": email_confirmed,
            "heard_back": heard,
            "response_rate": round(heard / total_applied, 3) if total_applied else None,
            "interviews": correspondence.get("ever_interviewed") or 0,
            "rejections": sc.get("rejected", 0),
            "assessments": sc.get("assessment", 0),
            "offers": sc.get("offer", 0),
            "awaiting": sc.get("received", 0),
        },
        "daily": {"days": [d.isoformat() for d in days], "auto": _series(auto_by_day, days),
                  "manual": _series(manual_by_day, days), "resumes": _series(resumes_by_day, days)},
        "by_company": by_company.most_common(15),
        "companies_total": len(by_company),
        "by_ats": by_ats.most_common(),
        "run_outcomes": outcomes.most_common(),
        "run_success_by_ats": sorted(([k, v["submitted"], v["runs"]] for k, v in run_ats_success.items()), key=lambda x: -x[2]),
        "correspondence": correspondence,
        "notes": [
            "Applications = every job marked Applied (ledger) plus every auto-submitted run.",
            f"{undated} applications were recorded before dated logging began and have no date, so they count in totals but not in the daily chart.",
            "Resume dates are each PDF's last build; a rebuilt resume moves to its newest day.",
            "Auto-apply success counts each job once: a job that failed, was retried and then went through is a success. "
            "Per attempt (retries included) the rate is lower; the run-outcome chart shows every attempt.",
            "Confirmed by email = the company sent mail (receipt, rejection, interview, task) on or after the submit day. "
            "Some Workday sites send no receipt, so unconfirmed does not mean not submitted.",
            "Auto-run history before 2026-12-05 comes from run_history.json, which keeps only the last 200 runs.",
        ],
    }


if __name__ == "__main__":
    print(json.dumps(compute(), indent=1, default=str)[:4000])
