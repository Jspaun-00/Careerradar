import sqlite3
import json
import hashlib
import os
import re
from datetime import datetime, timezone
from taxonomy import DEFAULT_CONFIG

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = "career_radar_v4.db"
LEDGER_JSON_PATH = os.path.join(BASE_DIR, "auto_applier", "applied_jobs_ledger.json")
RUN_HISTORY_JSON_PATH = os.path.join(BASE_DIR, "auto_applier", "logs", "run_history.json")
WORKDAY_ACCOUNTS_JSON_PATH = os.path.join(BASE_DIR, "auto_applier", "workday_accounts.json")


def _clean_url_for_ledger(url: str) -> str:
    u = (url or "").strip()
    if not u:
        return ""
    u = re.sub(r"#.*$", "", u)
    return u.rstrip("/")


def _extract_workday_req_key(url: str) -> str:
    u = _clean_url_for_ledger(url)
    if not u or "myworkday" not in u.lower():
        return ""
    try:
        host = u.split("/")[2].lower()
    except IndexError:
        return ""
    m = re.search(r"_([A-Z0-9-]+?)(?:/apply(?:/.*)?)?$", u, re.I)
    if m:
        return f"wd_req::{host}::{m.group(1).lower()}"
    return ""


def _make_norm_job_key(company: str, title: str) -> str:
    comp_clean = re.sub(r"(?i)\s+(industries|llc|inc\.?|corp\.?|corporation|group|international)\b", "", (company or "")).strip().lower()
    comp_clean = re.sub(r"\s*\(.*?\)", "", comp_clean).strip()
    norm_t = _normalize_title_for_dedup(title or "")
    if not comp_clean and not norm_t:
        return ""
    return f"{comp_clean}::{norm_t}"


def load_applied_ledger() -> dict:
    if os.path.exists(LEDGER_JSON_PATH):
        try:
            with open(LEDGER_JSON_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict) and "by_norm_key" in data and "by_url" in data:
                    return data
        except Exception:
            pass
    return {"by_norm_key": {}, "by_url": {}}


def save_applied_ledger(ledger: dict) -> None:
    try:
        os.makedirs(os.path.dirname(LEDGER_JSON_PATH), exist_ok=True)
        with open(LEDGER_JSON_PATH, "w", encoding="utf-8") as f:
            json.dump(ledger, f, indent=2)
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
    ledger = load_applied_ledger()
    nk = _make_norm_job_key(company, title)
    u_clean = _clean_url_for_ledger(url)
    u_orig_clean = _clean_url_for_ledger(original_url)
    now_iso = datetime.now(timezone.utc).isoformat()
    if nk:
        existing = ledger["by_norm_key"].get(nk, {})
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
        }
    for candidate_u in (u_clean, u_orig_clean, _extract_workday_req_key(u_clean), _extract_workday_req_key(u_orig_clean)):
        if candidate_u and status in ("APPLIED", "HIDDEN"):
            if ledger["by_url"].get(candidate_u) != "APPLIED":
                ledger["by_url"][candidate_u] = status
    save_applied_ledger(ledger)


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
                        }
                    for u in (u_orig, u_fin):
                        if u:
                            ledger["by_url"][u] = "APPLIED"
                elif st in ("closed_or_expired", "rate_limited", "skipped_cover_letter_required", "custom_auth_wall"):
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
                    for u_cand in (u_orig, u_fin):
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
            with sqlite3.connect(DB_PATH) as conn:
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
                            }
                        for candidate_u in (uc, u_orig_c, wreq):
                            if candidate_u and final_st in ("APPLIED", "HIDDEN") and ledger["by_url"].get(candidate_u) != "APPLIED":
                                ledger["by_url"][candidate_u] = final_st

                # Now apply Ledger -> DB so any reset/re-scraped jobs in DB are immediately marked APPLIED / HIDDEN
                for dk, comp, tit, url, st, cat, orig_url in rows:
                    nk = _make_norm_job_key(comp or "", tit or "")
                    uc = _clean_url_for_ledger(url or "")
                    u_orig_c = _clean_url_for_ledger(orig_url or "")
                    wreq = _extract_workday_req_key(uc) or _extract_workday_req_key(u_orig_c)
                    led_entry = ledger["by_norm_key"].get(nk)
                    url_statuses = {ledger["by_url"].get(k) for k in (uc, u_orig_c, wreq) if k}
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
                                "reason": "workday_req_id_match",
                                "updated_at": now_iso,
                            }

                # Deduplicate cross-hub rows that share the same URL or (company, normalized_title) so a job NEVER fires twice!
                # Priority: APPLIED > HIDDEN > SAVED > NEW, while preserving upgraded direct/unwrapped URLs and ATS labels.
                st_rank = {"APPLIED": 4, "HIDDEN": 3, "SAVED": 2, "NEW": 1}
                for pass_mode in ("by_url", "by_norm_key"):
                    all_rows = conn.execute(
                        "SELECT dedup_key, company, title, url, status, coalesce(resume_catered, 0), ats, coalesce(original_url, ''), coalesce(description, '') FROM jobs"
                    ).fetchall()
                    groups = {}
                    for r_tup in all_rows:
                        dk, comp, tit, url, st, cat, ats, orig_u, desc = r_tup
                        uc = _clean_url_for_ledger(url or "")
                        nk = _make_norm_job_key(comp or "", tit or "")
                        wreq = _extract_workday_req_key(uc) or _extract_workday_req_key(orig_u or "")
                        if pass_mode == "by_url":
                            g_key = wreq or uc or dk
                        else:
                            g_key = nk or uc or dk
                        groups.setdefault(g_key, []).append(r_tup)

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
    with sqlite3.connect(DB_PATH) as conn:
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

        # Purge any Glassdoor entries as requested
        conn.execute("DELETE FROM jobs WHERE ats LIKE '%glassdoor%' OR ats LIKE '%Glassdoor%' OR company LIKE '%Glassdoor%'")
        # Purge any retail/store/clinic/field entries
        RETAIL_EXCLUSION_TERMS = [
            "Store Manager", "Cashier", "Barista", "Warehouse Associate", "Retail Associate",
            "Assistant Store", "Shift Supervisor", "Store Operations", "Retail Store",
            "Field Service", "Technician", "Hourly", "Sales Associate", "Branch Manager",
            "Restaurant", "Clinic Manager", "Facility Manager", "Custodial", "Driver",
            "Material Handler", "Forklift", "Call Center", "Data Center Technician",
            "Culinary", "Hotel", "Valet"
        ]
        for term in RETAIL_EXCLUSION_TERMS:
            conn.execute("DELETE FROM jobs WHERE lower(title) LIKE ?", (f"%{term.lower()}%",))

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

def get_config() -> dict:
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute("SELECT value FROM app_state WHERE key = 'config'").fetchone()
        if row:
            saved = json.loads(row[0])
            merged = {**DEFAULT_CONFIG, **saved}
            existing_pids = {p["id"] for p in merged.get("profiles", [])}
            for def_p in DEFAULT_CONFIG.get("profiles", []):
                if def_p["id"] not in existing_pids:
                    merged.setdefault("profiles", []).append(def_p)

            # Auto-merge any missing role_keywords and exclude_keywords
            saved_role_kws = list(merged.get("role_keywords", []))
            changed = False
            for rk in DEFAULT_CONFIG.get("role_keywords", []):
                if rk not in saved_role_kws:
                    saved_role_kws.append(rk)
                    changed = True
            merged["role_keywords"] = saved_role_kws

            saved_ex_kws = list(merged.get("exclude_keywords", []))
            for ek in DEFAULT_CONFIG.get("exclude_keywords", []):
                if ek not in saved_ex_kws:
                    saved_ex_kws.append(ek)
                    changed = True
            merged["exclude_keywords"] = saved_ex_kws

            if changed:
                conn.execute("INSERT OR REPLACE INTO app_state (key, value) VALUES ('config', ?)", (json.dumps(merged),))
            return merged
        save_config(DEFAULT_CONFIG)
        return DEFAULT_CONFIG

def save_config(cfg: dict):
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("INSERT OR REPLACE INTO app_state (key, value) VALUES ('config', ?)", (json.dumps(cfg),))

def save_meta(meta: dict):
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("INSERT OR REPLACE INTO app_state (key, value) VALUES ('last_meta', ?)", (json.dumps(meta),))

def get_meta() -> dict:
    with sqlite3.connect(DB_PATH) as conn:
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
    with sqlite3.connect(DB_PATH) as conn:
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
            wreq = _extract_workday_req_key(uc) or _extract_workday_req_key(u_orig_c)
            led_entry = ledger["by_norm_key"].get(nk)
            url_statuses = {ledger["by_url"].get(k) for k in (uc, u_orig_c, wreq) if k}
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
                        posted_at, posted_display, has_exact_time, description, resume_catered, original_url
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    dedup_key, j.get("profile_id"), j.get("profile_name"), comp_str,
                    j.get("sub_brand", ""), j.get("tier"), tit_str, j.get("role_track"),
                    j.get("seniority"), j.get("work_mode"), j.get("location"), j.get("salary_min", 0),
                    j.get("salary_max", 0), j.get("salary_display"), j.get("fit_score", 50),
                    j.get("matched_skills", ""), url_str, j.get("ats"), initial_status, now_iso,
                    j.get("posted_at", now_iso), j.get("posted_display", f"Today, {datetime.now().strftime('%I:%M %p').lstrip('0')}"),
                    1 if j.get("has_exact_time") else 0, j.get("description", ""), initial_catered,
                    j.get("original_url") or url_str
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
    sync_persistent_applied_ledger()
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        # Order by posted_at DESC (most recent first) by default
        rows = conn.execute("SELECT * FROM jobs ORDER BY posted_at DESC, first_seen DESC").fetchall()
        jobs_list = []
        for r in rows:
            d = dict(r)
            if d.get("posted_at"):
                _, dynamic_disp, has_time = parse_posted_date(d["posted_at"])
                d["posted_display"] = dynamic_disp
                d["has_exact_time"] = 1 if has_time else 0
            jobs_list.append(d)
        return jobs_list

def update_job_status(dedup_key: str, status: str):
    with sqlite3.connect(DB_PATH) as conn:
        cur_cols = {r[1] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
        if "original_url" not in cur_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN original_url TEXT")
        row = conn.execute("SELECT company, title, url, coalesce(resume_catered, 0), coalesce(original_url, '') FROM jobs WHERE dedup_key = ?", (dedup_key,)).fetchone()
        conn.execute("UPDATE jobs SET status = ? WHERE dedup_key = ?", (status, dedup_key))
        if row:
            target_nk = _make_norm_job_key(row[0] or "", row[1] or "")
            target_uc = _clean_url_for_ledger(row[2] or "")
            target_orig = _clean_url_for_ledger(row[4] or "")
            target_wreq = _extract_workday_req_key(target_uc) or _extract_workday_req_key(target_orig)
            all_rows = conn.execute("SELECT dedup_key, company, title, url, coalesce(original_url, '') FROM jobs").fetchall()
            for r_dk, r_comp, r_tit, r_url, r_orig in all_rows:
                if r_dk == dedup_key:
                    continue
                r_nk = _make_norm_job_key(r_comp or "", r_tit or "")
                r_uc = _clean_url_for_ledger(r_url or "")
                r_orig_c = _clean_url_for_ledger(r_orig or "")
                r_wreq = _extract_workday_req_key(r_uc) or _extract_workday_req_key(r_orig_c)
                if (
                    (target_nk and r_nk == target_nk)
                    or (target_uc and r_uc in (target_uc, target_orig))
                    or (target_orig and r_orig_c in (target_uc, target_orig))
                    or (target_wreq and r_wreq == target_wreq)
                ):
                    conn.execute("UPDATE jobs SET status = ? WHERE dedup_key = ?", (status, r_dk))
        if row and status in ("APPLIED", "HIDDEN"):
            record_job_in_persistent_ledger(
                company=row[0] or "",
                title=row[1] or "",
                url=row[2] or "",
                status=status,
                resume_catered=1 if status == "APPLIED" else int(row[3] or 0),
                original_url=row[4] or "",
            )

def update_resume_catered(dedup_key: str):
    now_iso = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(DB_PATH) as conn:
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
    with sqlite3.connect(DB_PATH) as conn:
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
        with sqlite3.connect(DB_PATH, isolation_level=None) as vconn:
            vconn.execute("VACUUM")
    except Exception:
        pass
    return {"status": "ok", "deleted": deleted_count, "remaining": remaining_count}
