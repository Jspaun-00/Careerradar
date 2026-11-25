import sqlite3
import json
import hashlib
import re
from datetime import datetime, timezone
from taxonomy import DEFAULT_CONFIG

DB_PATH = "career_radar_v4.db"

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
    with sqlite3.connect(DB_PATH) as conn:
        for j in jobs:
            norm_title = _normalize_title_for_dedup(j.get("title", ""))
            raw_id = f"{j.get('profile_id')}_{j.get('company')}_{norm_title}".lower()
            dedup_key = hashlib.sha256(raw_id.encode()).hexdigest()[:24]
            existing = conn.execute(
                "SELECT ats, url, description, salary_min, salary_max, salary_display, status FROM jobs WHERE dedup_key = ?",
                (dedup_key,)
            ).fetchone()
            if not existing:
                conn.execute("""
                    INSERT INTO jobs (
                        dedup_key, profile_id, profile_name, company, sub_brand, tier, title,
                        role_track, seniority, work_mode, location, salary_min, salary_max,
                        salary_display, fit_score, matched_skills, url, ats, status, first_seen,
                        posted_at, posted_display, has_exact_time, description
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'NEW', ?, ?, ?, ?, ?)
                """, (
                    dedup_key, j.get("profile_id"), j.get("profile_name"), j.get("company"),
                    j.get("sub_brand", ""), j.get("tier"), j.get("title"), j.get("role_track"),
                    j.get("seniority"), j.get("work_mode"), j.get("location"), j.get("salary_min", 0),
                    j.get("salary_max", 0), j.get("salary_display"), j.get("fit_score", 50),
                    j.get("matched_skills", ""), j.get("url"), j.get("ats"), now_iso,
                    j.get("posted_at", now_iso), j.get("posted_display", f"Today, {datetime.now().strftime('%I:%M %p').lstrip('0')}"),
                    1 if j.get("has_exact_time") else 0, j.get("description", "")
                ))
                new_count += 1
            else:
                old_ats = existing[0] or ""
                # Upgrade to direct ATS if old record was from an aggregator (LinkedIn/Indeed/JobSpy)
                should_upgrade_ats = (not _is_direct_ats(old_ats)) and _is_direct_ats(j.get("ats", ""))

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
                                    salary_display = case when ? then ? else salary_display end
                    WHERE dedup_key = ?
                """, (
                    j.get("posted_at"), j.get("posted_display"), 1 if j.get("has_exact_time") else 0,
                    should_upgrade_ats, j.get("description", ""), j.get("description", ""),
                    up_url, up_ats,
                    should_upgrade_salary, new_sal_min,
                    should_upgrade_salary, new_sal_max,
                    should_upgrade_salary, j.get("salary_display"),
                    dedup_key
                ))
    return new_count

def list_jobs() -> list:
    from evaluator import parse_posted_date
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
        row = conn.execute("SELECT url FROM jobs WHERE dedup_key = ?", (dedup_key,)).fetchone()
        conn.execute("UPDATE jobs SET status = ? WHERE dedup_key = ?", (status, dedup_key))
        if row and row[0] and status in ("APPLIED", "HIDDEN"):
            conn.execute("UPDATE jobs SET status = ? WHERE url = ?", (status, row[0]))

def update_resume_catered(dedup_key: str):
    now_iso = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("UPDATE jobs SET resume_catered = 1, resume_catered_at = ? WHERE dedup_key = ?", (now_iso, dedup_key))

def clear_jobs_db(keep_saved: bool = True) -> dict:
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        if keep_saved:
            cursor.execute("DELETE FROM jobs WHERE (status NOT IN ('SAVED', 'APPLIED')) AND coalesce(resume_catered, 0) = 0")
        else:
            cursor.execute("DELETE FROM jobs")
        deleted_count = cursor.rowcount
        conn.commit()
        remaining_count = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    try:
        with sqlite3.connect(DB_PATH, isolation_level=None) as vconn:
            vconn.execute("VACUUM")
    except Exception:
        pass
    return {"status": "ok", "deleted": deleted_count, "remaining": remaining_count}
