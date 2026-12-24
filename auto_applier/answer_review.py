"""
Pre-submit answer review: the last check before an application is sent. It never waits for a person.

Reads the questions and answers the applier filled on this form (or this Workday step), then:
  1. the keyword checks (answer_audit.check_answer) flag answers that are usually wrong or disqualifying;
  2. the local 7B model (qwen2.5vl:7b, text only) reads every question and answer against the candidate's facts
     and lists the ones it thinks are wrong. One call, a few seconds; skipped if Ollama is not running.

What happens to a flagged answer:
  - keyword flag (with or without the model): re-answer with the question engine; if that is still flagged,
    switch to the safe direction (risky Yes -> No, work-authorization No -> Yes, "I have not read" -> the affirming option).
  - model flag only: never on protected questions (work authorization, visa, relationships, legal history, licenses,
    EEO, consents, contact preferences). Elsewhere: use the question engine's answer if it now differs; if the engine
    has no answer, the local model picks from the real options with the reviewer's note. Free text is never rewritten.
  - every replacement must be one of the page's options (when known) and must pass the keyword checks.
Then the application continues. Everything is recorded in report["answer_review"] and apply_events.jsonl.
"""
import json
import re
import time
import urllib.request
from typing import Any, Callable, Dict, List, Optional

import answer_audit

REVIEW_MODEL = "qwen2.5vl:7b"
OLLAMA_URL = "http://127.0.0.1:11434/api/generate"

PROTECTED = re.compile(
    r"authori[sz]|eligible to work|right to work|sponsor|visa|immigration|citizen|\bopt\b|optional practical|\bcpt\b|"
    r"relationship|relative|family|familial|household|spouse|romantic|"
    r"criminal|convict|felony|misdemeanor|charge|arrest|terminated|disciplin|investigation|"
    r"licen[sc]|finra|registration|clearance|"
    r"gender|race|ethnic|hispanic|latino|veteran|disab|pronoun|sexual orientation|transgender|lgbt|"
    r"consent|privacy|text message|\bsms\b|age\b|18 years|date of birth",
    re.I)

SAFE_TARGET = {"risky_yes": "No", "auth_no": "Yes", "negated_pick": "Yes"}
# Answers nobody's rule stands behind: the local model (or vision) picked them. Only these may be changed on the
# reviewer model's word alone; on Dec 17's 77 applications the model flagged 35% of answers, mostly correct ones.
GUESS_SOURCES = {"ollama", "ollama_fallback", "vision", "guess", "fallback", "fallback_guess"}


def _norm(v: Any) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip().lower()


def model_review(pairs: List[Dict[str, Any]], company: str, job_title: str, timeout: float = 12.0) -> Optional[Dict[int, Dict[str, str]]]:
    """{index: {"why", "correct"}} for the answers the local model thinks are wrong; None if it is unavailable or too slow."""
    if not pairs:
        return {}
    try:
        from ollama_helper import candidate_facts_compact
        facts = candidate_facts_compact()
    except Exception:
        return None
    lines = []
    for i, p in enumerate(pairs, 1):
        opts = f"\n   Options: {json.dumps(p['options'][:12])}" if isinstance(p.get("options"), list) and p.get("options") else ""
        lines.append(f"{i}. Q: {p['label'][:260]}\n   A: {str(p['value'])[:200]}{opts}")
    prompt = (
        f"{facts}\n\nCompany: {company}\nRole: {job_title}\n\n"
        "Below are the questions and answers filled in on this candidate's job application. List every answer that is "
        "factually wrong for this candidate, contradicts the facts above, claims something the facts do not support, or "
        "does not answer the question asked. Be strict about yes/no questions on relationships, licenses, visas, legal "
        "history and work authorization. Do not list answers that are correct.\n\n"
        + "\n".join(lines)
        + "\n\nReturn JSON only: {\"problems\": [{\"n\": <number>, \"why\": \"...\", \"correct\": \"<the right answer, or an option>\"}]}"
    )
    body = json.dumps({"model": REVIEW_MODEL, "prompt": prompt, "format": "json", "stream": False,
                       "options": {"temperature": 0, "num_predict": 700}}).encode("utf-8")
    try:
        req = urllib.request.Request(OLLAMA_URL, data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = json.loads(resp.read().decode("utf-8")).get("response", "{}")
        problems = json.loads(raw).get("problems") or []
    except Exception:
        return None
    out: Dict[int, Dict[str, str]] = {}
    for p in problems if isinstance(problems, list) else []:
        try:
            n = int(p.get("n"))
        except Exception:
            continue
        if 1 <= n <= len(pairs):
            out[n - 1] = {"why": str(p.get("why") or "")[:200], "correct": str(p.get("correct") or "")[:120]}
    return out


def _engine_answer(qe, item: Dict[str, Any], company: str, job_title: str):
    """(answer, is_rule): the question engine's answer now, and whether a rule (not a model guess) produced it."""
    opts = item.get("options") or None
    try:
        ans = qe.answer_question(item["label"], item.get("ftype") or "select", opts, company, job_title, required=True)
    except Exception:
        return None, False
    if ans is None or str(ans).startswith("__") or str(ans).strip() == "":
        return None, False
    is_rule = str(getattr(qe, "_last_answer_source", "") or "").lower() not in GUESS_SOURCES
    if opts:
        return qe.match_option(str(ans), opts), is_rule
    return str(ans), is_rule


def decide(item: Dict[str, Any], kw: List[tuple], model_note: Optional[Dict[str, str]], qe, ctx: dict,
           company: str, job_title: str) -> Optional[str]:
    """The replacement answer for a flagged item, or None to leave it as it is."""
    current, opts = item.get("value"), item.get("options") or None
    discrete = bool(opts) or item.get("ftype") in ("select", "radio")

    def acceptable(v: Optional[str]) -> bool:
        if not v or _norm(v) == _norm(current):
            return False
        if opts and v not in opts:
            return False
        return not any(sev == "HIGH" for sev, _k, _w in answer_audit.check_answer(item["label"], v, ctx))

    high = [k for sev, k, _w in kw if sev == "HIGH"]
    med = [k for sev, k, _w in kw if sev == "MED"]
    if high and high[0] == "risky_yes" and re.search(r"\b(?:applied|interviewed)\b", item["label"], re.I):
        try:  # "Have you previously applied to EarnIn?": Yes is true when the ledger holds an earlier application there
            from question_engine import _applied_elsewhere_at
            if _applied_elsewhere_at(company, job_title):
                return None
        except Exception:
            pass
    if high:
        eng, eng_is_rule = _engine_answer(qe, item, company, job_title)
        if eng is not None and eng_is_rule:
            if _norm(eng) != _norm(current):
                # the rules answer differently from what is on the form (e.g. a rule was fixed since): the rules win
                return eng if (not opts or eng in opts) else None
            if not model_note:
                return None  # the rules stand by this answer and the model does not object: keep it, it is logged
        elif acceptable(eng):
            return eng
        target = SAFE_TARGET.get(high[0])
        if not target:
            return None
        safe = qe.match_option(target, opts) if opts else (target if discrete or len(str(current)) <= 12 else None)
        return safe if acceptable(safe) else None

    if not model_note or not discrete:
        return None  # free text is never rewritten
    if "unsupported_experience" in med:
        # both the record check and the model doubt an experience claim: say No
        safe = qe.match_option("No", opts) if opts else "No"
        return safe if acceptable(safe) else None
    if PROTECTED.search(item["label"]) or str(item.get("source") or "").lower() not in GUESS_SOURCES or not opts:
        return None  # the model alone only revisits answers that were themselves model guesses
    try:
        from ollama_helper import ask_ollama_question_fallback
        hint = model_note.get("why", "")
        if model_note.get("correct"):
            hint += f" Suggested answer: {model_note['correct']}"
        pick = ask_ollama_question_fallback(label=f"{item['label']}\nA reviewer noted: {hint}", field_type="select",
                                            options=opts, company=company, job_title=job_title)
    except Exception:
        pick = None
    return pick if acceptable(pick) else None


def review_and_fix(items: List[Dict[str, Any]], apply_fn: Callable[[Dict[str, Any], str], bool], qe, report: Dict[str, Any],
                   company: str, job_title: str, use_model: bool = True) -> Dict[str, Any]:
    """
    items: [{"label", "value", "ftype": select|radio|text|textarea, "options": [...] or None, ...handle fields for apply_fn}]
    apply_fn(item, new_value) -> True when the form now shows new_value.
    Returns (and appends to report["answer_review"]) a summary of what was checked and changed.
    """
    t0 = time.time()
    items = [it for it in items if str(it.get("label") or "").strip() and str(it.get("value") or "").strip()]
    summary: Dict[str, Any] = {"checked": len(items), "keyword_flags": [], "model_flags": [], "changed": [], "kept": [], "secs": 0.0}
    if not items:
        return summary
    ctx = answer_audit.review_context(qe)
    kw_by_i = {i: answer_audit.check_answer(it["label"], it["value"], ctx) for i, it in enumerate(items)}
    model_by_i: Optional[Dict[int, Dict[str, str]]] = {}
    if use_model and not report.get("_review_model_off"):
        model_by_i = model_review(items, company, job_title)
        if model_by_i is None:  # unavailable or slow: don't pay for it again on this application
            report["_review_model_off"] = True
            model_by_i = {}
    summary["model_ran"] = bool(use_model) and not report.get("_review_model_off")
    for i, it in enumerate(items):
        kw_all = kw_by_i.get(i) or []
        kw = [f for f in kw_all if f[0] == "HIGH"]
        note = model_by_i.get(i)
        could_act = bool(kw) or bool(note and it.get("ftype") in ("select", "radio") and (
            any(f[1] == "unsupported_experience" for f in kw_all)
            or (not PROTECTED.search(it["label"]) and str(it.get("source") or "").lower() in GUESS_SOURCES)))
        if could_act and not it.get("options") and callable(it.get("load_options")):
            try:
                it["options"] = it["load_options"]() or None  # e.g. open a dropdown to read its real choices
            except Exception:
                it["options"] = None
        if kw:
            summary["keyword_flags"].append({"label": it["label"][:120], "value": str(it["value"])[:80], "why": kw[0][2]})
        if note:
            summary["model_flags"].append({"label": it["label"][:120], "value": str(it["value"])[:80], "why": note.get("why", "")})
        if not kw and not note:
            continue
        new = decide(it, kw + ([f for f in kw_all if f[0] == "MED"] if note else []), note, qe, ctx, company, job_title)
        entry = {"label": it["label"][:120], "from": str(it["value"])[:80], "by": "keyword" if kw else "model",
                 "why": (kw[0][2] if kw else note.get("why", ""))[:160]}
        ok = False
        if new is not None:
            try:
                ok = bool(apply_fn(it, new))
            except Exception as e:
                entry["error"] = str(e)[:120]
        if ok:
            entry["to"] = str(new)[:80]
            summary["changed"].append(entry)
            report.setdefault("warnings", []).append(f"Answer review changed '{it['label'][:70]}' from '{str(it['value'])[:40]}' to '{str(new)[:40]}' ({entry['by']}).")
            for f in report.get("fields_filled") or []:
                if f.get("label") == it.get("report_label", it["label"]) and str(f.get("value")) == str(it["value"]):
                    f["value"], f["source"] = new, "answer_review"
        else:
            entry["proposed"] = str(new)[:80] if new is not None else None
            summary["kept"].append(entry)
    summary["secs"] = round(time.time() - t0, 1)
    report.setdefault("answer_review", []).append(summary)
    try:
        import apply_events
        if summary["changed"] or summary["keyword_flags"] or summary["model_flags"]:
            apply_events.record("answer_review", company=company, title=job_title, checked=summary["checked"],
                                changed=summary["changed"], kept=summary["kept"], secs=summary["secs"])
    except Exception:
        pass
    return summary
