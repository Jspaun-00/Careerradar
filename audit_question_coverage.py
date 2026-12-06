"""Scan the application questions of NEW/SAVED jobs before applying, and report which ones auto-apply cannot answer.

For every Greenhouse, Ashby and Lever job in the feed, the public form definition is fetched (no login, no
browser) and every question is run through the QuestionEngine offline: Ollama, Gemini and the network are off,
and a temporary copy of qa_memory.json is used so nothing is learned. Each question gets the source the live
apply would use: rule, memory, essay, llm (would ask Ollama), guess, needs_human.

Questions answered by rule or memory are safe. The rest are where applies go wrong or stop, so the report ranks
them by how many jobs ask them: adding a rule or a memory answer for the top ones covers the most jobs.

    .venv/bin/python3 audit_question_coverage.py [--limit N] [--refresh] [--ats greenhouse,ashby,lever]

Writes auto_applier/logs/question_coverage.json (per-job readiness plus the ranked gaps) and
auto_applier/logs/question_coverage.md. Fetched forms are cached for 7 days in question_scan_cache.json.
"""
import argparse
import html
import json
import os
import re
import shutil
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Dict, List, Optional
from unittest.mock import patch

ROOT = os.path.dirname(os.path.abspath(__file__))
AA = os.path.join(ROOT, "auto_applier")
sys.path.insert(0, AA)
sys.path.insert(0, ROOT)
DB = os.path.join(ROOT, "career_radar_v4.db")
LOGS = os.path.join(AA, "logs")
CACHE = os.path.join(LOGS, "question_scan_cache.json")
OUT_JSON = os.path.join(LOGS, "question_coverage.json")
OUT_MD = os.path.join(LOGS, "question_coverage.md")
CACHE_TTL = 7 * 86400
UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131 Safari/537.36"}

# Fields the filler handles from the profile or by uploading a file; not questions.
_SKIP_TYPES = {"file", "input_file"}
_SAFE = ("rule", "memory")


def _get(url: str, data: Optional[bytes] = None, headers: Optional[Dict[str, str]] = None, timeout: int = 20) -> str:
    req = urllib.request.Request(url, data=data, headers=dict(UA, **(headers or {})))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def _strip_html(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


# ---------- form fetchers: each returns [{label, type, options, required, description}] ----------

def _gh_type(t: str) -> str:
    return {"input_text": "text", "textarea": "textarea", "multi_value_single_select": "select",
            "multi_value_multi_select": "checkbox", "input_hidden": "hidden"}.get(t, t)


def fetch_greenhouse(url: str, company: str) -> List[Dict[str, Any]]:
    from playwright_fillers import parse_greenhouse_slug_and_id
    slug, jid = parse_greenhouse_slug_and_id(url, company)
    if not slug or not jid:
        raise ValueError("no greenhouse board/id")
    d = json.loads(_get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{jid}?questions=true"))
    out = []
    groups = list(d.get("questions") or []) + list(d.get("location_questions") or [])
    for c in d.get("compliance") or []:
        groups += c.get("questions") or []
    for q in groups:
        for f in q.get("fields") or []:
            out.append({"label": q.get("label") or "", "type": _gh_type(f.get("type", "")),
                        "options": [v.get("label", "") for v in f.get("values") or []],
                        "required": bool(q.get("required")), "description": _strip_html(q.get("description") or "")})
            break  # one field per question (resume upload has a text twin)
    for q in (d.get("demographic_questions") or {}).get("questions") or []:
        out.append({"label": q.get("label") or "", "type": "checkbox" if q.get("type") == "multi_value_multi_select" else "select",
                    "options": [a.get("label", "") for a in q.get("answer_options") or []],
                    "required": bool(q.get("required")), "description": ""})
    return out


_ASHBY_Q = ("query ApiJobPosting($organizationHostedJobsPageName: String!, $jobPostingId: String!) { jobPosting("
            "organizationHostedJobsPageName: $organizationHostedJobsPageName, jobPostingId: $jobPostingId) { applicationForm {"
            " sections { title fieldEntries { ... on FormFieldEntry { id field isRequired } } } } } }")


def _ashby_type(t: str) -> str:
    return {"String": "text", "LongText": "textarea", "Boolean": "select", "ValueSelect": "select",
            "MultiValueSelect": "checkbox", "File": "file", "Email": "text", "Phone": "text", "Number": "number",
            "Date": "text", "Location": "text", "SocialLink": "text"}.get(t, t.lower())


_ASHBY_LOCK = threading.Lock()


def fetch_ashby(url: str, company: str) -> List[Dict[str, Any]]:
    m = re.search(r"jobs\.ashbyhq\.com/([^/?#]+)/([0-9a-f-]{36})", url, re.I)
    if not m:
        raise ValueError("no ashby org/id")
    body = json.dumps({"operationName": "ApiJobPosting", "query": _ASHBY_Q,
                       "variables": {"organizationHostedJobsPageName": urllib.request.unquote(m.group(1)), "jobPostingId": m.group(2)}})
    d = None
    with _ASHBY_LOCK:  # Ashby rate-limits hard (429): one request at a time, with backoff
        for wait in (0, 5, 15, 40):
            time.sleep(wait or 0.4)
            try:
                d = json.loads(_get("https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiJobPosting", body.encode(), {"Content-Type": "application/json"}))
                break
            except urllib.error.HTTPError as e:
                if e.code != 429 or wait == 40:
                    raise
    jp = (d.get("data") or {}).get("jobPosting")
    if not jp:
        raise ValueError("ashby posting gone")
    out = []
    for sec in (jp.get("applicationForm") or {}).get("sections") or []:
        for e in sec.get("fieldEntries") or []:
            f = e.get("field") or {}
            if isinstance(f, str):
                f = json.loads(f)
            t = _ashby_type(f.get("type", ""))
            opts = [v.get("label", "") for v in f.get("selectableValues") or []]
            if f.get("type") == "Boolean":
                opts = ["Yes", "No"]
            out.append({"label": f.get("title") or "", "type": t, "options": opts,
                        "required": bool(e.get("isRequired")), "description": _strip_html(f.get("descriptionHtml") or f.get("description") or "")})
    return out


def fetch_lever(url: str, company: str) -> List[Dict[str, Any]]:
    m = re.search(r"(https://jobs(?:\.eu)?\.lever\.co/[^/?#]+/[0-9a-f-]{36})", url, re.I)
    if not m:
        raise ValueError("no lever posting")
    page = _get(m.group(1) + "/apply")
    out = []
    for tag in re.findall(r"<input[^>]*name=\"cards\[[^\]]+\]\[baseTemplate\]\"[^>]*>", page):
        v = re.search(r'value="([^"]*)"', tag)
        if not v:
            continue
        card = json.loads(html.unescape(v.group(1)))
        for f in card.get("fields") or []:
            t = {"multiple-choice": "select", "dropdown": "select", "multiple-select": "checkbox",
                 "text": "text", "textarea": "textarea", "file-upload": "file"}.get(f.get("type", ""), f.get("type", ""))
            out.append({"label": f.get("text") or "", "type": t, "options": [o.get("text", "") for o in f.get("options") or []],
                        "required": bool(f.get("required")), "description": f.get("description") or ""})
    for name, label in (("eeo[gender]", "Gender"), ("eeo[race]", "Race"), ("eeo[veteran]", "Veteran status")):
        sel = re.search(r'<select[^>]*name="' + re.escape(name) + r'"[^>]*>(.*?)</select>', page, re.S)
        if sel:
            opts = [_strip_html(o) for o in re.findall(r"<option[^>]*>(.*?)</option>", sel.group(1), re.S)]
            out.append({"label": label, "type": "select", "options": [o for o in opts if o and not o.lower().startswith("select")],
                        "required": False, "description": ""})
    return out


def fetch_workable(url: str, company: str) -> List[Dict[str, Any]]:
    """apply.workable.com/<account>/j/<SHORTCODE>: the public form definition (/api/v1/jobs/<code>/form)."""
    m = re.search(r"apply\.workable\.com/(?:[^/]+/)?j/([0-9A-F]{6,})", url, re.I)
    if not m:
        raise ValueError("no workable shortcode")
    sections = json.loads(_get(f"https://apply.workable.com/api/v1/jobs/{m.group(1)}/form"))
    out = []
    tmap = {"text": "text", "email": "text", "phone": "text", "paragraph": "textarea", "multiple": "select",
            "dropdown": "select", "boolean": "select", "date": "text", "numeric": "text", "number": "text", "file": "file",
            "checkbox": "checkbox"}
    for sec in sections if isinstance(sections, list) else [sections]:
        for f in sec.get("fields") or []:
            t = f.get("type", "")
            if t in ("group",):        # education / experience repeaters: filled from the resume
                continue
            opts = [o.get("value") or o.get("body") or o.get("name") or "" for o in (f.get("choices") or f.get("options") or [])]
            if t == "multiple" and not f.get("singleOption", True):
                t = "checkbox"
            if t == "boolean" and not opts:
                opts = ["Yes", "No"]
            out.append({"label": _strip_html(f.get("label") or f.get("id") or ""), "type": tmap.get(t, t), "options": opts,
                        "required": bool(f.get("required")), "description": ""})
    return out


def fetch_recruitee(url: str, company: str) -> List[Dict[str, Any]]:
    """<slug>.recruitee.com/o/<offer>: the offer's open_questions from the board's public offers feed."""
    m = re.search(r"https?://([a-z0-9-]+)\.recruitee\.com/o/([^/?#]+)", url, re.I)
    if not m:
        raise ValueError("no recruitee offer")
    offers = json.loads(_get(f"https://{m.group(1)}.recruitee.com/api/offers/")).get("offers", [])
    offer = next((o for o in offers if o.get("slug") == m.group(2)), None)
    if not offer:
        raise ValueError("offer no longer listed")
    out = []
    for q in offer.get("open_questions") or []:
        kind = q.get("kind", "")
        if kind in ("infobox", "info"):      # information text, not a question
            continue
        opts = [o.get("body", "") for o in q.get("open_question_options") or []]
        t = {"string": "text", "text": "textarea", "single_choice": "select", "multi_choice": "checkbox",
             "boolean": "select", "date": "text", "number": "text", "file": "file"}.get(kind, kind)
        if kind == "boolean" and not opts:
            opts = ["Yes", "No"]
        out.append({"label": _strip_html(q.get("body") or ""), "type": t, "options": opts, "required": bool(q.get("required")),
                    "description": ""})
    return out


FETCHERS = {"greenhouse": fetch_greenhouse, "ashby": fetch_ashby, "lever": fetch_lever,
            "workable": fetch_workable, "recruitee": fetch_recruitee}


def ats_of(url: str, ats_col: str) -> Optional[str]:
    low = (url or "").lower()
    if "ashbyhq.com" in low:
        return "ashby"
    if "lever.co" in low:
        return "lever"
    if "greenhouse" in low or "gh_jid=" in low or "greenhouse" in (ats_col or "").lower():
        return "greenhouse"
    if "apply.workable.com" in low:
        return "workable"
    if ".recruitee.com/o/" in low:
        return "recruitee"
    return None


# ---------- classification ----------

def classify_all(jobs_forms: List[Dict[str, Any]]) -> None:
    """Fill q['answer'] and q['source'] for every question, offline."""
    tmpdir = tempfile.mkdtemp(prefix="qcov_")
    mem = os.path.join(tmpdir, "qa_memory.json")
    shutil.copy(os.path.join(AA, "qa_memory.json"), mem)
    try:
        with patch.object(socket.socket, "connect", side_effect=OSError("offline audit")), \
             patch("urllib.request.urlopen", side_effect=OSError("offline audit")), \
             patch.dict(os.environ, {"GEMINI_API_KEY": "", "CAREER_RADAR_NO_NOTIFY": "1"}), patch("time.sleep"):
            import question_engine as qe_mod
            import ollama_helper as oh
            calls = {"llm": False, "essay": False}

            def _llm(*a, **k):
                calls["llm"] = True
                return "__LLM__"

            def _essay(self, *a, **k):
                calls["essay"] = True
                return "__ESSAY__"

            with patch.object(oh, "ensure_ollama_running", return_value=False), \
                 patch.object(oh, "ask_ollama_question_fallback", side_effect=_llm), \
                 patch.object(qe_mod.QuestionEngine, "generate_custom_essay_with_backoff", _essay):
                qe = qe_mod.QuestionEngine(memory_path=mem)
                for jf in jobs_forms:
                    for q in jf.get("questions") or []:
                        if q["type"] in _SKIP_TYPES or q["type"] == "hidden" or not q["label"].strip():
                            q["source"] = "skip"
                            continue
                        calls["llm"] = calls["essay"] = False
                        try:
                            a = qe.answer_question(label=q["label"], field_type=q["type"], options=q["options"],
                                                   company=jf["company"], job_title=jf["title"], required=q["required"],
                                                   description=q.get("description") or "")
                        except TypeError:
                            a = qe.answer_question(label=q["label"], field_type=q["type"], options=q["options"],
                                                   company=jf["company"], job_title=jf["title"], required=q["required"])
                        except Exception as e:
                            a, q["error"] = None, type(e).__name__
                        src = getattr(qe, "_last_answer_source", "deterministic")
                        if calls["essay"] or src == "essay":
                            s = "essay"
                        elif calls["llm"] or src == "ollama_fallback":
                            s = "llm"
                        elif src == "memory":
                            s = "memory"
                        elif src == "fallback_guess":
                            s = "guess"
                        elif src == "needs_human" or a in (None, "", "__NEEDS_LIVE_OPTIONS__"):
                            s = "needs_human" if q["required"] else "blank_optional"
                        elif q["type"] in ("text", "number") and a in ("Not applicable", "10") and q["required"]:
                            s = "default_text"  # generic filler for a required text box with no rule
                        else:
                            s = "rule"
                        q["answer"] = a if isinstance(a, str) else (json.dumps(a) if a is not None else None)
                        q["source"] = s
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _norm(label: str) -> str:
    s = re.sub(r"[*:\s]+$", "", (label or "").strip().lower())
    return re.sub(r"\s+", " ", s)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="only scan this many jobs")
    ap.add_argument("--refresh", action="store_true", help="ignore the cache")
    ap.add_argument("--ats", default="greenhouse,ashby,lever,workable,recruitee")
    ap.add_argument("--statuses", default="NEW,SAVED")
    args = ap.parse_args()
    want = set(args.ats.split(","))
    statuses = args.statuses.split(",")

    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    rows = con.execute(f"SELECT dedup_key, company, title, url, original_url, ats, fit_score FROM jobs WHERE status IN ({','.join('?' * len(statuses))})"
                       " ORDER BY fit_score DESC", statuses).fetchall()
    jobs = []
    for k, company, title, url, orig, ats_col, fit in rows:
        u = orig or url or ""
        a = ats_of(u, ats_col) or ats_of(url or "", ats_col)
        if a in want:
            jobs.append({"dedup_key": k, "company": company or "", "title": title or "", "url": u, "ats": a, "fit": fit})
    if args.limit:
        jobs = jobs[: args.limit]

    os.makedirs(LOGS, exist_ok=True)
    try:
        cache = json.load(open(CACHE))
    except Exception:
        cache = {}
    now = time.time()

    def work(j):
        c = cache.get(j["url"])
        if c and not args.refresh and now - c.get("at", 0) < CACHE_TTL and "429" not in str(c.get("error")):
            return j, c.get("questions"), c.get("error")
        try:
            return j, FETCHERS[j["ats"]](j["url"], j["company"]), None
        except Exception as e:
            return j, None, f"{type(e).__name__}: {str(e)[:120]}"

    with ThreadPoolExecutor(6) as ex:
        results = list(ex.map(work, jobs))
    for j, qs, err in results:
        cache[j["url"]] = {"at": now if j["url"] not in cache or args.refresh or now - cache[j["url"]].get("at", 0) >= CACHE_TTL else cache[j["url"]]["at"],
                           "questions": qs, "error": err}
        j["questions"] = [dict(q) for q in (qs or [])]
        j["error"] = err
    from json_store import atomic_write_json
    atomic_write_json(CACHE, cache)

    scanned = [j for j in jobs if j["questions"]]
    classify_all(scanned)

    # aggregate: one row per distinct question wording
    agg: Dict[str, Dict[str, Any]] = {}
    per_job = []
    for j in scanned:
        gaps = []
        for q in j["questions"]:
            if q.get("source") in (None, "skip"):
                continue
            n = _norm(q["label"])
            a = agg.setdefault(n, {"label": q["label"].strip(), "jobs": 0, "required_jobs": 0, "sources": Counter(),
                                   "types": Counter(), "options": q["options"][:8], "answers": Counter(), "companies": set()})
            a["jobs"] += 1
            a["required_jobs"] += int(q["required"])
            a["sources"][q["source"]] += 1
            a["types"][q["type"]] += 1
            a["answers"][str(q.get("answer"))[:60]] += 1
            a["companies"].add(j["company"])
            if q["required"] and q["source"] not in _SAFE + ("blank_optional",):
                gaps.append({"label": q["label"][:160], "source": q["source"], "answer": str(q.get("answer"))[:80]})
        per_job.append({"dedup_key": j["dedup_key"], "company": j["company"], "title": j["title"], "ats": j["ats"], "url": j["url"],
                        "questions": sum(1 for q in j["questions"] if q.get("source") not in (None, "skip")),
                        "ready": not any(g["source"] in ("needs_human", "guess", "llm") for g in gaps),
                        "fully_rule_based": not gaps, "gaps": gaps})

    def risk(a):
        s = a["sources"]
        return s["needs_human"] + s["guess"] + s["llm"] + s["default_text"]

    ranked = sorted((a for a in agg.values() if risk(a)), key=lambda a: (-risk(a), -a["jobs"]))
    total_q = sum(sum(a["sources"].values()) for a in agg.values())
    src_tot = Counter()
    for a in agg.values():
        src_tot.update(a["sources"])

    report = {
        "generated": datetime.now().isoformat(timespec="seconds"),
        "jobs_considered": len(jobs), "jobs_scanned": len(scanned),
        "fetch_errors": Counter((j["error"] or "").split(":")[0] for j in jobs if j["error"]),
        "by_ats": {a: {"jobs": sum(1 for j in per_job if j["ats"] == a), "ready": sum(1 for j in per_job if j["ats"] == a and j["ready"]),
                       "fully_rule_based": sum(1 for j in per_job if j["ats"] == a and j["fully_rule_based"])} for a in sorted(want)},
        "question_sources": dict(src_tot), "distinct_questions": len(agg), "question_instances": total_q,
        "top_gaps": [{"label": a["label"][:300], "jobs": a["jobs"], "required_jobs": a["required_jobs"], "sources": dict(a["sources"]),
                      "types": dict(a["types"]), "options": a["options"], "answers": dict(a["answers"].most_common(3)),
                      "companies": sorted(a["companies"])[:12]} for a in ranked[:150]],
        "jobs": per_job,
    }
    atomic_write_json(OUT_JSON, report)

    ready = sum(1 for j in per_job if j["ready"])
    full = sum(1 for j in per_job if j["fully_rule_based"])
    lines = [f"# Question coverage — {report['generated']}", "",
             f"Jobs scanned: {len(scanned)} of {len(jobs)} (fetch errors: {dict(report['fetch_errors'])})",
             f"Ready (no required question left to a guess, Ollama or a human): **{ready}**; fully rule/memory-answered: **{full}**",
             f"Question instances: {total_q} ({len(agg)} distinct). Sources: {dict(src_tot.most_common())}", "",
             "| ATS | jobs | ready | fully rule-based |", "|---|---|---|---|"]
    lines += [f"| {a} | {v['jobs']} | {v['ready']} | {v['fully_rule_based']} |" for a, v in report["by_ats"].items()]
    lines += ["", "## Questions to cover next (by jobs affected)", "", "| jobs | req | sources | question | sample answer |", "|---|---|---|---|---|"]
    for a in ranked[:60]:
        lbl = a["label"].replace("|", "/").replace("\n", " ")[:140]
        lines.append(f"| {a['jobs']} | {a['required_jobs']} | {dict(a['sources'])} | {lbl} | {next(iter(a['answers']), '')[:40].replace('|', '/')} |")
    open(OUT_MD, "w").write("\n".join(lines) + "\n")
    print("\n".join(lines[:9]))
    print(f"\nTop gaps written to {OUT_MD}")


if __name__ == "__main__":
    main()
