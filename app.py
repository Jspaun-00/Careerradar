import os
import threading
import time
import webbrowser
from datetime import datetime, timedelta
from contextlib import asynccontextmanager
from fastapi import FastAPI, Body
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from apscheduler.schedulers.asyncio import AsyncIOScheduler
import config_env
from database import init_db, get_config, save_config, upsert_jobs, list_jobs, update_job_status, save_meta, get_meta, update_resume_catered, clear_jobs_db
from scrapers import run_all_scrapers
from auto_applier import persona

scheduler = AsyncIOScheduler()
PORT = int(os.getenv("PORT", 8050))

def _reload_applier_modules():
    """Reload every filler module so edits go live on the next application (one list for every apply path)."""
    import importlib
    import sys
    applier_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "auto_applier")
    if applier_dir not in sys.path:
        sys.path.insert(0, applier_dir)
    for name in ("resume_bridge", "email_code_fetcher", "ollama_helper", "question_engine", "self_healer",
                 "recon_custom_portals", "universal_filler", "workday_filler", "eightfold_portal", "eightfold_filler",
                 "oracle_filler", "amazon_filler", "playwright_fillers"):
        importlib.reload(importlib.import_module(name))


async def execute_snapshot(trigger_source: str = "Scheduled 10:00 AM", profile_id: str = "ALL"):
    import asyncio
    import importlib
    import sys
    import database as _db_mod
    importlib.reload(_db_mod)
    start = time.time()
    stages = {}
    def _lap(name, t0):
        stages[name] = round(time.time() - t0, 1)
    cfg = _db_mod.get_config()
    t0 = time.time()
    jobs, health = await run_all_scrapers(cfg, profile_id)
    _lap("scrape", t0)
    # DB work runs in a thread so the dashboard keeps answering during a scan
    t0 = time.time()
    new_count = await asyncio.to_thread(_db_mod.upsert_jobs, jobs)
    _lap("save", t0)
    t0 = time.time()
    try:
        await asyncio.to_thread(_db_mod.rescore_fit, only_missing=True)
    except Exception as e:
        print(f"[fit] scoring new rows skipped: {e}")
    _lap("fit", t0)
    recon_summary = {}
    t0 = time.time()
    try:
        applier_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "auto_applier")
        if applier_dir not in sys.path:
            sys.path.insert(0, applier_dir)
        import recon_custom_portals
        importlib.reload(recon_custom_portals)
        from recon_custom_portals import recon_custom_portals_in_db
        recon_summary = await asyncio.to_thread(recon_custom_portals_in_db)
        await asyncio.to_thread(_db_mod.sync_persistent_applied_ledger)
    except Exception as e:
        print(f"[recon] link check / ledger sync failed: {e!r}")
    _lap("link_check", t0)
    meta = {
        "last_run": datetime.now().strftime("%Y-%m-%d %I:%M %p"),
        "trigger": trigger_source,
        "duration_sec": round(time.time() - start, 1),
        "new_count": new_count,
        "total_scanned": len(jobs),
        "health": health,
        "umbrella2_recon": {
            "umbrella1_unwrapped": recon_summary.get("umbrella1_unwrapped_count", 0),
            "umbrella2_qualified": recon_summary.get("umbrella2_qualified_count", 0),
            "total_gained": recon_summary.get("total_new_auto_applies_gained", 0),
            "probed_now": recon_summary.get("probed_now", 0),
            "from_cache": recon_summary.get("from_cache", 0),
        },
        "stage_sec": stages,
    }
    print(f"[scan] {trigger_source}: {meta['duration_sec']}s total, stages {stages}")
    save_meta(meta)
    try:
        import source_health
        await asyncio.to_thread(source_health.record, health)
    except Exception as e:
        print(f"[source health] skipped: {e}")

    # Check the mailbox for replies to applications (read-only, background, at most every hour)
    try:
        import correspondence
        correspondence.scan_if_stale(max_age_hours=1.0)
    except Exception:
        pass

    # Automatically pop open the user's browser on scheduled morning runs
    if "Scheduled" in trigger_source and cfg.get("auto_open_browser", True):
        webbrowser.open(f"http://127.0.0.1:{PORT}")
    return meta

def reschedule_daily_job():
    scheduler.remove_all_jobs()
    cfg = get_config()
    hh, mm = map(int, cfg.get("schedule_time", "10:00").split(":"))
    scheduler.add_job(
        _guarded_scan,
        "cron",
        hour=hh,
        minute=mm,
        kwargs={"trigger_source": "Scheduled Daily Run", "profile_id": "ALL"}
    )
    # Board discovery (discover_new_ats.py): checked hourly and shortly after startup; it only searches when a
    # weekly (SerpApi, past week) or monthly (Serper, full) run is due, so the check itself costs nothing.
    scheduler.add_job(
        _discovery_if_due,
        "interval",
        hours=1,
        next_run_time=datetime.now() + timedelta(minutes=3),
        id="board_discovery",
        replace_existing=True,
    )


async def _guarded_scan(trigger_source: str = "Scheduled Daily Run", profile_id: str = "ALL"):
    """Scheduled/startup scans share the manual scan's flag, so two scans never run at once."""
    if _SCAN["running"]:
        print(f"[scan] {trigger_source} skipped: a scan is already running")
        return
    _SCAN.update(running=True, profile_id=profile_id, started=time.time(), finished=None, error=None)
    await _run_scan_bg(profile_id, trigger_source)


async def _discovery_if_due():
    import asyncio
    import discover_new_ats
    res = await asyncio.to_thread(discover_new_ats.run_if_due)
    if res:
        print(f"[discovery] {res.get('mode')} run: {res.get('searches')} searches, {len(res.get('added') or [])} boards added")

@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    try:
        import database as _db_startup
        n = _db_startup.rescore_fit()  # once per fit-scoring rules version
        if n:
            print(f"[fit] re-scored {n} jobs against their requirements")
    except Exception as e:
        print(f"[fit] re-score skipped: {e}")
    reschedule_daily_job()
    scheduler.start()
    cfg = get_config()
    if cfg.get("scan_on_startup", False):
        import asyncio
        asyncio.create_task(_guarded_scan(trigger_source="Startup Auto-Scan", profile_id="ALL"))
    yield
    scheduler.shutdown()

app = FastAPI(lifespan=lifespan)
# Only answer requests addressed to this machine (blocks DNS-rebinding reads of local data).
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
app.mount("/static", StaticFiles(directory="static"), name="static")

# Serve ONLY the review dashboard and its screenshots from auto_applier/ (never vaults, profile, logs or browser profiles).
_APPLIER_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "auto_applier")
_SCREENSHOTS_DIR = os.path.join(_APPLIER_DIR, "staged_screenshots")
os.makedirs(_SCREENSHOTS_DIR, exist_ok=True)
app.mount("/auto-applier/staged_screenshots", StaticFiles(directory=_SCREENSHOTS_DIR), name="staged_screenshots")


@app.get("/auto-applier/staged_review_dashboard.html")
def serve_review_dashboard():
    # the old generated file only ever showed the last test batch; the live page replaced it
    return RedirectResponse("/staged")


@app.get("/staged")
def serve_staged():
    return FileResponse("static/staged.html")


_STAGED_OPEN = {"staged_ready"}
_STAGED_STUCK = {"validation_blocked", "submit_attempted", "skipped_cover_letter_required", "auth_failed", "error", "rate_limited",
                 "staged_captcha_gate", "needs_email_code", "custom_auth_wall", "lost_link_redirect"}


_WHY = {"validation_blocked": "Stopped on a required question it could not answer",
        "submit_attempted": "Pressed Submit, but no confirmation page appeared",
        "auth_failed": "Sign-in failed", "custom_auth_wall": "The site needs a sign-in or account first",
        "needs_sign_in": "Waiting for you to sign in", "needs_email_code": "Waiting on an emailed verification code",
        "rate_limited": "The site rate-limited the applier; try again later", "staged_captcha_gate": "A CAPTCHA appeared",
        "skipped_cover_letter_required": "The form requires a cover letter file",
        "lost_link_redirect": "The job link led away from the application",
        "application_limit_reached": "The employer's application limit was reached", "error": "The applier hit an error"}


def _why_stopped(r: dict) -> str:
    """One plain-English line on why a run stopped: Ollama's screenshot diagnosis when it wrote one, else the stop
    reason plus the first question it could not answer (or the first error)."""
    import re
    st = r.get("status") or ""
    if st == "staged_ready":
        return ""
    qs = [str(m.get("question") or "").split("\n")[0].strip() for m in r.get("missing_fields") or [] if isinstance(m, dict)]
    qs = [q for i, q in enumerate(qs) if q and q.lower() not in ("form field", "field", "required") and q not in qs[:i]][:2]
    summ = re.sub(r"\s+", " ", str(r.get("error_summary") or "")).strip()
    errs = r.get("errors") or []
    errs = [str(e) for e in ([errs] if isinstance(errs, str) else errs) if str(e).strip()]
    if st == "error" and errs and "has been closed" in errs[0]:
        return "The applier window closed before it finished"
    if summ and not summ.startswith("Application blocked by"):
        summ = re.sub(r"^The (?:job )?application(?: form)?(?: for .*?)? (?:is|was) blocked (?:due to|because of) ", "Blocked by ", summ)
        summ = summ[0].upper() + summ[1:]
        if qs and not any(q[:25].lower() in summ.lower() for q in qs):
            summ = summ.rstrip(". ") + ": " + "; ".join(q[:80] for q in qs)
        return (summ[:240] + "…") if len(summ) > 240 else summ
    base = _WHY.get(st, st.replace("_", " ").capitalize())
    if qs:
        return f"{base}: " + "; ".join(q[:90] for q in qs)
    return f"{base}: {errs[0][:140]}" if errs and st in ("error", "submit_attempted", "auth_failed") else base


@app.get("/api/staged")
def api_staged(stuck_days: int = 21):
    """Applications the applier filled but did not submit, newest first: the latest run per job, minus anything
    applied since. 'ready' = stopped at review on purpose (drafts); 'stuck' = a live run that stopped early."""
    import json
    from datetime import datetime, timedelta
    import metrics
    try:
        with open(os.path.join(_APPLIER_DIR, "logs", "run_history.json"), "r", encoding="utf-8") as f:
            history = json.load(f) or []
    except Exception:
        history = []
    applied = {metrics._key(e.get("company"), e.get("title")) for e in metrics._ledger(metrics.LEDGER_PATH)}
    latest = {}
    for r in history:
        latest[metrics._key(r.get("company"), r.get("job_title"))] = r
    cutoff = (datetime.now() - timedelta(days=stuck_days)).isoformat()
    ready_cutoff = (datetime.now() - timedelta(days=21)).isoformat()  # drafts older than 3 weeks are stale postings
    hidden = set()
    try:  # jobs you hid on the dashboard leave Staged too
        import sqlite3
        with sqlite3.connect(f"file:{os.path.join(os.path.dirname(os.path.abspath(__file__)), 'career_radar_v4.db')}?mode=ro", uri=True) as c:
            hidden = {metrics._key(co, ti) for co, ti in c.execute("SELECT company, title FROM jobs WHERE status = 'HIDDEN'")}
    except Exception as e:
        print(f"[staged] hidden jobs not read: {e}")
    out = []
    for k, r in latest.items():
        st = r.get("status") or ""
        if k in applied or k in hidden or st not in _STAGED_OPEN | _STAGED_STUCK:
            continue
        if st in _STAGED_STUCK and str(r.get("timestamp") or "") < cutoff:
            continue
        if st in _STAGED_OPEN and str(r.get("timestamp") or "") < ready_cutoff:
            continue
        shot = os.path.basename(r.get("screenshot_path") or "")
        shot_ok = bool(shot) and os.path.exists(os.path.join(_SCREENSHOTS_DIR, shot))
        out.append({
            "group": "ready" if st in _STAGED_OPEN else "stuck",
            "status": st, "timestamp": r.get("timestamp"), "company": r.get("company") or "", "title": r.get("job_title") or "",
            "ats": r.get("ats") or "", "url": r.get("final_url") or r.get("original_url") or "",
            "original_url": r.get("original_url") or "", "mode": r.get("mode") or "",
            "resume": os.path.basename(r.get("resume_pdf") or ""), "resume_source": r.get("resume_source") or "",
            "fields": [{k2: f.get(k2) for k2 in ("label", "value", "type")} for f in r.get("fields_filled") or []],
            "skipped": [f.get("label") if isinstance(f, dict) else str(f) for f in r.get("fields_skipped") or []],
            "errors": [str(e)[:300] for e in r.get("errors") or []],
            "screenshot": f"/auto-applier/staged_screenshots/{shot}" if shot_ok else "",
            "duration_sec": r.get("duration_sec"),
            "why": _why_stopped(r),
        })
    # Queued (starred) jobs held because the same title at that company was applied to in the last 60 days
    try:
        import sqlite3
        import database as _db_mod
        listed = {(x["original_url"] or x["url"]).split("#")[0] for x in out}
        recent = _db_mod.recent_title_applications()
        with _db_mod._connect_db() as c:
            c.row_factory = sqlite3.Row
            for j in c.execute("SELECT company, title, url, original_url, ats, first_seen FROM jobs WHERE status = 'SAVED'"):
                j = dict(j)
                since = _db_mod.same_title_hold(j, recent)
                u = (j.get("original_url") or j.get("url") or "").split("#")[0]
                if not since or u in listed or metrics._key(j["company"], j["title"]) in hidden:
                    continue
                listed.add(u)
                dated = since[:1].isdigit()
                out.append({"group": "ready", "status": "held_same_title", "timestamp": f"{since}T00:00:00" if dated else "", "company": j["company"] or "",
                            "title": j["title"] or "", "ats": j.get("ats") or "", "url": j.get("url") or u, "original_url": u, "mode": "",
                            "resume": "", "resume_source": "", "fields": [], "skipped": [],
                            "errors": [f"Already applied to this title at {j['company']} {'on ' + since if dated else '(' + since + ')'}; held so it is not sent twice."],
                            "screenshot": "", "duration_sec": None})
    except Exception as e:
        print(f"[staged] same-title holds not read: {e}")
    out.sort(key=lambda x: str(x["timestamp"] or ""), reverse=True)
    return {"items": out, "ready": sum(x["group"] == "ready" for x in out), "stuck": sum(x["group"] == "stuck" for x in out),
            "stuck_days": stuck_days}

_GOOGLE_RE = None


def _is_google_job(company: str, url: str) -> bool:
    import re
    global _GOOGLE_RE
    if _GOOGLE_RE is None:
        _GOOGLE_RE = re.compile(r"^(google( llc| cloud)?|youtube)$")  # hire through Google Careers (DeepMind, Waymo, GFiber do not)
    u = (url or "").lower()
    return "careers.google.com" in u or "google.com/about/careers" in u or bool(_GOOGLE_RE.match((company or "").strip().lower()))


def _rank_portal_jobs(match, limit: int):
    """Ranks the feed's open jobs that `match(company, url)` for a hand-picked shortlist: fit, then pay in your range,
    Austin / a preferred hub, a core title, starred. One row per company+title."""
    import re
    import sqlite3
    import database as _db_mod
    prof = persona.profile() or {}
    hubs = [h.lower() for h in ((prof.get("contact") or {}).get("preferred_hub_locations") or ["Austin"])]
    prefs = prof.get("work_preferences") or {}
    lo, hi = int(prefs.get("desired_salary_min") or 150000), int(prefs.get("desired_salary_target") or 175000)
    with _db_mod._connect_db() as c:
        c.row_factory = sqlite3.Row
        rows = c.execute("SELECT dedup_key, company, title, url, location, salary_min, salary_max, salary_display, fit_score, "
                         "posted_at, status, coalesce(resume_catered, 0) AS resume_catered FROM jobs "
                         "WHERE status NOT IN ('HIDDEN', 'APPLIED')").fetchall()
    picks, seen = [], set()
    for r in rows:
        j = dict(r)
        if not match(j["company"], j["url"]):
            continue
        k = _db_mod._make_norm_job_key(j["company"], j["title"])
        if k in seen:
            continue
        seen.add(k)
        why, score = [], float(j.get("fit_score") or 0)
        smin, smax = int(j.get("salary_min") or 0), int(j.get("salary_max") or 0)
        if smax and smin <= hi and smax >= lo:
            score += 10; why.append("pay fits your range")
        loc = (j.get("location") or "").lower()
        if "austin" in loc:
            score += 8; why.append("Austin")
        elif any(h in loc for h in hubs):
            score += 4; why.append("preferred hub")
        if re.search(r"\bprogram manag|\boperations manag|strategy and operations", (j["title"] or "").lower()):
            score += 6; why.append("core title")
        if (j.get("status") or "") == "SAVED":
            score += 3; why.append("starred")
        picks.append({"dedup_key": j["dedup_key"], "company": j["company"], "title": j["title"], "url": j["url"],
                      "location": j.get("location") or "", "salary": j.get("salary_display") or "", "fit": j.get("fit_score") or 0,
                      "posted_at": j.get("posted_at") or "", "score": round(score, 1), "why": why,
                      "resume_ready": bool(j.get("resume_catered"))})
    picks.sort(key=lambda x: (x["score"], x["posted_at"]), reverse=True)
    return len(picks), picks[:max(1, limit)]


@app.get("/api/google-picks")
def api_google_picks(limit: int = 12):
    """Google allows 3 applications per rolling 30 days (support.google.com/googlecareers/answer/6095391), so its
    roles never enter the bulk queue: this ranks them for a hand-picked best 3, applied from your own Chrome."""
    import database as _db_mod
    recent = _db_mod.recent_title_applications(days=30)
    used = sorted(({"title": k.split("::", 1)[1], "date": "date not recorded" if v[2] else v[0][:10]} for k, v in recent.items()
                   if _is_google_job(k.split("::", 1)[0], v[1])), key=lambda x: x["date"])
    total, picks = _rank_portal_jobs(_is_google_job, limit)
    return {"cap": 3, "used": used, "left": max(0, 3 - len(used)), "total": total, "picks": picks}


@app.get("/api/amazon-picks")
def api_amazon_picks(limit: int = 25):
    """Amazon roles (owner ruling 2026-12-22: existing account, you sign in, supervised runs only, never bulk)."""
    import sys
    if _APPLIER_DIR not in sys.path:
        sys.path.insert(0, _APPLIER_DIR)
    import amazon_filler
    total, picks = _rank_portal_jobs(lambda co, u: amazon_filler.is_amazon_url(u), limit)
    for p in picks:  # only a resume built for THIS Amazon role (its own folder), never the base one or a same-name file
        p["resume_ready"] = bool(amazon_filler.role_resume(p["url"]))
    return {"total": total, "picks": picks}


@app.get("/")
def serve_dashboard():
    return FileResponse("static/index.html")

@app.get("/api/state")
def api_get_state():
    import importlib
    import database as _db_mod
    importlib.reload(_db_mod)
    jobs = _db_mod.list_jobs()
    try:
        import company_mutes
        mutes = company_mutes.Matcher()
        if mutes:  # muted companies leave the feed (and the auto-apply queue); saved / applied ones stay
            jobs = [j for j in jobs if j.get("status") in ("SAVED", "APPLIED") or not mutes.company(j.get("company"))]
    except Exception as e:
        print(f"[Mutes] ignored, could not read company_mutes.json: {e}")
    return {"jobs": jobs, "meta": _db_mod.get_meta(), "config": _db_mod.get_config(),
            "portal_email": persona.portal_email()}


_ATS_LABEL = {"greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby", "smartrecruiters": "SmartRecruiters",
              "workday": "Workday", "workable": "Workable", "recruitee": "Recruitee"}


@app.get("/api/scan-boards")
def api_scan_boards():
    """Every job board a scan reads, with its company name, plus the muted companies."""
    import importlib
    import company_mutes
    import discovered_targets
    from taxonomy import ATS_TARGETS
    importlib.reload(company_mutes)
    builtin = ATS_TARGETS
    targets = discovered_targets.merged(builtin)
    meta = discovered_targets.load().get("_meta", {})
    builtin_keys = {discovered_targets._key(a, t) for a in _ATS_LABEL for t in builtin.get(a, [])}
    mutes = company_mutes.Matcher()
    boards = []
    for ats, label in _ATS_LABEL.items():
        for t in targets.get(ats, []):
            key = discovered_targets._key(ats, t)
            m = meta.get(key) or {}
            if ats == "workday":
                company = t.get("name") or m.get("company") or t.get("tenant")
                names = [t.get("name"), t.get("tenant"), m.get("company")]
            else:
                company = m.get("company") or str(t)
                names = [m.get("company"), str(t)]
            boards.append({"key": key, "ats": label, "company": company, "slug": t if isinstance(t, str) else f"{t.get('host')}/{t.get('site')}",
                           "added": "built-in" if key in builtin_keys else (m.get("first_seen") or "")[:10],
                           "muted": mutes.board(key, names)})
    boards.sort(key=lambda b: (str(b["company"]).lower(), b["ats"]))
    return {"boards": boards, "mutes": [dict(v, key=k) for k, v in sorted(mutes.mutes.items(), key=lambda kv: kv[1].get("name", "").lower())]}


@app.post("/api/mutes")
def api_set_mute(payload: dict = Body(...)):
    """{"company": "Jobgether", "days": 30 | null (until turned back on), "board": "lever:jobgether", "mute": true|false}"""
    import importlib
    import company_mutes
    importlib.reload(company_mutes)
    name = str(payload.get("company") or "").strip()
    if not name:
        return {"ok": False, "error": "company is required"}
    if payload.get("mute", True):
        days = payload.get("days")
        entry = company_mutes.mute(name, float(days) if days else None, board=payload.get("board"))
        return {"ok": True, "muted": entry}
    return {"ok": True, "unmuted": company_mutes.unmute(name, board=payload.get("board"))}

@app.get("/api/source-health")
def api_source_health():
    """Failing sources across scans, with a plain-language reason and what (if anything) to do."""
    import source_health
    import database as _db_mod
    from scrapers import current_source_names
    out = source_health.summary()
    # boards removed from the target list since they failed are no longer scanned: don't report them
    live = current_source_names(_db_mod.get_config())
    out["rows"] = [r for r in out["rows"] if r["source"] in live]
    out["kinds"] = {k: {"title": t, "why": w} for k, (t, w) in source_health.KINDS.items()}
    return out


# A manual scan runs on the server, not inside the browser request, so leaving the page
# (Metrics, Staged, a reload) doesn't stop it. The page polls /api/run/status.
_SCAN = {"running": False, "profile_id": None, "started": None, "finished": None, "error": None}
_SCAN_TASK = None


async def _run_scan_bg(profile_id: str, trigger_source: str = ""):
    try:
        await execute_snapshot(trigger_source=trigger_source or f"Manual ({profile_id})", profile_id=profile_id)
        _SCAN["error"] = None
    except Exception as e:
        print(f"[scan] manual scan failed: {e!r}")
        _SCAN["error"] = str(e) or e.__class__.__name__
    finally:
        _SCAN["running"] = False
        _SCAN["finished"] = time.time()


@app.post("/api/run")
async def api_run_snapshot(payload: dict = Body(...)):
    global _SCAN_TASK
    import asyncio
    import importlib
    import database as _db_mod
    importlib.reload(_db_mod)
    if _SCAN["running"]:
        return {"started": False, **_SCAN}
    profile_id = payload.get("profile_id", "ALL")
    lookback = payload.get("lookback_hours")
    if lookback:
        cfg = _db_mod.get_config()
        cfg["lookback_hours"] = int(lookback)
        _db_mod.save_config(cfg)
    _SCAN.update(running=True, profile_id=profile_id, started=time.time(), finished=None, error=None)
    _SCAN_TASK = asyncio.create_task(_run_scan_bg(profile_id))
    return {"started": True, **_SCAN}


@app.get("/api/run/status")
def api_run_status():
    return dict(_SCAN)

@app.post("/api/job/status")
def api_set_status(payload: dict = Body(...)):
    import importlib
    import database as _db_mod
    importlib.reload(_db_mod)
    _db_mod.update_job_status(payload["dedup_key"], payload["status"])
    return {"ok": True}

@app.post("/api/jobs/clear")
def api_clear_jobs(keep_saved: bool = True):
    import importlib
    import database as _db_mod
    importlib.reload(_db_mod)
    return _db_mod.clear_jobs_db(keep_saved=keep_saved)

@app.get("/api/discovery")
def api_discovery_status():
    """Board discovery index: when each mode last ran, what's due, recent runs. Uses no searches."""
    import discover_new_ats
    return discover_new_ats.status()


@app.post("/api/config")
def api_save_config(new_cfg: dict = Body(...)):
    kb_before = get_config().get("knowledge_bank_text", "")
    save_config(new_cfg)
    reschedule_daily_job()
    if new_cfg.get("knowledge_bank_text", kb_before) != kb_before:
        import database as _db_mod
        _db_mod.rescore_fit(force=True)  # fit scores depend on the knowledge bank
    return {"ok": True, "config": get_config()}

@app.get("/api/knowledge-bank")
def api_get_knowledge_bank():
    cfg = get_config()
    return {"knowledge_bank_text": cfg.get("knowledge_bank_text", "")}

@app.post("/api/tailor-prompt")
def api_tailor_prompt(payload: dict = Body(...)):
    dedup_key = payload.get("dedup_key")
    cfg = get_config()
    kb_text = cfg.get("knowledge_bank_text", "")
    
    # Fetch job from DB
    import sqlite3
    from database import _connect_db
    with _connect_db() as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM jobs WHERE dedup_key = ?", (dedup_key,)).fetchone()
    
    if not row:
        return {"error": "Job not found"}
    
    job = dict(row)
    raw_desc = job.get("description", "")
    if "<" in raw_desc or "&" in raw_desc:
        import html
        import re
        from bs4 import BeautifulSoup
        try:
            desc = BeautifulSoup(html.unescape(raw_desc), "html.parser").get_text(separator="\n")
            desc = re.sub(r'\n{3,}', '\n\n', desc).strip()
        except Exception:
            desc = raw_desc
    else:
        desc = raw_desc

    if len(desc) < 30:
        desc = f"Title: {job.get('title')}, Company: {job.get('company')}, Track: {job.get('role_track')}, Location: {job.get('location')}."

    # Guardrail: Scrub any hidden prompt-injection patterns before sending JD to Gemini Gem
    import re as _re
    desc = _re.sub(
        r"(?i)(?:ignore|disregard|forget|override)\s+(?:all\s+)?(?:previous|prior|above|system)\s+(?:instructions|prompts|rules|directions).*?(?:\.|\n|$)",
        " ",
        desc
    )
    desc = _re.sub(
        r"(?i)(?:if\s+you\s+are\s+an?\s+(?:ai|llm|language\s+model|bot|automated\s+agent)|as\s+an\s+ai\s+assistant).*?(?:\.|\n|$)",
        " ",
        desc
    )

    # Return ONLY the pure Job Description — Career Xpert v4.2 handles all instructions and formatting natively
    prompt = desc.strip()
    return {
        "job": job,
        "prompt": prompt,
        "kb_snippet": ""
    }


@app.post("/api/compile-resume-pdf")
async def api_compile_resume_pdf(payload: dict = Body(...)):
    """
    Proxies requests from browser to Google Apps Script Web App
    to avoid CORS issues with HTTP 302 redirects.
    """
    import re
    import httpx
    from fastapi.responses import JSONResponse

    job_id = payload.get("job_id")
    job_title = payload.get("job_title", "Program Manager").strip()
    company = payload.get("company", "").strip()
    markdown_text = payload.get("markdown", "").strip()
    override_webhook_url = payload.get("webhook_url", "").strip()

    DEFAULT_APPS_SCRIPT_WEBHOOK = os.getenv("APPS_SCRIPT_WEBHOOK_URL", "").strip()
    cfg = get_config()
    saved_url = cfg.get("apps_script_webhook_url", "").strip()
    if not saved_url or "example.com" in saved_url or "YOUR_APPS_SCRIPT" in saved_url:
        saved_url = DEFAULT_APPS_SCRIPT_WEBHOOK

    webhook_url = override_webhook_url or saved_url or DEFAULT_APPS_SCRIPT_WEBHOOK
    if not webhook_url:
        return JSONResponse(
            status_code=500,
            content={"status": "error", "message": "APPS_SCRIPT_WEBHOOK_URL is not set in .env."}
        )

    if not markdown_text:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "No markdown content provided."}
        )

    # Clean and tighten title for professional file naming (preserve hyphenated words like T-Mobile or Go-to-Market)
    clean_title = re.sub(r'\s*[\(\[].*?[\)\]]', '', job_title)
    clean_title = re.split(r'[,|/]|\s+[\-–—]\s+', clean_title)[0].strip()
    clean_title = re.sub(r'\s+(III|II|IV|I)\b', '', clean_title, flags=re.I)
    clean_title = re.sub(r'\s+', ' ', clean_title).strip()

    if company:
        comp_clean = re.sub(r'(?i)\s+(Industries|LLC|Inc\.?|Corp\.?|Corporation)', '', company).strip()
        comp_alnum = re.sub(r'[^a-z0-9]', '', comp_clean.lower())
        title_alnum = re.sub(r'[^a-z0-9]', '', clean_title.lower())
        if comp_clean and comp_alnum and comp_alnum not in title_alnum:
            clean_title = f"{comp_clean} {clean_title}"

    clean_title = re.sub(r'[^a-zA-Z0-9\s-]', '', clean_title).strip()
    clean_title = re.sub(r'\s+', ' ', clean_title)
    if not clean_title:
        clean_title = "Program Manager"

    out_filename = f"{persona.resume_file_prefix()}{clean_title}.pdf"

    try:
        import asyncio
        last_err_msg = ""
        data = None
        for attempt in range(1, 4):
            try:
                async with httpx.AsyncClient(follow_redirects=True, timeout=90.0) as client:
                    resp = await client.post(
                        webhook_url,
                        json={"markdown": markdown_text, "jobTitle": clean_title},
                        headers={"Content-Type": "application/json"}
                    )
                if resp.status_code != 200:
                    last_err_msg = f"Google Apps Script returned status {resp.status_code}: {resp.text[:300]}"
                    if attempt < 3:
                        await asyncio.sleep(2 * attempt)
                        continue
                    return JSONResponse(status_code=502, content={"status": "error", "message": last_err_msg})
                try:
                    data = resp.json()
                except Exception:
                    last_err_msg = f"Invalid JSON response from Apps Script: {resp.text[:300]}"
                    if attempt < 3:
                        await asyncio.sleep(2 * attempt)
                        continue
                    return JSONResponse(status_code=502, content={"status": "error", "message": last_err_msg})
                if data.get("status") != "success" or not data.get("pdfBase64"):
                    err_msg = data.get("message") or data.get("error") or "Unknown error returned by Apps Script."
                    last_err_msg = f"Apps Script error: {err_msg}"
                    if attempt < 3:
                        await asyncio.sleep(2 * attempt)
                        continue
                    return JSONResponse(status_code=502, content={"status": "error", "message": last_err_msg})
                break
            except httpx.TimeoutException:
                last_err_msg = "Request to Google Apps Script timed out after 90 seconds."
                if attempt < 3:
                    await asyncio.sleep(2 * attempt)
                    continue
                return JSONResponse(status_code=504, content={"status": "error", "message": last_err_msg})
            except Exception as req_err:
                last_err_msg = f"Failed to proxy PDF compilation: {str(req_err)}"
                if attempt < 3:
                    await asyncio.sleep(2 * attempt)
                    continue
                return JSONResponse(status_code=500, content={"status": "error", "message": last_err_msg})

        # Save compiled PDF (and optional Phase 7 Workday payload) directly into auto_applier/compiled_resumes
        saved_pdf_path = ""
        try:
            import base64
            comp_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "auto_applier", "compiled_resumes")
            os.makedirs(comp_dir, exist_ok=True)
            saved_pdf_path = os.path.join(comp_dir, out_filename)
            with open(saved_pdf_path, "wb") as pf:
                pf.write(base64.b64decode(data.get("pdfBase64")))
            if markdown_text:
                md_path = saved_pdf_path[:-4] + ".md"
                with open(md_path, "w", encoding="utf-8") as mf:
                    mf.write(markdown_text)
            workday_payload = (payload.get("workday_payload") or "").strip()
            if workday_payload:
                wd_path = saved_pdf_path[:-4] + "_workday_phase7.txt"
                with open(wd_path, "w", encoding="utf-8") as wf:
                    wf.write(workday_payload)
        except Exception as save_err:
            print(f"[Warning] Failed to save local compiled resume copy: {save_err}")

        # Amazon: also keep this build in the role's own folder (titles collapse to shared filenames)
        if job_id and saved_pdf_path:
            try:
                import sys
                import database as _dbm
                if _APPLIER_DIR not in sys.path:
                    sys.path.insert(0, _APPLIER_DIR)
                import amazon_filler
                with _dbm._connect_db() as _c:
                    _r = _c.execute("SELECT url, coalesce(original_url, '') FROM jobs WHERE dedup_key = ?", (str(job_id),)).fetchone()
                for _u in (_r or ()):
                    if amazon_filler.role_id(_u):
                        amazon_filler.keep_role_resume(_u, saved_pdf_path)
                        break
            except Exception as amz_err:
                print(f"[Warning] Amazon role resume copy failed for {job_id}: {amz_err}")

        # Mark job as catered in database
        if job_id:
            try:
                update_resume_catered(str(job_id))
            except Exception as db_err:
                print(f"[Warning] Failed to update resume_catered for {job_id}: {db_err}")

        return {
            "status": "success",
            "filename": out_filename,
            "saved_path": saved_pdf_path,
            "pdfBase64": data.get("pdfBase64")
        }

    except httpx.TimeoutException:
        return JSONResponse(
            status_code=504,
            content={"status": "error", "message": "Request to Google Apps Script timed out after 90 seconds."}
        )
    except Exception as e:
        return JSONResponse(
            status_code=500,
            content={"status": "error", "message": f"Failed to proxy PDF compilation: {str(e)}"}
        )


_PATCHRIGHT_SEQUENTIAL_LOCK = threading.Lock()
_LOCK_WAIT_SECONDS = 180


def _busy_report(company: str, job_title: str, url: str) -> dict:
    """Returned when another auto-apply still holds the browser after the wait: never run two at once."""
    return {
        "status": "busy",
        "company": company,
        "job_title": job_title,
        "url": url,
        "fields_filled": [],
        "warnings": [],
        "errors": ["Another auto-apply is still running. Try again when it finishes."],
    }


def _signal_abort_previous_wait() -> None:
    """Signals any previous AutoApplierEngine sitting in _wait_for_human_or_confirmation to release the lock immediately."""
    try:
        logs_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "auto_applier", "logs")
        os.makedirs(logs_dir, exist_ok=True)
        sig_path = os.path.join(logs_dir, "abort_previous_wait.signal")
        with open(sig_path, "w", encoding="utf-8") as f:
            f.write(str(time.time()))
    except Exception:
        pass


@app.post("/api/auto-apply")
async def api_auto_apply(payload: dict = Body(...)):
    """
    Runs the Playwright Auto-Applier Engine for a low-friction job (Greenhouse, Lever, Ashby).
    Supports both 'stage' (fills 100% of fields + takes verification screenshot) and 'submit' (clicks final Submit).
    """
    import asyncio
    import sqlite3
    import sys
    from fastapi.responses import JSONResponse
    import database as _db_mod

    dedup_key = payload.get("dedup_key")
    submit_mode = "stage" if payload.get("dry_run") is True else payload.get("submit_mode", "submit")  # 'submit' (default) or 'stage'
    company_limit_mode = payload.get("company_limit_mode", "balanced_4")  # 'strict_1', 'balanced_4', or 'unlimited'
    headless = bool(payload.get("force_headless", False))  # Always False (visible Chrome window) unless force_headless=True!

    if not dedup_key:
        return JSONResponse(status_code=400, content={"status": "error", "message": "Missing dedup_key"})

    with _db_mod._connect_db() as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM jobs WHERE dedup_key = ?", (dedup_key,)).fetchone()
        if not row:
            return JSONResponse(status_code=404, content={"status": "error", "message": "Job not found in database"})
        job = dict(row)
        comp_name = (job.get("company") or "").strip()
        job_title_str = (job.get("title") or "").strip()
        job_url_str = (job.get("url") or "").strip()
        job_orig_url_str = (job.get("original_url") or "").strip()

        # Hard Guard (Single Source of Truth): Req-ID-aware check across BOTH applied_jobs_ledger.json & SQLite!
        dup_check = _db_mod.is_already_applied(
            company=comp_name,
            title=job_title_str,
            url=job_url_str,
            original_url=job_orig_url_str,
        )
        if job.get("status") == "APPLIED" or dup_check.get("applied"):
            _db_mod.update_job_status(dedup_key, "APPLIED")
            return {
                "status": "ok",
                "job_status": "APPLIED",
                "pacing_hold_reason": "",
                "report": {
                    "status": "already_applied",
                    "company": comp_name,
                    "job_title": job_title_str,
                    "url": job_url_str,
                    "fields_filled": [],
                    "warnings": [f"Skipped: Already submitted previously ({dup_check.get('reason') or 'db_status'})."],
                    "errors": [],
                },
                "screenshot_url": "",
                "dashboard_url": "/staged",
            }

        # Owner rule 2026-12-22: same company + same title applied to in the last 60 days is held for the Staged
        # page (no browser run); "Approve & submit" there still sends it.
        if submit_mode == "submit" and _is_google_job(comp_name, job_url_str or job_orig_url_str):
            return {"status": "ok", "job_status": job.get("status"), "pacing_hold_reason": "Google: 3 applications per 30 days",
                    "report": {"status": "held_same_title", "company": comp_name, "job_title": job_title_str, "url": job_url_str,
                               "fields_filled": [], "warnings": ["Google roles are applied from the Staged page's Google tab (3 per 30 days), never auto-applied."],
                               "errors": []},
                    "screenshot_url": "", "dashboard_url": "/staged"}
        held_since = _db_mod.same_title_hold(job) if submit_mode == "submit" else ""
        if held_since:
            return {"status": "ok", "job_status": job.get("status"), "pacing_hold_reason": f"Same title applied {held_since}",
                    "report": {"status": "held_same_title", "company": comp_name, "job_title": job_title_str, "url": job_url_str,
                               "fields_filled": [], "warnings": [f"Held in Staged: applied to {job_title_str} at {comp_name} ({held_since})."],
                               "errors": []},
                    "screenshot_url": "", "dashboard_url": "/staged"}

        # Guardrail: Per-Company Application Pacing Check
        applied_at_company = 0
        if comp_name:
            cnt_row = conn.execute(
                "SELECT COUNT(*) AS c FROM jobs WHERE LOWER(company) = LOWER(?) AND status = 'APPLIED'",
                (comp_name,)
            ).fetchone()
            applied_at_company = int(cnt_row["c"]) if cnt_row else 0

    pacing_hold_reason = ""
    if submit_mode == "submit":
        if company_limit_mode == "strict_1" and applied_at_company >= 1:
            submit_mode = "stage"
            pacing_hold_reason = f"Held in Staged Review: Already applied to {applied_at_company} role(s) at {comp_name} (Strict 1/Company Guardrail)."
        elif company_limit_mode == "balanced_4" and applied_at_company >= 4:
            submit_mode = "stage"
            pacing_hold_reason = f"Held in Staged Review: Already applied to {applied_at_company} roles at {comp_name} (Balanced 4/Company Batch Guardrail)."
    applier_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "auto_applier")
    if applier_dir not in sys.path:
        sys.path.insert(0, applier_dir)

    _reload_applier_modules()
    from playwright_fillers import AutoApplierEngine

    def _run_sync():
        if _PATCHRIGHT_SEQUENTIAL_LOCK.locked():
            _signal_abort_previous_wait()
        acquired = _PATCHRIGHT_SEQUENTIAL_LOCK.acquire(timeout=_LOCK_WAIT_SECONDS)
        if not acquired:
            return _busy_report(job.get("company", ""), job.get("title", ""), job.get("url", ""))
        try:
            # A same-title job may have been sent while this request waited for the browser: check again
            if submit_mode == "submit" and _db_mod.same_title_hold(dict(job, status=_db_mod.get_job_status(dedup_key) or job.get("status"))):
                return {"status": "held_same_title", "company": comp_name, "job_title": job_title_str, "url": job_url_str,
                        "fields_filled": [], "errors": [],
                        "warnings": ["Held in Staged: the same title at this company was applied to while this one waited."]}
            # Clear abort signal once we own the lock
            try:
                sig_path = os.path.join(applier_dir, "logs", "abort_previous_wait.signal")
                if os.path.exists(sig_path):
                    os.remove(sig_path)
            except Exception:
                pass
            engine = AutoApplierEngine(headless=headless, dry_run=(submit_mode != "submit"))
            rep = engine.apply_to_job(
                url=job.get("url", ""),
                company=job.get("company", ""),
                job_title=job.get("title", "")
            )
            return rep
        finally:
            _PATCHRIGHT_SEQUENTIAL_LOCK.release()

    report = await asyncio.to_thread(_run_sync)
    if pacing_hold_reason:
        report.setdefault("warnings", []).append(pacing_hold_reason)

    if report.get("status") in ("submitted", "already_applied"):
        update_job_status(dedup_key, "APPLIED")
        resolved_job_status = "APPLIED"
    elif report.get("status") == "closed_or_expired":
        # Only a dead posting is hidden. rate_limited / custom_auth_wall are temporary or need a manual
        # apply, so the job stays visible (the attempt still shows as a blocked badge on the card).
        update_job_status(dedup_key, "HIDDEN")
        resolved_job_status = "HIDDEN"
    else:
        resolved_job_status = job.get("status")
        # Auto-clean the queue: a starred job that keeps failing (never submitted) is dropped back to NEW
        # after 3 straight failed attempts, so dead/broken postings stop being retried every run.
        if job.get("status") == "SAVED" and report.get("status") not in ("busy", "staged_ready", "staged_captcha_gate"):
            try:
                import json as _json
                with open(os.path.join(_APPLIER_DIR, "logs", "run_history.json"), "r", encoding="utf-8") as _f:
                    _hist = _json.load(_f)
                _hist = _hist if isinstance(_hist, list) else _hist.get("runs", [])
                _mine = [r for r in _hist if (r.get("url") or "") == (job.get("url") or "") or
                         ((r.get("company") or "") == (job.get("company") or "") and (r.get("job_title") or "") == (job.get("title") or ""))]
                _streak = 0
                for r in reversed(_mine):
                    if r.get("status") in ("submitted", "already_applied", "staged_ready"):
                        break
                    _streak += 1
                if _streak >= 3:
                    update_job_status(dedup_key, "NEW")
                    resolved_job_status = "NEW"
                    report.setdefault("warnings", []).append(f"Removed from auto-apply queue after {_streak} failed attempts (unstarred).")
            except Exception:
                pass

    shot_path = report.get("screenshot_path", "")
    shot_url = ""
    if shot_path and os.path.exists(shot_path):
        shot_url = f"/auto-applier/staged_screenshots/{os.path.basename(shot_path)}"

    return {
        "status": "ok",
        "job_status": resolved_job_status,
        "pacing_hold_reason": pacing_hold_reason,
        "report": report,
        "screenshot_url": shot_url,
        "dashboard_url": "/staged"
    }


@app.get("/api/workday-vault")
def api_get_workday_vault():
    """Returns all saved Workday tenants, credentials metadata, and 63 historical applied roles."""
    import json
    applier_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "auto_applier")
    wd_path = os.path.join(applier_dir, "workday_accounts.json")
    ats_path = os.path.join(applier_dir, "ats_accounts_vault.json")
    wd_data = {}
    ats_data = {}
    if os.path.exists(wd_path):
        try:
            with open(wd_path, "r", encoding="utf-8") as f:
                wd_data = json.load(f)
        except Exception:
            pass
    if os.path.exists(ats_path):
        try:
            with open(ats_path, "r", encoding="utf-8") as f:
                ats_data = json.load(f)
        except Exception:
            pass
    tenants_by_host = wd_data.get("tenants_by_host", {})
    saved_hosts = list(tenants_by_host.keys())
    saved_tenants = list(wd_data.get("tenants_by_slug", {}).keys())
    saved_companies = sorted({v.get("company", "") for v in tenants_by_host.values() if v.get("company")})
    return {
        "ok": True,
        "workday_tenant_count": len(saved_hosts),
        "other_ats_count": len(ats_data.get("other_ats_accounts", [])),
        "saved_hosts": saved_hosts,
        "saved_tenants": saved_tenants,
        "saved_companies": saved_companies,
        "historical_applications": wd_data.get("historical_applications", []),
    }


@app.post("/api/security-code")
def api_submit_security_code(payload: dict = Body(...)):
    code = (payload.get("code") or "").strip()
    if not code:
        return {"ok": False, "message": "Empty code"}
    logs_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "auto_applier", "logs")
    os.makedirs(logs_dir, exist_ok=True)
    code_path = os.path.join(logs_dir, "pending_security_code.txt")
    with open(code_path, "w", encoding="utf-8") as f:
        f.write(code)
    return {"ok": True, "code": code}


@app.get("/metrics")
def serve_metrics_page():
    return FileResponse("static/metrics.html")

def _applier_path():
    import sys
    applier_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "auto_applier")
    if applier_dir not in sys.path:
        sys.path.insert(0, applier_dir)

@app.get("/api/metrics")
def api_metrics(window_days: int = 30):
    import importlib
    _applier_path()
    import correspondence  # not reloaded: its lock must stay the same object while a background scan runs
    import metrics
    importlib.reload(metrics)
    correspondence.scan_if_stale(max_age_hours=6.0)  # refresh mail in the background when the page opens
    return metrics.compute(window_days=max(7, min(int(window_days), 120)))

@app.post("/api/correspondence/scan")
async def api_correspondence_scan():
    import asyncio
    _applier_path()
    import correspondence
    return await asyncio.to_thread(correspondence.scan)

@app.post("/api/organize-ats-inbox")
def api_organize_ats_inbox():
    import importlib
    import sys
    applier_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "auto_applier")
    if applier_dir not in sys.path:
        sys.path.insert(0, applier_dir)
    import email_code_fetcher
    importlib.reload(email_code_fetcher)
    from email_code_fetcher import organize_ats_inbox
    return organize_ats_inbox()


@app.post("/api/portal-email-mode")
def api_set_portal_email_mode(payload: dict = Body(...)):
    import json
    mode = (payload.get("mode") or ("junk" if payload.get("use_junk_for_portals") else "main")).lower()
    use_junk = (mode == "junk")
    prof_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "auto_applier", "applicant_profile.json")
    try:
        with open(prof_path, "r", encoding="utf-8") as f:
            prof = json.load(f)
        c = prof.setdefault("contact", {})
        c["portal_email_mode"] = mode
        c["use_junk_for_portals"] = use_junk
        from auto_applier.json_store import atomic_write_json
        atomic_write_json(prof_path, prof)
        active = persona.portal_email(prof)
        return {"ok": True, "mode": mode, "use_junk_for_portals": use_junk, "active_portal_email": active}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.post("/api/extension-autofill-bundle")
def api_extension_autofill_bundle(payload: dict = Body(...)):
    """
    Provides the Chrome Extension ('ats_filler.js' inside job-to-gemini) with:
      1. Canonical applicant_profile.json + Workday credentials (from .env)
      2. Base64-encoded compiled Resume PDF (for DataTransfer file upload with zero Playwright)
      3. Tailored Phase 7 Workday role descriptions (matching the compiled PDF 1:1)
      4. Deterministic QuestionEngine answers for every DOM field sent in payload['fields']
      5. Latest 8-character Greenhouse email security code (if fetch_code=True)
    """
    import base64
    import importlib
    import re
    import sys

    applier_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "auto_applier")
    if applier_dir not in sys.path:
        sys.path.insert(0, applier_dir)

    import resume_bridge
    import question_engine
    import email_code_fetcher
    import playwright_fillers
    importlib.reload(resume_bridge)
    importlib.reload(question_engine)
    importlib.reload(email_code_fetcher)
    importlib.reload(playwright_fillers)

    from resume_bridge import resolve_resume_pdf
    from question_engine import QuestionEngine
    from email_code_fetcher import (
        _load_env_vars,
        fetch_greenhouse_code_via_gmail_cli,
        fetch_greenhouse_code_via_apps_script,
        fetch_greenhouse_code_via_imap,
    )
    from playwright_fillers import parse_greenhouse_slug_and_id, fetch_greenhouse_api_schema

    company = (payload.get("company") or "").strip()
    job_title = (payload.get("job_title") or "").strip()
    page_url = (payload.get("url") or "").strip()
    dom_fields = payload.get("fields") or []
    fetch_code = bool(payload.get("fetch_code", False))

    qe = QuestionEngine()
    env = _load_env_vars()
    workday_pw = env.get("WORKDAY_PASSWORD", "").strip()
    workday_vault_creds = []
    tailored_skills = []
    try:
        import self_healer
        import workday_filler
        importlib.reload(self_healer)
        importlib.reload(workday_filler)
        from self_healer import SelfHealer
        from workday_filler import WorkdayFiller
        wf = WorkdayFiller(qe, SelfHealer())
        tailored_skills = wf._extract_jd_tailored_skills(company, job_title)
    except Exception:
        pass
    try:
        import json as _json
        import urllib.parse as _up
        wd_vault_path = os.path.join(applier_dir, "workday_accounts.json")
        if os.path.exists(wd_vault_path) and page_url:
            with open(wd_vault_path, "r", encoding="utf-8") as vf:
                wd_v = _json.load(vf)
            host = _up.urlsplit(page_url).netloc.lower()
            tenant = host.split(".")[0] if host else ""
            ent = wd_v.get("tenants_by_host", {}).get(host) or wd_v.get("tenants_by_slug", {}).get(tenant)
            if ent and ent.get("credentials"):
                workday_vault_creds = ent["credentials"]
                workday_pw = workday_vault_creds[0].get("password") or workday_pw
    except Exception:
        pass

    resume_path, resume_source = resolve_resume_pdf(company, job_title)
    resume_b64 = ""
    resume_filename = ""
    workday_roles_override = {}

    if resume_path and os.path.exists(resume_path):
        resume_filename = os.path.basename(resume_path)
        with open(resume_path, "rb") as rf:
            resume_b64 = base64.b64encode(rf.read()).decode("utf-8")
        wd_txt_path = resume_path[:-4] + "_workday_phase7.txt"
        if os.path.exists(wd_txt_path):
            try:
                with open(wd_txt_path, "r", encoding="utf-8") as wf:
                    raw_p7 = wf.read()
                parsed_p7 = qe.parse_career_xpert_v4_2_output(f"```text\n{raw_p7}\n```")
                workday_roles_override = parsed_p7.get("parsed_workday_roles", {})
            except Exception:
                pass

    # Compute deterministic answers for all DOM fields passed by ats_filler.js
    gh_schema = {}
    if "greenhouse.io" in page_url.lower() or "gh_jid=" in page_url.lower():
        slug, jid = parse_greenhouse_slug_and_id(page_url, company)
        if slug and jid:
            _, gh_schema, _ = fetch_greenhouse_api_schema(slug, jid)

    computed_answers = {}
    for f in dom_fields:
        fkey = f.get("key") or f.get("id") or f.get("name") or ""
        if not fkey:
            continue
        fid = f.get("id") or ""
        fname = f.get("name") or fid
        s_info = gh_schema.get(fid) or gh_schema.get(fname) or {}
        lbl = s_info.get("label") or f.get("label") or fid
        desc = re.sub(r"<[^>]+>", " ", s_info.get("description") or f.get("description") or "").strip()
        opts = s_info.get("options") or f.get("options") or []
        req = bool(s_info.get("required") or f.get("required"))
        ftype = "select" if (f.get("role") == "combobox" or opts) else (f.get("type") or "text")
        ans = qe.answer_question(
            label=lbl,
            field_type=ftype,
            options=opts,
            company=company,
            job_title=job_title,
            required=req,
            field_name=fname,
            description=desc
        )
        if ans is not None and ans != "":
            computed_answers[fkey] = ans

    sec_code = ""
    if fetch_code:
        sec_code = (
            fetch_greenhouse_code_via_gmail_cli()
            or fetch_greenhouse_code_via_apps_script()
            or fetch_greenhouse_code_via_imap()
            or ""
        )

    return {
        "ok": True,
        "profile": qe.profile,
        "workday_password": workday_pw,
        "workday_vault_credentials": workday_vault_creds,
        "tailored_skills": tailored_skills,
        "resume_filename": resume_filename,
        "resume_source": resume_source,
        "resume_base64": resume_b64,
        "workday_roles_override": workday_roles_override,
        "answers": computed_answers,
        "security_code": sec_code,
    }


@app.post("/api/recon-custom-portals")
async def api_recon_custom_portals():
    import asyncio
    import importlib
    import sys
    applier_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "auto_applier")
    if applier_dir not in sys.path:
        sys.path.insert(0, applier_dir)
    import recon_custom_portals
    importlib.reload(recon_custom_portals)
    from recon_custom_portals import recon_custom_portals_in_db
    summary = await asyncio.to_thread(recon_custom_portals_in_db)
    return {"status": "ok", "summary": summary, "jobs": list_jobs()}


@app.post("/api/auto-apply-by-url")
async def api_auto_apply_by_url(payload: dict = Body(...)):
    import asyncio
    import importlib
    import sys
    import database as _db_mod

    url = (payload.get("url") or "").strip()
    company = (payload.get("company") or "").strip()
    title = (payload.get("title") or "").strip()

    # Hard Guard (Single Source of Truth): Never re-apply via direct URL endpoint either!
    dup_check = _db_mod.is_already_applied(company=company, title=title, url=url)
    if dup_check.get("applied"):
        _db_mod.mark_url_applied_in_db(company=company, title=title, url=url, reason="already_applied")
        return {
            "status": "ok",
            "job_status": "APPLIED",
            "report": {
                "status": "already_applied",
                "company": company,
                "job_title": title,
                "url": url,
                "fields_filled": [],
                "warnings": [f"Skipped: Already submitted previously ({dup_check.get('reason')})."],
                "errors": [],
            },
        }

    applier_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "auto_applier")
    if applier_dir not in sys.path:
        sys.path.insert(0, applier_dir)
    _reload_applier_modules()  # same set as the dashboard path (this one used to skip several)
    from playwright_fillers import AutoApplierEngine

    def _run():
        if not _PATCHRIGHT_SEQUENTIAL_LOCK.acquire(timeout=_LOCK_WAIT_SECONDS):
            return _busy_report(company, title, url)
        try:
            # supervised: the Staged page's runs, where you are watching and may finish a stuck form by hand
            eng = AutoApplierEngine(headless=False, dry_run=False, supervised=bool(payload.get("supervised")))
            rep = eng.apply_to_job(url=url, company=company, job_title=title)
            return rep
        finally:
            _PATCHRIGHT_SEQUENTIAL_LOCK.release()

    report = await asyncio.to_thread(_run)
    resolved_job_status = None
    if report.get("status") in ("submitted", "already_applied"):
        _db_mod.mark_url_applied_in_db(company=company, title=title, url=url, reason=report.get("status", "submitted"))
        resolved_job_status = "APPLIED"
    return {"status": "ok", "job_status": resolved_job_status, "report": report}


if __name__ == "__main__":
    import uvicorn
    webbrowser.open(f"http://127.0.0.1:{PORT}")
    uvicorn.run(app, host="127.0.0.1", port=PORT)
