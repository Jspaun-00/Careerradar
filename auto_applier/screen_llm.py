"""
Screening-question answerer (2026-12-23): understands the question instead of matching keywords.

For a discrete screening question (Yes/No, a select, or "how many years"), a local reasoning model reads the question
and the owner-approved fact sheet (fact_sheet.json) and returns:
  intent     - what kind of question it is (adverse history, affiliation, work authorization, experience, ...)
  yes_means  - what a "Yes" would assert about the candidate (catches reversed wording: "not through an agency")
  fact       - the fact-sheet text that decides it, quoted
  answer     - the exact option (or a number / short text)
  certain    - false when the fact sheet does not decide it

Code then checks the answer is one of the page's options and the quoted fact really is in the fact sheet.
Results are cached by question + options, so a question seen before costs nothing.
"""
import hashlib
import json
import os
import re
import threading
import time
import urllib.request
from typing import Any, Dict, List, Optional

BASE = os.path.dirname(os.path.abspath(__file__))
FACT_SHEET_PATH = os.path.join(BASE, "fact_sheet.json")
CACHE_PATH = os.path.join(BASE, "logs", "screen_cache.json")
OLLAMA_URL = "http://127.0.0.1:11434/api/chat"
MODEL = os.environ.get("CR_SCREEN_MODEL", "qwen3:8b")

INTENTS = ("ADVERSE_HISTORY", "AFFILIATION", "AUTH_STATUS", "SPONSORSHIP", "RESTRICTION", "EXPERIENCE", "CREDENTIAL",
           "LOGISTICS", "COMPENSATION", "ACKNOWLEDGE", "REFERRAL_SOURCE", "DEMOGRAPHIC", "OTHER")
KNOCKOUT = {"ADVERSE_HISTORY", "AFFILIATION", "AUTH_STATUS", "SPONSORSHIP", "RESTRICTION"}
# the profile settles these exactly (the model guessed "I don't wish to answer" on gender, 12-23 dev set)
RULE_OWNED = {"DEMOGRAPHIC", "REFERRAL_SOURCE", "ACKNOWLEDGE", "COMPENSATION"}

_lock = threading.Lock()
_cache: Optional[Dict[str, Any]] = None


def _fact_text() -> str:
    with open(FACT_SHEET_PATH, "r", encoding="utf-8") as f:
        fs = json.load(f)
    fs.pop("_about", None)
    return json.dumps(fs, indent=1, ensure_ascii=False)


def _norm(s: Any) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip().lower()


def _key(label: str, options: List[str], ftype: str, think: bool = False) -> str:
    raw = _norm(label) + "||" + "|".join(_norm(o) for o in options or []) + "||" + ("num" if ftype == "number" else "") + ("||think" if think else "")
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def _load_cache() -> Dict[str, Any]:
    global _cache
    if _cache is None:
        try:
            with open(CACHE_PATH, "r", encoding="utf-8") as f:
                _cache = json.load(f)
        except Exception:
            _cache = {}
        # entries from an older fact sheet are not reused
        ver = _fact_version()
        _cache = {k: v for k, v in _cache.items() if isinstance(v, dict) and v.get("fs") == ver}
    return _cache


def _fact_version() -> str:
    try:
        with open(FACT_SHEET_PATH, "rb") as f:
            return hashlib.sha256(f.read() + PROMPT.encode()).hexdigest()[:12]
    except Exception:
        return "none"


def _save_cache() -> None:
    try:
        tmp = CACHE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_cache, f)
        os.replace(tmp, CACHE_PATH)
    except Exception:
        pass


PROMPT = """You fill in ONE screening question on a job application for the candidate described by this fact sheet.
Use only the fact sheet. Never claim adverse history the fact sheet denies. Read the question's polarity carefully:
some questions are worded in reverse ("not through an agency", "have you never ...").

FACT SHEET:
{facts}

Experience questions: map the question's subject to the closest experience family. A subject counts as covered when a
family names it or plainly includes it (program, product and project management are one family; operations counts too).
Answer Yes to "N+ years" when that family's years >= N. For a "how many years" select, pick the option containing the
family's years. A subject the fact sheet lists under not_held, or that no family covers, gets No / the lowest option.
When a question lists several subjects ("A, B, and/or C", "A or B"), any one of them counts: use the family with the
MOST years among the subjects listed.
Work authorization or citizenship for any country other than the United States: the candidate does not have it.
When the subject carries a specific qualifier ("usage-based billing", "the majority in cloud security products",
"in food manufacturing"), the qualifier itself must be covered by the fact sheet, not just the general subject.
Location: the candidate lives in Austin, TX and is willing to relocate, commute, work onsite or hybrid anywhere in the U.S.
Step 1: does the question require that he ALREADY lives in a place ("are you located in X and able to...", "are you
currently based in the listed location")? Then the answer is Yes only if X is Austin; otherwise No.
Step 2: does it accept willingness ("located in X OR willing to relocate", "live in or plan to relocate to",
"willing to work out of our X office")? Then Yes; and when the options separate "I live here" from "I plan to
relocate", pick the relocate option (he lives in Austin, not there).
If the fact sheet genuinely does not decide the question, set certain to false.

Company: {company}
Question: {label}
Field type: {ftype}
Options: {options}

Intent meanings: ADVERSE_HISTORY = criminal, disciplinary, legal, enforcement, termination or denial record;
AFFILIATION = past/present ties to this employer, its staff, government, auditors, agencies; AUTH_STATUS = work
authorization, citizenship, U.S. person, clearance; SPONSORSHIP = visa sponsorship; RESTRICTION = non-compete or other
agreements; EXPERIENCE = skills, years, domains; CREDENTIAL = degrees, certifications, licenses; LOGISTICS = location,
relocation, onsite, travel, schedule, start date, language level; COMPENSATION = pay; ACKNOWLEDGE = consents, policies,
attestations; REFERRAL_SOURCE = how they heard, who referred them; DEMOGRAPHIC = gender, pronouns, race, ethnicity,
veteran, disability, sexual orientation, transgender, age bracket (voluntary self-identification).

Return JSON only:
{{"intent": one of {intents},
 "yes_means": "what answering Yes would assert about the candidate (or empty if not a yes/no question)",
 "fact": "a short exact quote from the fact sheet that decides the answer",
 "answer": "the exact option text from Options (or, with no options, the value to type)",
 "certain": true or false}}"""


_YN_LABEL = re.compile(r"^\W*(?:are|do|does|did|have|has|had|is|was|were|will|would|can|could|should|shall|may|might)\b"
                       r"|\((?:yes|y)\s*/\s*(?:no|n)\)", re.I)


def _eff_options(label: str, options: Optional[List[str]], ftype: str) -> List[str]:
    """The choices the model may give. A yes/no question whose options were not captured (Workday, radio groups) gets
    Yes/No: without them the model copied the prompt's "(none: free entry)" placeholder into the answer (backtest B015)."""
    opts = [o for o in (options or []) if str(o).strip()]
    if opts or ftype == "number" or re.search(r"how many|how long|what|which|please (?:list|describe|explain)", label or "", re.I):
        return opts
    return ["Yes", "No"] if _YN_LABEL.search(label or "") else []


def ask(label: str, options: Optional[List[str]] = None, ftype: str = "select", company: str = "",
        timeout: float = 60.0, use_cache: bool = True, think: bool = False) -> Optional[Dict[str, Any]]:
    """The model's reading of one screening question, checked; None when the model is unavailable."""
    options = _eff_options(label, options, ftype)
    k = _key(label, options, ftype, think)
    with _lock:
        cache = _load_cache()
        if use_cache and k in cache:
            hit = dict(cache[k]["r"])
            # re-check with the current rules: a cached reading must pass today's option / shape checks too (H100)
            hit = _check(hit, options, _fact_text(), ftype, label) if hit.get("answer") is not None else hit
            hit["cached"] = True
            hit["_label"] = label[:400]
            return hit
    facts = _fact_text()
    prompt = PROMPT.format(facts=facts, company=company or "the employer", label=label.strip()[:1200], ftype=ftype,
                           options=json.dumps(options[:40], ensure_ascii=False) if options else "(none: free entry)",
                           intents=list(INTENTS))
    body = json.dumps({"model": MODEL, "messages": [{"role": "user", "content": prompt}], "format": "json",
                       "stream": False, "think": think, "keep_alive": "10m",
                       "options": {"temperature": 0, "seed": 7, "num_predict": 3000 if think else 300, "num_ctx": 6144}}).encode()
    t0 = time.time()
    try:
        req = urllib.request.Request(OLLAMA_URL, data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = json.loads(resp.read().decode("utf-8"))["message"]["content"]
        r = json.loads(raw)
    except Exception:
        return None
    r = _check(r, options, facts, ftype, label)
    r["_label"] = label[:400]
    r["secs"] = round(time.time() - t0, 2)
    with _lock:
        cache = _load_cache()
        cache[k] = {"r": {kk: vv for kk, vv in r.items() if kk != "secs"}, "fs": _fact_version(), "label": label[:200]}
        _save_cache()
    return r


def _check(r: Dict[str, Any], options: List[str], facts: str, ftype: str = "select", label: str = "") -> Dict[str, Any]:
    out = {
        "intent": str(r.get("intent") or "OTHER").upper().strip(),
        "yes_means": str(r.get("yes_means") or "")[:300],
        "fact": str(r.get("fact") or "")[:400],
        "answer": str(r.get("answer") or "").strip(),
        "certain": r.get("certain") is True or str(r.get("certain")).lower() == "true",
    }
    if out["intent"] not in INTENTS:
        out["intent"] = "OTHER"
    if options:
        exact = [o for o in options if _norm(o) == _norm(out["answer"])]
        if not exact:
            exact = [o for o in options if _norm(out["answer"]) and (_norm(out["answer"]) in _norm(o) or _norm(o) in _norm(out["answer"]))]
        if len(exact) == 1:
            out["answer"] = exact[0]
        else:
            out["certain"] = False
            out["problem"] = "answer is not one of the options"
            out["invalid"] = True
    else:
        # free entry: a number field takes a number; anything else a short plain value, never prompt text
        a = out["answer"]
        wants_number = ftype == "number" or bool(re.search(r"\bhow (?:many|long|much)\b", label or "", re.I))
        bad = (wants_number and not re.search(r"\d", a)) or (ftype == "number" and _num(a) is None) or len(a) > 80 or "\n" in a \
            or bool(re.search(r"free entry|^\(?\s*none\s*[:)]", a, re.I))
        if bad:
            out["certain"] = False
            out["problem"] = "answer is not a valid value for this field"
            out["invalid"] = True
    # the quoted fact must really be in the fact sheet (loose: 3+ of its words in order, case-insensitive)
    q = _norm(out["fact"]).strip('"')
    if q and q not in _norm(facts):
        words = re.findall(r"[a-z0-9&/+-]{3,}", q)
        if not words or sum(1 for w in words if w in _norm(facts)) < max(1, int(0.8 * len(words))):
            out["fact_verified"] = False
        else:
            out["fact_verified"] = True
    else:
        out["fact_verified"] = bool(q)
    return out


# ---------------------------------------------------------------------------------------------------------------
# Gate used by the question engine (2026-12-23)
# ---------------------------------------------------------------------------------------------------------------
GATE_ENABLED = os.environ.get("CR_SCREEN_GATE", "1") != "0"
_SCREEN_SKIP_SOURCES = {"profile", "identity", "essay"}


def _num(x: Any) -> Optional[float]:
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*", str(x or ""))
    return float(m.group(1)) if m else None


def agree(a: Any, b: Any) -> bool:
    if not str(a or "").strip() or not str(b or "").strip():
        return False
    na, nb = _num(a), _num(b)
    if na is not None and nb is not None:
        return abs(na - nb) <= 1
    x, y = _norm(a), _norm(b)
    return x == y or x.startswith(y) or y.startswith(x)


def is_screening(label: str, options: Optional[List[str]], ftype: str) -> bool:
    """Discrete questions (options / select / radio) and "how many years" questions. Free text stays with the engine."""
    if options:
        return True
    return ftype in ("select", "radio", "combobox", "number") or bool(re.search(r"how many years|years of experience", label or "", re.I))


_CONFIRM_NEG = re.compile(r"\b(?:confirm|certify|attest|verify|affirm|acknowledge|declare)\w*\b[^?.]{0,30}?\b(?:that )?(?:you|i)\b[^?.]{0,25}?"
                          r"\b(?:have|has|are|am|were|was|had|do|did)\b(?:\s+\w+)?\s+(?:no|not|never|none)\b"
                          # "Confirm that no employer has ever terminated you for cause" (fresh F002)
                          r"|\b(?:confirm|certify|attest|verify|affirm|declare)\w*\b(?:\s+that)?\s+(?:no|none of|neither)\b")
_REPORTING_VERB = re.compile(r"\b(?:confirm|certif|attest|affirm|state|declare|agree|acknowledge|verif|says?|indicate)\w*\s*$")
_NEGATED = re.compile(r"\b(?:no|not|never|none|nothing|without|free of|clean)\b|\bn't\b")


def _adverse_required(r: Optional[Dict[str, Any]], options: Optional[List[str]]) -> Optional[str]:
    """For an adverse-history Yes/No question: the option that says the candidate has NO such record. None when the
    question is not that kind, or the options are not Yes/No."""
    if not r or r.get("intent") != "ADVERSE_HISTORY":
        return None
    opts = [o for o in (options or []) if str(o).strip()]
    yes = next((o for o in opts if _norm(o).startswith("yes")), None)
    no = next((o for o in opts if _norm(o).startswith("no")), None)
    if not (yes and no):
        return None
    q = _norm(r.get("_label"))
    # grammar, not topic: "confirm / certify / attest / verify (that) you have no / never / not ..." -> Yes = clean record
    if q and _CONFIRM_NEG.search(q):
        return yes
    ym = _norm(r.get("yes_means"))
    if not ym:
        return None
    # a negation inside a relative clause does not make Yes the clean answer: "has a conflict of interest that they
    # have NOT disclosed" (fresh F016); a complement clause does: "confirms that they have NO pending charges"
    m = re.search(r"\b(?:that|which|who|whom|why|where|because|whether|if)\b", ym)
    if m and not _REPORTING_VERB.search(ym[:m.start()]):
        ym = ym[:m.start()]
    return yes if _NEGATED.search(ym) else no


def gate(rule_answer: Optional[str], label: str, options: Optional[List[str]], ftype: str, company: str):
    """(answer, verdict). verdict: 'agree' | 'think=rule' | 'think=fast' | 'think only' | 'staged' | 'off'.
    On 'staged' the caller leaves the field for the owner (the job goes to Staged)."""
    if os.environ.get("CR_SCREEN_GATE", "1") == "0":
        return rule_answer, "off"
    rule = rule_answer if (rule_answer and not str(rule_answer).startswith("__")) else None
    options = _eff_options(label, options, ftype)
    fast = ask(label, options, ftype, company, think=False, timeout=25.0)
    if fast is None:
        return rule_answer, "off"  # model unavailable: the engine's answer, as before
    if fast["intent"] in RULE_OWNED and rule:
        return rule_answer, "rule-owned"  # EEO, referral source, consents, pay: read straight from the profile
    fast_ans = fast["answer"] if (fast["certain"] and fast["answer"]) else None
    # Adverse history: the answer must never assert a record the candidate does not have. Derived from the model's
    # own reading of what "Yes" asserts ("confirm you have NO pending charges" -> Yes asserts none -> Yes).
    must = _adverse_required(fast, options)
    if must:
        cands = [x for x in (rule, fast_ans) if x]
        if any(agree(x, must) for x in cands) and not any(not agree(x, must) for x in cands):
            return (rule_answer if rule and agree(rule, must) else must), "adverse-safe"
        deep = ask(label, options, ftype, company, think=True, timeout=90.0)
        dm = _adverse_required(deep, options) if deep else None
        if dm and agree(dm, must):
            return must, "adverse-safe(think)"
        return None, "staged"
    if rule and fast_ans and agree(rule, fast_ans):
        return rule_answer, "agree"
    deep = ask(label, options, ftype, company, think=True, timeout=90.0)
    deep_ans = deep["answer"] if (deep and deep["certain"] and deep["answer"]) else None
    if rule and deep_ans and agree(deep_ans, rule):
        return rule_answer, "think=rule"
    if fast_ans and deep_ans and agree(deep_ans, fast_ans):
        return fast_ans, "think=fast"
    if not rule and not fast_ans and deep_ans:
        return deep_ans, "think only"
    if rule and fast.get("invalid") and (deep is None or deep.get("invalid")):
        return rule_answer, "rule (model output invalid)"  # no valid opinion against the rule (backtest B015)
    return None, "staged"
