"""
Answer audit: reads logs/run_history.json and flags application answers that look wrong or risky.

    .venv/bin/python auto_applier/answer_audit.py              # runs from the last 2 days
    .venv/bin/python auto_applier/answer_audit.py --days 7
    .venv/bin/python auto_applier/answer_audit.py --since 2026-12-17

Prints a report and writes it to logs/answer_audit_<date>.md. Read-only: it never changes an application.

Flags, most serious first:
  HIGH  answers that can disqualify or misstate your status (work authorization "No", a visa/OPT "Yes",
        relationships with employees, licenses, registrations, legal history, "I have not read / do not agree")
  MED   experience claims ("Do you have EHR experience?" -> Yes) whose topic appears nowhere in your record,
        essays written into yes/no or short-answer boxes, a STAR story pasted into an unrelated field,
        nationality/citizenship not American, a start date that disagrees with the profile
  LOW   model-picked answers worth a glance
"""
import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

RUNS_PATH = os.path.join(HERE, "logs", "run_history.json")
STORIES_PATH = os.path.join(HERE, "star_stories_bank.json")

POLAR = re.compile(r"^\s*(?:do|have|are|will|would|can|did|were|has|is there)\s+(?:you|anyone|any)\b", re.I)
YES_IS_RISKY = re.compile(
    r"familial|romantic|intimate|relationship|relative|family member|household member|close connection|shared financial|"
    r"licen[sc]e|registration|finra|series \d|optional practical training|\bopt\b|\bcpt\b|stem extension|f-1|h-1b|j-1|"
    r"convicted|felony|criminal|pending charge|misdemeanor|terminated|asked to resign|disciplin|investigation|subject of|debarred|"
    r"non-compet|non-solicit|restrictive covenant|"
    r"previously (?:worked|employed|applied)|worked (?:for|at)|current or former|ever been (?:employed|an? )|recruitment process|"
    r"interviewed|applied (?:to|for|at|with)|assigned to work|contractor|government official|sanction|"
    r"sponsorship|visa support|immigration support|served in|military|armed forces|national guard|reserve",
    re.I)
NO_IS_RISKY = re.compile(r"authori[sz]ed to work|authori[sz]ation to work|eligible to work|legally (?:authori|eligible|able)|"
                         r"right to work|at least 18|18 years|over the age", re.I)
NEGATED_PICK = re.compile(r"\b(?:i have not read|i haven't read|have not read|do not agree|don't agree|disagree|i do not consent|"
                          r"i don't consent|do not acknowledge|not read)\b", re.I)
SHORT_FIELD = re.compile(r"^\s*(?:nationality|citizenship|country|state|city|zip|postal|phone|email|name|first name|last name|"
                         r"company|current company|title|current title|salary|compensation|start date|notice|linkedin|website)\b", re.I)


def _load_runs():
    with open(RUNS_PATH, "r", encoding="utf-8") as f:
        h = json.load(f)
    return h if isinstance(h, list) else (h.get("runs") or [])


def _story_openings():
    try:
        with open(STORIES_PATH, "r", encoding="utf-8") as f:
            bank = json.load(f)
    except Exception:
        return []
    items = bank if isinstance(bank, list) else (bank.get("stories") or list(bank.values()) if isinstance(bank, dict) else [])
    out = []
    for st in items:
        if not isinstance(st, dict):
            continue
        for k in ("star_narrative", "situation", "result", "task", "action", "story", "text"):
            v = str(st.get(k) or "").strip()
            if len(v) > 40:
                out.append(v[:45].lower())
    return out


def review_context(qe=None):
    """What check_answer needs about the candidate: the record corpus, the experience helpers, the start date."""
    ctx = {"corpus": "", "is_exp": None, "in_record": None, "start": "", "openings": _story_openings()}
    try:
        import question_engine as qm
        qe = qe or qm.QuestionEngine()
        ctx.update(corpus=qm._candidate_corpus(qe.profile), is_exp=qm._is_experience_claim, in_record=qm._topic_in_record)
        ctx["start"] = str(qe.answer_question(label="What is your earliest start date?", field_type="text", options=None,
                                              company="", job_title="", required=True) or "")
    except Exception as e:  # the checks still run without the engine, minus the record checks
        print(f"(answer audit: question engine unavailable, skipping record checks: {e})")
    return ctx


def check_answer(label: str, val: str, ctx: dict):
    """Flags for one answer: a list of (severity, kind, why). kind tells a fixer which way is safe:
    risky_yes (should be No), auth_no (should be Yes), negated_pick (pick the affirming option), or a MED review kind."""
    out = []
    label, val = str(label or "").strip(), str(val or "").strip()
    low, vlow = label.lower(), val.lower()
    if not label or not val:
        return out
    if re.search(r"text messages?|\bsms\b|marketing|newsletter|stay up to date|job alerts", low):
        return out  # contact preferences are a choice, not a right or wrong answer
    polar = bool(POLAR.match(label))
    undertaking = re.search(r"\b(?:willing to|consent to|agree to|able to|submit to|comply with)\b", low)
    experience_q = re.search(r"\b(?:experience|familiar|managing|manage|worked (?:at|for|with|in) an? )\b", low)
    drivers = re.search(r"drivers?'?s?'? licen[sc]e", low)
    visa_q = re.search(r"\bvisa\b|h-?1b|sponsor|immigration|\brequire\b|\bneed\b", low)
    if polar and vlow.startswith("yes") and YES_IS_RISKY.search(low) and not NO_IS_RISKY.search(low) and not undertaking and not experience_q and not drivers:
        out.append(("HIGH", "risky_yes", "Yes to a question where Yes is usually untrue or disqualifying"))
    elif polar and vlow.startswith("no") and NO_IS_RISKY.search(low) and not visa_q:
        out.append(("HIGH", "auth_no", "No to a work-authorization / eligibility question"))
    if NEGATED_PICK.search(vlow):
        out.append(("HIGH", "negated_pick", "picked a 'have not read / do not agree' option"))
    is_exp, in_record = ctx.get("is_exp"), ctx.get("in_record")
    if is_exp and polar and vlow.startswith("yes") and is_exp(low) and not in_record(low, ctx.get("corpus", "")):
        out.append(("MED", "unsupported_experience", "experience claim whose topic is not in your record"))
    if polar and len(val) > 80 and not re.match(r"(?:yes|no)\b", vlow) and not re.search(r"\b(?:describe|explain|tell us|if (?:yes|so)|please (?:list|provide|share))\b", low):
        out.append(("MED", "essay_in_yes_no", "essay written into a yes/no question"))
    if SHORT_FIELD.match(low) and len(val) > 120:
        out.append(("MED", "essay_in_short_field", "essay written into a short-answer field"))
    openings = ctx.get("openings") or []
    if openings and len(val) > 60 and any(vlow.startswith(o) for o in openings):
        out.append(("MED", "story_pasted", "STAR story pasted verbatim (check it fits the question)"))
    if re.fullmatch(r"(?:your )?(?:nationality|citizenship|country of citizenship)\W*", low) and not re.search(r"americ|united states|u\.s\.|\busa?\b", vlow):
        out.append(("MED", "nationality", "nationality / citizenship is not American"))
    if re.search(r"\b(?:available|able|ready) to (?:start|begin)|when can you start|start date", low) and re.search(r"immediately|asap|right away", vlow):
        out.append(("MED", "start_date", f"start date says immediately; profile says {ctx.get('start') or 'two weeks notice'}"))
    return out


def audit(since: datetime):
    ctx = review_context()
    flags = []
    n_runs = 0
    for r in _load_runs():
        try:
            ts = datetime.fromisoformat(str(r.get("timestamp"))[:19])
        except ValueError:
            continue
        if ts < since:
            continue
        n_runs += 1
        where = f"{ts:%m-%d %H:%M} {r.get('company', '')} — {r.get('job_title', '')} [{r.get('status', '')}]"
        for f in r.get("fields_filled") or []:
            label = str(f.get("label") or "").strip()
            val = str(f.get("value") or "").strip()
            src = str(f.get("source") or "")
            if not label or f.get("type") == "file" or src == "profile" and not POLAR.match(label):
                continue
            found = check_answer(label, val, ctx)
            for sev, kind, why in found:
                flags.append((sev, where, label, val, src, why))
            if not found and src in ("ollama", "ollama_fallback", "vision"):
                flags.append(("LOW", where, label, val, src, "picked by the local model"))
    return n_runs, flags


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=float, default=2.0)
    ap.add_argument("--since", help="YYYY-MM-DD (overrides --days)")
    ap.add_argument("--quiet-low", action="store_true", help="leave out LOW flags")
    a = ap.parse_args()
    since = datetime.fromisoformat(a.since) if a.since else datetime.now() - timedelta(days=a.days)
    n_runs, flags = audit(since)
    order = {"HIGH": 0, "MED": 1, "LOW": 2}
    flags.sort(key=lambda x: (order[x[0]], x[1]))
    if a.quiet_low:
        flags = [x for x in flags if x[0] != "LOW"]
    counts = {s: sum(1 for x in flags if x[0] == s) for s in order}
    lines = [f"# Answer audit since {since:%Y-%m-%d %H:%M}", "",
             f"{n_runs} application runs checked: {counts['HIGH']} high, {counts['MED']} medium, {counts['LOW']} low.", ""]
    cur = None
    for sev, where, label, val, src, why in flags:
        if sev != cur:
            lines += ["", f"## {sev}", ""]
            cur = sev
        lines.append(f"- **{where}** · {why}\n  - Q: {label[:200]}\n  - A ({src or '?'}): {val[:200]}")
    report = "\n".join(lines) + "\n"
    out = os.path.join(HERE, "logs", f"answer_audit_{datetime.now():%Y-%m-%d}.md")
    try:
        with open(out, "w", encoding="utf-8") as f:
            f.write(report)
    except OSError:
        out = None
    print(report)
    if out:
        print(f"(saved to {out})")


if __name__ == "__main__":
    main()
