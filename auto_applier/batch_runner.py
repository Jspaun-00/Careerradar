import argparse
import json
import os
import sqlite3
from typing import Any, Dict, List

from playwright_fillers import (
    AutoApplierEngine,
    detect_ats_type,
    fetch_greenhouse_api_schema,
    parse_greenhouse_slug_and_id,
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
RADAR_DB_PATH = os.path.abspath(os.path.join(BASE_DIR, "..", "career_radar_v4.db"))


def fetch_candidate_jobs(limit_per_ats: int = 1, min_fit_score: int = 80) -> List[Dict[str, Any]]:
    """
    Reads high-matching unapplied ('NEW') jobs from career_radar_v4.db in strictly
    READ-ONLY mode so the live Career Radar database is never modified or locked.
    Automatically skips expired Greenhouse postings via fast API check.
    """
    uri = f"file:{RADAR_DB_PATH}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    selected: List[Dict[str, Any]] = []
    for domain in ("greenhouse.io", "lever.co", "ashbyhq.com"):
        cur.execute(
            """
            SELECT dedup_key, company, title, location, url, fit_score, role_track, status, resume_catered
            FROM jobs
            WHERE url LIKE ?
              AND status = 'NEW'
              AND fit_score >= ?
            ORDER BY fit_score DESC, first_seen DESC
            LIMIT ?
            """,
            (f"%{domain}%", min_fit_score, max(limit_per_ats * 8, 10))
        )
        rows = [dict(r) for r in cur.fetchall()]
        added = 0
        for row in rows:
            if domain == "greenhouse.io":
                slug, jid = parse_greenhouse_slug_and_id(row["url"])
                if slug and jid:
                    is_live, _, _ = fetch_greenhouse_api_schema(slug, jid)
                    if not is_live:
                        continue
            selected.append(row)
            added += 1
            if added >= limit_per_ats:
                break

    conn.close()
    return selected


def run_prototype_suite(limit_per_ats: int = 1, include_anduril_embed_test: bool = True) -> List[Dict[str, Any]]:
    jobs = fetch_candidate_jobs(limit_per_ats=limit_per_ats)

    if include_anduril_embed_test:
        # Also include an active Anduril Greenhouse job to test corporate redirect -> universal embed handling
        jobs.append({
            "dedup_key": "test_anduril_embed",
            "company": "Anduril Industries",
            "title": "Technical Program Manager",
            "location": "Costa Mesa, CA",
            "url": "https://boards.greenhouse.io/andurilindustries/jobs/4802172007",
            "fit_score": 95,
            "track": "Technical PM (TPM)",
            "status": "NEW"
        })

    engine = AutoApplierEngine(headless=True, dry_run=True)
    results: List[Dict[str, Any]] = []

    print(f"=== LAUNCHING MULTI-ATS AUTO-APPLIER PROTOTYPE ({len(jobs)} JOBS) ===")
    for idx, j in enumerate(jobs, 1):
        ats = detect_ats_type(j["url"])
        print(f"\n[{idx}/{len(jobs)}] ({ats.upper()}) {j['company']} — {j['title']}")
        print(f"  URL: {j['url']}")
        rep = engine.apply_to_job(
            url=j["url"],
            company=j["company"],
            job_title=j["title"]
        )
        print(f"  Status       : {rep['status']} ({rep['duration_sec']}s)")
        print(f"  Final URL    : {rep['final_url']}")
        print(f"  Resume Used  : {os.path.basename(rep['resume_pdf'] or '')} [{rep['resume_source']}]")
        print(f"  Fields Filled: {len(rep['fields_filled'])}")
        for ff in rep["fields_filled"]:
            print(f"    ✓ [{ff['type']:12s}] {ff['label'][:45]:45s} -> {str(ff['value'])[:60]}")
        if rep["errors"]:
            print(f"  Errors ({len(rep['errors'])}):")
            for err in rep["errors"]:
                print(f"    ! {err}")
        if rep["screenshot_path"]:
            print(f"  Screenshot   : {rep['screenshot_path']}")
        results.append(rep)

    summary_path = os.path.join(BASE_DIR, "logs", "latest_suite_summary.json")
    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)

    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Career Radar Auto-Applier Prototype Runner")
    parser.add_argument("--limit", type=int, default=1, help="Jobs per ATS to test")
    args = parser.parse_args()
    run_prototype_suite(limit_per_ats=args.limit)
