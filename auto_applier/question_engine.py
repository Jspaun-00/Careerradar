import json
import json
try:
    from json_store import atomic_write_json, load_json
except ImportError:
    from auto_applier.json_store import atomic_write_json, load_json
try:
    import persona
except ImportError:
    from auto_applier import persona
try:
    import eeo_match
except ImportError:
    from auto_applier import eeo_match
import os
import random
import re
import html as html_mod
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROFILE_PATH = os.path.join(BASE_DIR, "applicant_profile.json")
MEMORY_PATH = os.path.join(BASE_DIR, "qa_memory.json")
STAR_STORIES_PATH = os.path.join(BASE_DIR, "star_stories_bank.json")

PROMPT_INJECTION_PATTERNS = [
    re.compile(r"(?i)(?:ignore|disregard|forget|override)\s+(?:all\s+)?(?:previous|prior|above|system)\s+(?:instructions|prompts|rules|directions).*?(?:\.|\n|$)"),
    re.compile(r"(?i)(?:if\s+you\s+are\s+an?\s+(?:ai|llm|language\s+model|bot|automated\s+agent)|as\s+an\s+ai\s+assistant).*?(?:\.|\n|$)"),
    re.compile(r"(?i)(?:must\s+)?(?:include|mention|write|insert)\s+the\s+(?:word|phrase)\s+['\"]?[a-z0-9_\-]+['\"]?\s+in\s+your\s+(?:response|answer|cover\s+letter|application).*?(?:\.|\n|$)"),
    re.compile(r"(?i)<\s*(?:span|div|p)[^>]*style\s*=\s*['\"][^'\"]*(?:font-size\s*:\s*0|display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0)[^'\"]*['\"][^>]*>.*?<\s*/\s*(?:span|div|p)\s*>", re.DOTALL),
]


def scrub_prompt_injection(text: str) -> str:
    """Strips invisible DOM prompt-injection traps and adversarial LLM instructions from job descriptions and field labels."""
    if not text:
        return ""
    cleaned = str(text)
    for pat in PROMPT_INJECTION_PATTERNS:
        cleaned = pat.sub(" ", cleaned)
    return re.sub(r"\s{2,}", " ", cleaned).strip()


# Answer sources that are guesses: record_learned_answer() never saves these to qa_memory.json.
GUESS_SOURCES = ("ollama_fallback", "fallback_guess")


def earliest_start_date(fmt: str = "%m/%d/%Y") -> str:
    """Two weeks from today, moved off a weekend to the following Monday."""
    future_dt = datetime.now() + timedelta(days=14)
    if future_dt.weekday() == 5:
        future_dt += timedelta(days=2)
    elif future_dt.weekday() == 6:
        future_dt += timedelta(days=1)
    return future_dt.strftime(fmt)


def company_matches(company: str, names=None) -> bool:
    """Whole-word match of a company name against prior employers ("Lawson" is not "aws").
    names defaults to persona.prior_employers()."""
    comp_low = (company or "").lower()
    names = persona.prior_employers() if names is None else names
    return any(re.search(r"\b" + re.escape(str(n).lower()) + r"\b", comp_low) for n in names if n)


_DECLINE_PHRASES = (
    "decline", "prefer not", "choose not", "don't wish", "don’t wish", "do not wish", "rather not",
    "not to answer", "not to disclose", "not to say", "not to self-identify", "not wish to",
)


def _is_decline_option(opt_low: str) -> bool:
    return any(p in opt_low for p in _DECLINE_PHRASES)


def _contains_term(hay: str, needle: str) -> bool:
    """needle in hay, but short needles (<= 3 chars) must be whole words."""
    if not needle:
        return False
    if len(needle) <= 3:
        return re.search(r"(?<![a-z0-9])" + re.escape(needle) + r"(?![a-z0-9])", hay) is not None
    return needle in hay


_OTHER_COUNTRY_RE = re.compile(
    r"\b(?:any|an|another|additional|second|dual)\b[^.?]{0,40}\b(?:other\s+)?(?:country|countries|citizenships?|nationality|nationalities)\b[^.?]{0,40}\bother\b"
    r"|\bany other (?:country|countries|location|locations|nationality|citizenship)\b"
    r"|\b(?:additional|second|dual|another) (?:citizenship|nationality|passport)\b"
    r"|\bother (?:citizenships?|nationalit(?:y|ies))\b"
)
_US_NAMES = ("united states of america", "united states", "usa", "us", "u.s.", "u.s.a.", "america")
_COUNTRY_WORDS = (
    "united states", "usa", "canada", "mexico", "brazil", "argentina", "uruguay", "chile", "colombia", "united kingdom", "uk",
    "ireland", "germany", "france", "spain", "portugal", "italy", "netherlands", "belgium", "switzerland", "austria", "poland",
    "sweden", "norway", "denmark", "finland", "india", "japan", "china", "singapore", "australia", "new zealand", "israel",
    "south korea", "korea", "philippines", "romania", "czech", "estonia", "ukraine", "turkey", "south africa", "afghanistan", "albania",
)


def _looks_like_country_list(options) -> bool:
    lows = [o.strip().lower() for o in options if o and o.strip()]
    if len(lows) < 3:
        return False
    hits = sum(1 for o in lows if any(o == w or o.startswith(w + " ") or o.startswith(w + ",") or o.startswith(w + " (") for w in _COUNTRY_WORDS) or o in _US_NAMES)
    return hits >= 3 and hits * 2 >= len(lows)


def _home_country_option(country: str, options):
    c = (country or "").strip().lower()
    names = _US_NAMES if c in _US_NAMES or c.startswith("united states") else (c,)
    for n in names:
        for o in options:
            ol = o.strip().lower()
            if ol == n or ol.startswith(n + " (") or ol.startswith(n + " -") or ol.startswith(n + ","):
                return o
    return None


_YN_LEAD = re.compile(r"^(?:are|is|do|does|did|have|has|will|would|can|could|should|if)\b")

_TZ_TOKENS = {
    "eastern": ("eastern", "et", "est", "edt", "america/new_york"),
    "central": ("central", "ct", "cst", "cdt", "america/chicago"),
    "mountain": ("mountain", "mt", "mst", "mdt", "america/denver"),
    "pacific": ("pacific", "pt", "pst", "pdt", "america/los_angeles"),
}
_US_STATE_TZ = {
    **{s: "eastern" for s in ("CT", "DE", "DC", "FL", "GA", "IN", "ME", "MD", "MA", "MI", "NH", "NJ", "NY", "NC", "OH", "PA", "RI", "SC", "VT", "VA", "WV", "KY")},
    **{s: "central" for s in ("AL", "AR", "IL", "IA", "KS", "LA", "MN", "MS", "MO", "NE", "ND", "OK", "SD", "TN", "TX", "WI")},
    **{s: "mountain" for s in ("AZ", "CO", "ID", "MT", "NM", "UT", "WY")},
    **{s: "pacific" for s in ("CA", "NV", "OR", "WA")},
}


_COMMON_ACRONYMS = {"US", "USA", "U", "S", "UK", "EU", "AI", "ML", "IT", "HR", "PM", "TPM", "OR", "AND", "I", "A", "II", "III", "IV", "LLC", "INC", "CEO", "VP", "KPI", "KPIS", "OKR", "OKRS", "B2B", "B2C", "SAAS", "API", "APIS", "PST", "EST", "CST", "NYC", "SF", "LA", "DC", "TX", "CA", "NY", "WA", "CO",
                     "BI", "CS", "CX", "UX", "UI", "PMO", "QA", "QBR", "QBRS", "GTM", "ROI", "SOP", "SOPS", "SLA", "SLAS", "CRM", "P&L", "PNL"}
_CORPUS_CACHE: Dict[str, Any] = {}
# Acronyms that name a credential: "Do you have a PMP?" asks about the certificate, not the knowledge.
_CREDENTIAL_ACRONYMS = {"PMP", "CAPM", "PGMP", "PFMP", "CSM", "CSPO", "PSM", "SAFE", "CISSP", "CISM", "CISA", "CPA", "CFA", "PE", "SHRM",
                        "PHR", "SPHR", "CCNA", "CCNP", "CPIM", "CSCP", "CLSSBB", "LSSBB", "ITIL", "CRISC"}


def _candidate_corpus(profile: Dict[str, Any]) -> str:
    """Lower-cased text of everything the candidate has documented: profile, STAR stories, knowledge bank."""
    try:
        mt = os.path.getmtime(STAR_STORIES_PATH) if os.path.exists(STAR_STORIES_PATH) else 0
    except OSError:
        mt = 0
    key = f"{id(profile)}:{mt}"
    if _CORPUS_CACHE.get("key") != key:
        parts = [json.dumps(profile)]
        try:
            with open(STAR_STORIES_PATH, "r", encoding="utf-8") as f:
                parts.append(f.read())
        except Exception:
            pass
        parts.append(str(persona.private("knowledge_bank_text") or ""))
        for o in _skill_orbit():
            parts.append(" ".join([str(o.get("area") or "")] + [str(a) for a in o.get("aliases") or []]))
        _CORPUS_CACHE.update(key=key, text=" ".join(parts).lower())
    return _CORPUS_CACHE["text"]


def _skill_orbit() -> List[Dict[str, Any]]:
    """Adjacent skills the candidate works with but that no job title names (persona_private.json "skill_orbit"):
    [{"area": "SQL", "aliases": [...], "years": 3 or null, "certified": false}]. Experience questions treat them
    as real experience; certification questions never do unless "certified" is true."""
    o = persona.private("skill_orbit")
    return [x for x in o if isinstance(x, dict)] if isinstance(o, list) else []


def _orbit_entry(phrases: List[str]) -> Optional[Dict[str, Any]]:
    for o in _skill_orbit():
        names = [str(o.get("area") or "").lower()] + [str(a).lower() for a in o.get("aliases") or []]
        if any(n and any(re.search(r"\b" + re.escape(n) + r"\b", p) or re.search(r"\b" + re.escape(p) + r"\b", n) for p in phrases) for n in names):
            return o
    return None


def _certification_corpus(profile: Dict[str, Any]) -> str:
    """Only credentials actually held: profile certifications plus orbit entries marked certified."""
    parts = [json.dumps(profile.get("certifications") or [])]
    parts += [" ".join([str(o.get("area") or "")] + [str(a) for a in o.get("aliases") or []]) for o in _skill_orbit() if o.get("certified") is True]
    return " ".join(parts).lower()


_FIRST_PERSON_NEG_RE = re.compile(
    r"^(?:i\s+(?:have|had|am|was|do|did)\s+(?:not|never)\b|i\s+(?:haven't|haven’t|hav\s*not|am\s+not|'m\s+not|’m\s+not|don't|don’t|didn't|didn’t|never)\b|"
    r"i've\s+never\b|i’ve\s+never\b|i'm\s+not\b|i’m\s+not\b|never\b|not\s+(?:a\s+)?(?:current|former|previous|an?\s+)?\s*(?:employee|contractor|worked|employed)\b)")


_TOPIC_STOP = set("""a an the and or of in on with for to from as at by your you do have has had any such similar including include like using use used experience
experiences hands hands-on handson working worked work directly direct personally been responsible responsibility responsibilities supporting support managing manage
building build role roles years year level levels relevant related least strong deep solid proven professional practical prior previous current currently other others
etc these those this that which who whom what where when how into within across both either via e.g eg i.e ie environment environments setting settings space industry
industries company companies organization organizations team teams products product tools tool systems system platforms platform workflows workflow process processes
data operations operational management program programs project projects day daily over beyond than more most well good able also manager managers director lead
specialist analyst owner needs need research creation cases case analysis full-time time full fast-paced
leading leadership led leads high-performing high-performance performing cross-functional large small complex multiple various
diverse global senior junior effective successful successfully key significant""".split())


_ENV_WORDS = set("""matrixed matrix fortune regulated highly startup start-up startups environment environments organization organizations
industry industries company companies fast-paced high-growth growth large small global enterprise scale scaling dynamic complex setting
settings corporate public private sector agency agencies firm firms""".split())
_GENERIC_AREA = set("""control controls strategy strategies planning analysis execution delivery services solutions function functions
initiatives initiative field fields area areas role roles position positions similar comparable equivalent minimum maximum least
administration implementation implementations compliance management operations platform platforms systems system support""".split())
_TOPIC_SYNONYMS = {
    "go-to-market": ("gtm", "go-to-market", "launch"), "gtm": ("gtm", "go-to-market"),
    "e-commerce": ("amazon", "fulfillment", "ecommerce", "e-commerce"), "ecommerce": ("amazon", "fulfillment", "e-commerce"),
    "transportation": ("middle mile", "logistics", "transport"), "logistics": ("middle mile", "fulfillment", "logistic"),
    "supply": ("fulfillment", "logistic", "middle mile", "supply"),
}


_OWNER_SKILL_FAMILY = (
    r"transformation|automat\w*|\bai\b|artificial intelligence|analytics|continuous improvement|process improvement|"
    r"lean\b|six sigma|change management|vendor management|supplier management|stakeholder management|stakeholder engagement|"
    r"risk management|budget management|program governance|governance|cross[- ]functional|\bkpis?\b|\bokrs?\b|"
    r"agile|scrum|operational excellence|strategic planning|business operations")
_QUAL_GENERIC = set("digital technology tech software online modern consumer".split())
# Owner rulings 2026-12-23 (option B): agentic AI 3 years; financial/budget skills 6 years; never worked in the
# financial-services industry (a function such as budgeting is not the industry)
_AGENTIC_RE = re.compile(r"agentic|\bai agents?\b|autonomous agents?|multi[- ]agent")
_FIN_INDUSTRY_RE = re.compile(r"financial[- ]services|financial (?:services )?(?:industry|sector)|financial institutions?|fintech|"
                              r"\bbanking\b|\bbanks?\b|capital markets|asset management|wealth management|investment management|"
                              r"insurance (?:industry|company|companies|carrier|sector)")
_FIN_SKILL_RE = re.compile(r"budget\w*|financial (?:management|planning|analysis|reporting|operations|acumen|modell?ing|forecast\w*|oversight|controls?)|"
                           r"\bfinance\b|p&l|profit (?:and|&) loss|forecasting|fp&a|cost management|cost control|quote[- ]to[- ]cash")


def _topic_absent(short_low: str, corpus: str, qualifier_only: bool = False) -> bool:
    """True only when NONE of the distinctive words of "experience in <topic>" (word stems, a few synonyms) appear in
    the candidate's record. Setting words ("matrixed organization", "startup environment") are no topic at all."""
    m = re.search(r"\b(?:experience|worked|working)\b(.*)", short_low)
    topic = m.group(1) if m else short_low
    if m and not re.search(r"[a-z]{3,}", re.sub(r"\b(?:in|with|as|a|an|the|do|you|have)\b", " ", topic)):
        topic = short_low[:m.start()]
        y = re.search(r"\byears?\b(?: of)?(.*)", topic)
        topic = y.group(1) if y else topic
    topic = re.split(r"\binvolving\b|\bsuch as\b|\bincluding\b|\be\.g\b|\(|\?", topic)[0]
    toks = [w for w in re.findall(r"[a-z][a-z0-9+#-]{2,}", topic) if w not in _TOPIC_STOP and not w.isdigit()]
    def stem(w: str) -> str:
        for suf in ("ations", "ation", "ings", "ing", "ions", "ion", "ers", "ors", "er", "or", "ed", "es", "s"):
            if w.endswith(suf) and len(w) - len(suf) >= 5:
                return w[:-len(suf)]
        return w
    found_any = False
    for i, w in enumerate(toks):
        if w in _ENV_WORDS or w in _GENERIC_AREA or (qualifier_only and w in _QUAL_GENERIC):
            continue
        found_any = True
        nxt = toks[i + 1] if i + 1 < len(toks) else ""
        # "export control": a word tied to a generic noun must appear as that phrase ("raw exports" is not export control)
        pat = r"\b" + re.escape(stem(w)) + (r"\w*\s+" + re.escape(stem(nxt)) if nxt in _GENERIC_AREA else "")
        if re.search(pat, corpus) or any(syn in corpus for syn in _TOPIC_SYNONYMS.get(w, ())):
            return False
    return found_any


def _EXP_NOT_STATUS(short_low: str) -> bool:
    """An experience question ("8-10+ years of experience in export control"), not a U.S.-person / citizenship status
    question that happens to mention ITAR or export control."""
    if re.search(r"u\.?s\.? person|protected individual|citizen|permanent resident|green card|1324b|asylee|refugee|national\b", short_low):
        return False
    return bool(re.search(r"\d+\+?\s*(?:-|to)?\s*\d*\+?\s*years?|years? of|experience (?:in|with|working)|familiar(?:ity)? with|knowledge of|background in", short_low))


def _is_experience_claim(short_low: str) -> bool:
    return bool(re.match(r"(?:do you have|have you|are you familiar|do you possess)\b", short_low)) and bool(
        re.search(r"\b(?:experience|worked as|worked on|worked in|worked with|familiar|used)\b", short_low))


def _topic_in_record(short_low: str, corpus: str) -> bool:
    """Is the subject of "Do you have experience with <topic>?" documented anywhere in the candidate's record?
    True when at least half of the topic's distinctive words appear (so adjacent areas still count)."""
    m = re.search(r"\b(?:experience|worked|familiar|background|exposure|knowledge|used|using)\b(.*)", short_low)
    topic = m.group(1) if m else short_low
    if not re.search(r"[a-z]{3,}", topic) and m:  # "Do you have Telehealth experience?": the topic comes first
        topic = short_low[:m.start()]
    words = [w for w in re.findall(r"[a-z][a-z0-9+#/-]{2,}", topic) if w not in _TOPIC_STOP]
    if not words:
        return True
    words = [w for w in words if not _SOFT_SKILL_RE.fullmatch(w)]  # soft skills every PM has (Humana "communicating ...")
    if not words:
        return True
    def known(w: str) -> bool:
        stem = w[:-1] if w.endswith("s") and len(w) > 4 else w
        if re.search(r"\b" + re.escape(stem), corpus) is not None:
            return True
        # "product-adjacent", "AI-driven": the hyphenated word counts when its head word is documented
        head, _, tail = w.partition("-")
        if tail not in ("adjacent", "driven", "based", "related", "focused", "oriented", "facing", "led", "centric", "enabled", "powered", "first"):
            return False
        return len(head) >= 2 and re.search(r"\b" + re.escape(head), corpus) is not None
    return sum(1 for w in words if known(w)) * 2 >= len(words)


_SOFT_SKILL_RE = re.compile(
    r"communicat\w*|prioriti\w*|competing|cross-functional(?:ly)?|crossfunctional|stakeholders?|collaborat\w*|leading|"
    r"influenc\w*|deadlines?|multitask\w*|multi-task\w*|interpersonal|verbal(?:ly)?|written|effectively|ambiguity|"
    r"organizational|presenting|alignment|driving|results|teams?|building|information|complex|competing|priorities|both|writing")
_SOFT_SKILL_STEMS = ("communicat", "priorit", "competing", "cross-functional", "crossfunctional", "stakeholder", "collaborat",
                     "leading", "influenc", "present", "complex", "multiple", "deadline", "problem", "solving", "ambigu",
                     "organiz", "multitask", "multi-task", "interpersonal", "written", "writing", "verbal", "oral", "detail", "change",
                     "effective", "inform")

US_STATES = ("alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut", "delaware", "florida",
             "georgia", "hawaii", "idaho", "illinois", "indiana", "iowa", "kansas", "kentucky", "louisiana", "maine",
             "maryland", "massachusetts", "michigan", "minnesota", "mississippi", "missouri", "montana", "nebraska",
             "nevada", "new hampshire", "new jersey", "new mexico", "new york", "north carolina", "north dakota", "ohio",
             "oklahoma", "oregon", "pennsylvania", "rhode island", "south carolina", "south dakota", "tennessee", "texas",
             "utah", "vermont", "virginia", "washington", "west virginia", "wisconsin", "wyoming", "district of columbia")


def _option_range(o: str, unit: int = 1):
    """(low, high) of a numeric option like "$150,000 - $175,000", "150k+", "Under $100K", "5-7 years",
    "10+ years"; None when the option has no number."""
    ol = html_mod.unescape(o).lower().replace(",", "")
    if unit >= 1 and re.search(r"\b(?:pln|eur|gbp|inr|chf|cad|aud|zł)\b|€|£|₹", ol):
        return None  # another currency: the USD target doesn't compare
    nums = []
    for m in re.finditer(r"\$?\s*(\d+(?:\.\d+)?)\s*(k|m)?\b", ol):
        v = float(m.group(1)) * (1000 if m.group(2) == "k" else 1000000 if m.group(2) == "m" else 1)
        nums.append(v)
    if not nums:
        return None
    if unit >= 1000:  # salary buckets: "150" next to a "$150,000" means thousands
        nums = [n * 1000 if n < 1000 else n for n in nums]
    if len(nums) >= 2:
        return (min(nums), max(nums))
    n = nums[0]
    if re.search(r"more than|greater than|\bover\b|\babove\b|>(?!=)", ol) and not re.search(r"or (?:more|above|greater|higher)|and (?:above|over|up)|\+|at least", ol):
        return (n + 1e-9, float("inf"))  # "More than 10 years" excludes 10
    if re.search(r"\+|>|and (?:above|over|up)|or (?:more|above|greater|higher)|at least", ol):
        return (n, float("inf"))
    if re.search(r"less than|under|below|up to|fewer|<|max", ol):
        return (0.0, n)
    return (n, n)


def pick_numeric_bucket(value: float, options: List[str], unit: int = 1) -> Optional[str]:
    """The option whose range holds `value`, else the nearest one. None when no option has a number."""
    best, best_d = None, None
    for o in options or []:
        r = _option_range(o, unit)
        if r is None:
            continue
        lo, hi = r
        d = 0.0 if lo <= value <= hi else min(abs(lo - value), abs(hi - value))
        if best_d is None or d < best_d or (d == 0 and best_d == 0 and lo == value):
            best, best_d = o, d  # on a boundary (10 in "5-10" and "10-15") the bracket that starts there wins
    return best


_EXP_GENERIC = {"technology", "technologies", "operations", "management", "development", "engineering", "systems", "tools", "and", "the", "of"}


def _experience_bracket(area: str, options: List[str], profile: Dict[str, Any]) -> Optional[str]:
    """Top bracket when the area matches a job title, the lowest non-zero bracket when it only appears in the
    candidate's record (stories, skills), and the zero bracket when it appears nowhere."""
    def lower_bound(o: str) -> Optional[float]:
        ol = o.lower()
        if re.search(r"\b(?:no|none|zero)\b|no prior|not applicable|n/a", ol):
            return 0.0
        if re.search(r"less than|under|<", ol):
            return 0.5
        nums = re.findall(r"\d+(?:\.\d+)?", ol)
        return float(nums[0]) if nums else None
    graded = [(lower_bound(o), o) for o in options if o and o.strip()]
    graded = [(b, o) for b, o in graded if b is not None]
    if len(graded) < 2:
        return None
    graded.sort(key=lambda x: x[0])
    titles = " ".join(str(r.get("title") or "") for r in (profile.get("chronological_history") or [])).lower()
    corpus = _candidate_corpus(profile)
    parts = [p.strip().lower() for p in re.split(r"\s*/\s*|\s*,\s*|\s+or\s+", area) if p.strip()]
    phrases: List[str] = []
    for p in parts:
        if p in _EXP_GENERIC and phrases:  # "Product Management / Development" -> "product development"
            p = phrases[0].split()[0] + " " + p
        if p not in _EXP_GENERIC:
            phrases.append(p)
    titles = re.sub(r"\bmanager\b", "management", titles)
    in_titles = any(p in titles for p in phrases)
    in_record = any(re.search(r"\b" + re.escape(p) + r"\b", corpus) for p in phrases)
    orbit = _orbit_entry(phrases) if not in_titles else None
    if orbit and isinstance(orbit.get("years"), (int, float)) and orbit["years"] > 0:
        fitting = [o for b, o in graded if b <= float(orbit["years"])]
        return fitting[-1] if fitting else graded[0][1]
    if in_titles:
        return graded[-1][1]
    if in_record:
        nonzero = [o for b, o in graded if b > 0]
        return nonzero[0] if nonzero else graded[-1][1]
    zero = [o for b, o in graded if b == 0]
    return zero[0] if zero else graded[0][1]


LEDGER_PATH = os.path.join(BASE_DIR, "applied_jobs_ledger.json")


def _applied_elsewhere_at(company: str, job_title: str) -> bool:
    """True when the applied ledger holds an application to another role at this company."""
    comp = re.sub(r"[^a-z0-9]", "", (company or "").lower())
    title = re.sub(r"[^a-z0-9]", "", (job_title or "").lower())
    if len(comp) < 2:
        return False
    try:
        with open(LEDGER_PATH, "r", encoding="utf-8") as f:
            entries = (json.load(f) or {}).get("by_norm_key", {}).values()
    except Exception:
        return False
    for e in entries:
        if re.sub(r"[^a-z0-9]", "", str(e.get("company") or "").lower()) == comp and \
                re.sub(r"[^a-z0-9]", "", str(e.get("title") or "").lower()) != title:
            return True
    return False



def _strip_links(text: str) -> str:
    """Drop link targets from a question label: '[(definitions)](https://...eeo-definitions)' became
    'race/ethnicity ... resources ...' and the URL's words ('resources' ~ 'source') steered the rules
    (AbbVie race answered 'Native Hawaiian', 'LinkedIn' with no options). Keeps the link's visible text."""
    t = re.sub(r"\[([^\]]*)\]\([^)]*\)?", r"\1", text or "")   # markdown links, also cut-off ones
    t = re.sub(r"\(?\s*https?://\S*\s*\)?", " ", t)                 # bare URLs
    t = re.sub(r"\(\s*\(?definitions?\)?\s*\)|\(\s*definitions?\s*\)", " ", t, flags=re.I)
    return re.sub(r"\s{2,}", " ", t).strip()


class QuestionEngine:
    """
    Deterministic + Heuristic + Canonical Narrative Question Engine.
    Maps ATS form fields, dropdowns, radios, checkboxes, and open-ended prompts
    to the candidate's canonical profile and Career Xpert v4.2 constraints.
    """

    def __init__(self, profile_path: str = PROFILE_PATH, memory_path: str = MEMORY_PATH):
        self.profile_path = profile_path
        self.memory_path = memory_path
        with open(self.profile_path, "r", encoding="utf-8") as f:
            self.profile: Dict[str, Any] = json.load(f)
        self.memory: Dict[str, Any] = load_json(
            self.memory_path, {"version": "1.0", "learned_answers": {}, "canonical_stories_digest": {}}
        )
        self.star_stories: List[Dict[str, Any]] = []
        if os.path.exists(STAR_STORIES_PATH):
            try:
                with open(STAR_STORIES_PATH, "r", encoding="utf-8") as sf:
                    self.star_stories = json.load(sf).get("stories", [])
            except Exception:
                self.star_stories = []
        self._used_essay_keys_by_company: Dict[str, List[str]] = {}
        self._used_story_ids_global: List[str] = []
        self._last_repeater_context: Tuple[str, int] = ("", 0)

    def save_memory(self) -> None:
        atomic_write_json(self.memory_path, self.memory)

    def record_learned_answer(
        self,
        label: str,
        answer: str,
        company: str = "",
        field_type: str = "",
        is_fallback: bool = False,
        job_title: str = "",
    ) -> None:
        if is_fallback or getattr(self, "_last_answer_source", "") in GUESS_SOURCES:
            return
        norm_key = self._normalize_label(label)
        if not norm_key or len(norm_key) < 3:
            return
        ans_clean = str(answer or "").strip()
        ans_low = ans_clean.lower()
        if not ans_clean or ans_clean == "__NEEDS_LIVE_OPTIONS__" or ans_low in (
            "select", "select...", "select one", "select an option", "choose", "choose one", "--",
            "afghanistan", "asexual", "60 or older", "under 18", "alberta",
        ):
            return
        # Hard-block known self-sabotaging / mismatched answers from ever polluting qa_memory.json
        if any(bad in ans_low for bad in (
            "do not agree", "i decline to agree", "have not had significant", "have not led",
            "american indian or alaska native",
        )):
            return
        if norm_key in ("url", "website", "prefix", "suffix", "name prefix", "name suffix"):
            return
        if ("url" in norm_key.split() or "website" in norm_key or "web address" in norm_key) and not ans_low.startswith(("http://", "https://")):
            return
        if ("i certify" in norm_key or "true and correct" in norm_key or "information provided" in norm_key) and ans_low == "no":
            return
        if ("lawfully in canada" in norm_key or "work in canada" in norm_key) and ans_low.startswith("yes"):
            return
        # Hard-block repeatable work/education sub-field labels and target job company/title leaks
        repeatable_subfields = {
            "company", "company name", "employer", "employer name", "organization",
            "title", "job title", "position title", "role title", "role", "current role",
            "school", "school or university", "university", "institution", "college",
            "degree", "field of study", "discipline", "major",
            "start date", "end date", "start date month", "start date year",
            "end date month", "end date year", "start month", "start year",
            "end month", "end year",
        }
        if (
            norm_key in repeatable_subfields
            or norm_key.startswith(("start date", "end date", "company name", "job title", "school", "degree", "field of study", "discipline"))
        ):
            return
        if company and ans_low in (company.strip().lower(), self._normalize_label(company)):
            return
        if job_title and ans_low in (job_title.strip().lower(), self._normalize_label(job_title)):
            return
        # Block conditional follow-ups, PII, security codes, passwords, and company-specific or EEO/compliance guesses from polluting qa_memory.json
        if norm_key.startswith(("if yes", "if no", "if not", "if so", "if you ", "if applicable", "if other", "[optional, if")):
            return
        if any(p in norm_key for p in (
            "security code", "verification code", "password", "confirm email", "email address",
            "phone number", "first name", "last name", "full name", "street address",
            "if yes", "if no,", "if you answered", "previous question", "previous response",
            "sexual orientation", "transgender", "current age", "age bracket", "age group",
            "favorite junk food", "currently live in, or plan to relocate",
        )):
            return
        # Never persist URLs into non-link fields (e.g., relationship/vendor follow-ups)
        if ("http://" in ans_low or "https://" in ans_low or "github.com" in ans_low or "linkedin.com" in ans_low) and not any(
            lk in norm_key for lk in ("linkedin", "github", "website", "portfolio", "url", "link", "profile")
        ):
            return
        if company and len(company.strip()) >= 3 and company.strip().lower() in norm_key:
            return
        # Compliance Guard: Never persist 'Yes' for sponsorship/visa, intellectual property, veteran, or conflict-of-interest questions
        if (
            any(k in norm_key for k in ("sponsorship", "sponsor", "employer support", "company support", "visa"))
            and "without" not in norm_key
            and ans_low.startswith("yes")
        ):
            return
        if (
            any(k in norm_key for k in ("intellectual property", "prior invention", "patent", "trade secret", "non-compete", "restrictive covenant"))
            and not any(a in norm_key for a in ("refraining from", "how we interview", "agree to"))
            and ans_low.startswith("yes")
        ):
            return
        if (
            any(k in norm_key for k in ("veteran", "military", "armed forces"))
            and (ans_low.startswith("yes") or "identify as a veteran" in ans_low or "am a veteran" in ans_low)
        ):
            return
        if (
            any(k in norm_key for k in ("conflict of interest", "relative", "family member", "government official", "outside business", "former employee", "previously employed"))
            and ans_low.startswith("yes")
        ):
            return
        self.memory.setdefault("learned_answers", {})[norm_key] = {
            "raw_label": label,
            "answer": ans_clean,
            "field_type": field_type,
            "last_company": company,
            "updated_at": datetime.now().isoformat()
        }
        self.save_memory()

    @staticmethod
    def _is_relocation_needed_for_job(company: str, job_title: str) -> bool:
        """
        Checks career_radar_v4.db for the target job's location:
        Returns False if the job is Remote or located in Austin, TX;
        Returns True if the job is On-Site / Hybrid outside Austin, TX.
        """
        if not company and not job_title:
            return True
        import sqlite3
        db_path = os.path.join(os.path.dirname(BASE_DIR), "career_radar_v4.db")
        if os.path.exists(db_path):
            try:
                with sqlite3.connect(db_path) as conn:
                    row = conn.execute(
                        "SELECT location FROM jobs WHERE LOWER(company) LIKE ? AND LOWER(title) LIKE ? LIMIT 1",
                        (f"%{company.lower()[:12]}%", f"%{job_title.lower()[:15]}%")
                    ).fetchone()
                    if row and row[0]:
                        loc_low = row[0].lower()
                        if "austin" in loc_low:
                            return False
                        if "remote" in loc_low and not any(c in loc_low for c in ("new york", "seattle", "san francisco", "denver", "portland", "boston", "chicago")):
                            return False
            except Exception:
                pass
        return True

    def _resolve_target_salary_int(self, company: str, job_title: str) -> int:
        """
        Queries salary_min and salary_max from career_radar_v4.db when available.
        Guards against hourly/corrupt scrapes: only computes the posted midpoint (rounded to nearest 1000)
        when 80000 <= salary_min <= salary_max <= 400000.
        If the posted range overlaps the desired band (persona_private "desired_salary_band"), clamps the
        midpoint into [max(band_low, salary_min), min(band_high, salary_max)].
        Otherwise falls back to the profile's desired_salary_target.
        """
        prefs = self.profile.get("work_preferences") or self.profile.get("preferences") or {}
        default_target = int(prefs.get("desired_salary_target") or 0)
        band_low, band_high = (persona.private("desired_salary_band") or [default_target, default_target])[:2]
        if not company and not job_title:
            return default_target
        import sqlite3
        db_path = os.path.join(os.path.dirname(BASE_DIR), "career_radar_v4.db")
        if os.path.exists(db_path):
            try:
                with sqlite3.connect(db_path) as conn:
                    row = conn.execute(
                        "SELECT salary_min, salary_max FROM jobs WHERE LOWER(company) = LOWER(?) AND LOWER(title) = LOWER(?) AND salary_min > 0 LIMIT 1",
                        (company.strip(), job_title.strip())
                    ).fetchone()
                    if not row:
                        row = conn.execute(
                            "SELECT salary_min, salary_max FROM jobs WHERE LOWER(company) LIKE ? AND LOWER(title) LIKE ? ORDER BY (salary_min > 0 AND salary_max > 0) DESC LIMIT 1",
                            (f"%{company.lower()[:12]}%", f"%{job_title.lower()[:15]}%")
                        ).fetchone()
                    if row:
                        s_min = int(row[0] or 0)
                        s_max = int(row[1] or 0)
                        if 80000 <= s_min <= s_max <= 400000:
                            low_bound = max(band_low, s_min)
                            high_bound = min(band_high, s_max)
                            if low_bound <= high_bound:
                                raw_mid = int(round(((s_min + s_max) / 2.0) / 1000.0) * 1000)
                                clamped = max(low_bound, min(high_bound, raw_mid))
                                return int(round(clamped / 1000.0) * 1000)
            except Exception:
                pass
        return default_target

    @staticmethod
    def _normalize_label(text: str) -> str:
        cleaned = re.sub(r"[\*\✱\n\r\t]+", " ", text or "").strip().lower()
        cleaned = re.sub(r"\s+", " ", cleaned)
        return cleaned

    def match_option(self, target_intent: str, options: List[str]) -> Optional[str]:
        """
        Given a desired semantic answer (e.g. 'Yes', 'No', or an EEO value from the profile)
        and the actual list of option strings present in the dropdown/radio group,
        selects the best matching option string verbatim.
        """
        if not options:
            return target_intent

        clean_opts = [(opt, opt.strip().lower()) for opt in options if opt and opt.strip()]
        target_low = (target_intent or "").strip().lower()

        # 1. Exact case-insensitive match
        for raw, low in clean_opts:
            if low == target_low:
                return raw

        # 2. Yes / No / Agreement semantic intents
        if target_low in ("yes", "true", "i agree", "acknowledge", "acknowledge/confirm", "confirm", "i confirm", "agree", "i acknowledge"):
            for raw, low in clean_opts:
                if low in ("yes", "i agree", "i acknowledge", "acknowledge", "agree", "true"):
                    return raw
            # If options distinguish between 'Yes, I currently live in [Non-Austin City]' vs 'Yes, I am willing to relocate',
            # always prefer the 'relocate' option unless Austin/Texas is explicitly in the 'currently live' option!
            has_reloc_opt = any("relocat" in low and not low.startswith("no") for _, low in clean_opts)
            if has_reloc_opt:
                for raw, low in clean_opts:
                    if ("relocat" in low or "willing to relocate" in low or "plan to relocate" in low) and not low.startswith("no"):
                        return raw
            for raw, low in clean_opts:
                if low.startswith("yes") or "i agree" in low or "i acknowledge" in low or "i confirm" in low or "i certify" in low:
                    return raw
            # Statement options ("I have read the above" / "I have not read the above"): Yes is the one option
            # that is not written as a first-person negation. Only when exactly one option reads that way.
            _neg_y = [raw for raw, low in clean_opts if _FIRST_PERSON_NEG_RE.match(low)]
            _pos_y = [raw for raw, low in clean_opts if raw not in _neg_y and not _is_decline_option(low)]
            if _neg_y and len(_pos_y) == 1:
                return _pos_y[0]
            # If single-option agreement dropdown (like Anthropic arbitration agreement)
            if len(clean_opts) == 1:
                return clean_opts[0][0]

        if target_low in ("no", "false", "not applicable", "n/a", "none"):
            for raw, low in clean_opts:
                if low == "no":
                    return raw
            for raw, low in clean_opts:
                if (
                    low.startswith("no,")
                    or low.startswith("no ")
                    or "do not require" in low
                    or "not require" in low
                    or "none of these apply" in low
                    or "none of the above" in low
                    or "do not apply to me" in low
                    or "does not apply" in low
                    or "not applicable" in low
                    or low == "n/a"
                    or "neither" in low
                ):
                    return raw
            # Statement options ("I am a current employee" / ... / "I have not worked at DoorDash"): a "No" is the one
            # option written as a first-person negation. Only when exactly one option reads that way.
            _neg = [raw for raw, low in clean_opts if _FIRST_PERSON_NEG_RE.match(low)]
            if len(_neg) == 1:
                return _neg[0]

        # 3-6. EEO self-identification options (veteran, disability, gender, race): symmetric matchers in eeo_match.py
        _eeo_opts = list(clean_opts)
        for _matcher in (eeo_match.match_veteran, eeo_match.match_disability, eeo_match.match_gender, eeo_match.match_race):
            _hit = _matcher(target_low, _eeo_opts)
            if _hit is not None:
                return _hit

        # 6b. Hierarchical Location / State / Country / Region fallback
        if any(loc_tok in target_low for loc_tok in ("austin", "texas", "tx", "united states", "usa", "u.s.")):
            loc_hierarchy = (
                "austin, tx",
                "austin, texas",
                "austin",
                "texas",
                "tx",
                "united states of america",
                "united states",
                "usa",
                "u.s.a.",
                "u.s.",
                "us",
                "north america",
                "americas",
                "remote",
            )
            for tier_tok in loc_hierarchy:
                for raw, low in clean_opts:
                    if low == tier_tok or (len(tier_tok) >= 4 and tier_tok in low):
                        return raw

        # 7. Substring match (with strict guards against 'I identify as a veteran' or 'Partial Master').
        # Short strings (<= 3 chars, e.g. 'No', 'US') must match as whole words: 'no' is not in 'Illinois'.
        for raw, low in clean_opts:
            if target_low and (_contains_term(low, target_low) or _contains_term(target_low, low)):
                if ("not a protected veteran" in target_low or "not a veteran" in target_low) and (
                    low.startswith("i identify as a veteran") or low.startswith("i am a veteran") or low.startswith("yes")
                ):
                    continue
                if ("master" in target_low or "mba" in target_low) and any(
                    bad_d in low for bad_d in ("partial", "incomplete", "some ", "in progress", "uncompleted")
                ):
                    continue
                return raw

        # 8. Decline fallback for demographic fields
        for raw, low in clean_opts:
            if _is_decline_option(low):
                return raw

        return clean_opts[0][0] if len(clean_opts) == 1 else None

    def portal_email(self) -> str:
        """Email to type into ATS portals, honoring the dashboard's portal_email_mode (main / junk / careers)."""
        return persona.portal_email(self.profile)

    def answer_question(
        self,
        label: str,
        field_type: str = "text",
        options: Optional[List[str]] = None,
        company: str = "",
        job_title: str = "",
        required: bool = False,
        field_name: str = "",
        description: str = ""
    ) -> Optional[str]:
        """Answers one form question and logs (full label, answer, source) for the run's audit trail."""
        ans = self._answer_question_impl(label, field_type, options, company, job_title, required, field_name, description)
        ans = self._screen_gate(ans, label, field_type, options, company)
        log = self.__dict__.setdefault("answer_log", [])
        log.append({"label": label or "", "answer": ans, "source": getattr(self, "_last_answer_source", "")})
        del log[:-400]
        return ans

    # Screening questions (Yes/No, selects, "how many years") are also read by a local reasoning model against the
    # owner-approved fact sheet (screen_llm.py, 2026-12-23). The engine's answer stands when the two agree; on a
    # disagreement a reasoning pass breaks the tie; with no agreement the field is left for the owner (Staged).
    _GATE_SKIP_SOURCES = {"essay", "needs_human"}

    def _screen_gate(self, ans, label, field_type, options, company):
        if getattr(self, "screen_gate_off", False) or self._last_answer_source in self._GATE_SKIP_SOURCES:
            return ans
        opts = [o for o in (options or []) if str(o).strip()]
        if len(opts) > 25 or (ans is not None and str(ans).startswith("__")):
            return ans  # country / state / school pickers, and fields waiting for live options
        try:
            import screen_llm
        except Exception:
            try:
                from auto_applier import screen_llm
            except Exception:
                return ans
        ft = "number" if field_type == "number" else (field_type or "text")
        if not screen_llm.is_screening(label or "", opts, ft):
            return ans
        guess = self._last_answer_source in ("ollama_fallback", "fallback_guess")
        try:
            final, verdict = screen_llm.gate(None if guess else ans, label or "", opts, ft, company or "")
        except Exception:
            return ans
        self._last_screen_verdict = verdict
        if verdict in ("agree", "rule-owned", "think=rule", "off"):
            return ans
        if verdict == "staged":
            self._last_answer_source = "needs_human"
            return ""
        self._last_answer_source = "screen_model"
        return final

    def _profile_alias_answer(self, short_low: str, low: str, options: List[str], field_type: str, company: str) -> Optional[str]:
        """Wordings of profile facts and formalities that the exact-label rules below miss (found by
        audit_question_coverage.py). Returns None when nothing here applies."""
        ident, contact, prefs = self.profile["identity"], self.profile["contact"], self.profile["work_preferences"]
        curr = self.profile.get("current_employment") or {}
        sl = re.sub(r"[*:?]+$", "", short_low).strip()
        opts_low = [o.strip().lower() for o in options]
        is_text = not options

        # Phone "Device type" (Eightfold contact step): the number on file is a mobile
        if options and sl in ("device type", "phone device type", "phone type") and self.match_option("Mobile", options):
            return self.match_option("Mobile", options)
        # VEVRAA protected-veteran invitation ("...whether you believe any of the above categories apply to you"):
        # follows veteran_status, never a guess
        if options and re.search(r"(?:believe|whether) (?:any|one or more) of the (?:above )?categories apply to you", sl):
            vet = str((self.profile.get("eeo_demographics") or {}).get("veteran_status") or "").lower()
            if vet and ("not a" in vet or vet.startswith("no")):
                pick = next((o for o in options if re.match(r"^\s*no\b", o, re.I)), None)
                if pick:
                    return pick

        # names, address, location
        if is_text and sl in ("name", "your name", "applicant name"):
            return ident["full_name"]
        if is_text and re.match(r"^preferred first (?:&|and) last name", sl):
            return f"{ident.get('preferred_name') or ident['first_name']} {ident['last_name']}"
        if is_text and re.match(r"^(?:home|mailing|current|permanent|residential) address(?: line 1)?$", sl):
            if "line 1" in sl:
                return (contact.get("address_line") or "").strip()
            return ", ".join(x for x in ((contact.get("address_line") or "").strip(), contact.get("city"),
                                         f"{contact.get('state', '')} {contact.get('postal_code', '')}".strip()) if x)
        if sl in ("province/state", "state/province", "state or province", "province / state", "state / province"):
            return self.match_option(contact["state_full"], options) or self.match_option(contact["state"], options) if options else contact["state_full"]
        # "Which city are you primarily based in?" got "Not applicable" (12-23 dev set)
        if is_text and re.match(r"^(?:which|what) (?:city|town)(?: and state)? (?:are|do) you (?:primarily |currently )?(?:based|live|reside|located)\b", sl):
            return f"{contact['city']}, {contact['state']}"
        if is_text and ("city and state" in sl or "city, state" in sl) and any(w in sl for w in ("residence", "reside", "live", "based")):
            return f"{contact['city']}, {contact['state']}"
        if is_text and (sl in ("your location", "current location", "where are you located", "location (city, state)", "city of residence", "home location")
                        or re.match(r"^what (?:location|city) do you (?:intend|plan) to work from$", sl)):
            return contact.get("location_string") or f"{contact['city']}, {contact['state']}"
        if "country" in sl and not _YN_LEAD.match(sl) and not any(w in sl for w in (
            "other", "citizen", "birth", "nationalit", "phone", "passport", "visa", "authori", "eligible", "sponsor", "legally", "permit"
        )) and any(
            w in sl for w in ("residence", "reside", "located", "live in", "work from", "based in", "current country")
        ):
            if options:
                return _home_country_option(contact.get("country") or "United States", options)
            return contact.get("country") or "United States"

        if prefs.get("is_us_citizen") and is_text and (sl in ("passport country", "country of citizenship", "citizenship")
                                                      or re.match(r"^please list all countries of which you are a citizen", sl)):
            return "United States"
        if prefs.get("is_us_citizen") and options and sl in ("passport country", "country of citizenship", "citizenship"):
            return _home_country_option("United States", options)

        if re.match(r"^(?:what is (?:the|your) )?country of (?:your )?birth$|^(?:in )?what country were you born(?: in)?$|^birth country$", sl):
            cob = persona.private("country_of_birth")
            if cob:
                return (_home_country_option(cob, options) or self.match_option(cob, options)) if options else cob

        # current / last employer, title, school
        if is_text and re.match(r"^(?:current\s*/\s*(?:last|most recent)|most recent|current or (?:last|most recent)|last) (?:company|employer)$", sl) or sl in ("where have you most recently worked", "where do you currently work"):
            return curr.get("company") or None
        if is_text and re.match(r"^(?:current\s*/\s*(?:last|most recent)|most recent|current or most recent) (?:job )?title$", sl):
            return curr.get("title") or None
        if is_text and re.match(r"^(?:what|which) (?:college|university|college\s*/\s*university|school)(?:\s*/\s*university)? did you attend$", sl):
            edu = self.profile.get("education") or []
            return (edu[0].get("school") if edu else None) or None

        # dates and numbers
        if is_text and re.match(r"^today'?s date", sl):
            m = re.search(r"\((mm/dd/yy(?:yy)?|dd/mm/yy(?:yy)?|yyyy-mm-dd)", sl)
            fmt = {"mm/dd/yy": "%m/%d/%y", "mm/dd/yyyy": "%m/%d/%Y", "dd/mm/yy": "%d/%m/%y", "dd/mm/yyyy": "%d/%m/%Y",
                   "yyyy-mm-dd": "%Y-%m-%d"}.get(m.group(1) if m else "", "%m/%d/%Y")
            return datetime.now().strftime(fmt)
        if is_text and re.search(r"total years of (?:professional |relevant )?experience", sl) and not re.search(r"\bin\b|\bwith\b", sl.split("experience", 1)[1]):
            return str(prefs.get("years_of_experience_total") or "") or None

        # option-shaped facts
        if options and any(o.startswith("u.s. citizen") for o in opts_low) and any("permanent resident" in o for o in opts_low) and prefs.get("is_us_citizen"):
            return next(o for o in options if o.strip().lower().startswith("u.s. citizen"))
        if options and any("u.s. person" in o for o in opts_low) and prefs.get("is_us_citizen"):
            return next((o for o, ol in zip(options, opts_low) if "u.s. person" in ol and not re.search(r"\bnot\b", ol)), None)
        if options and any(o in ("i am a human.", "i am a human", "human") for o in opts_low):
            return next(o for o, ol in zip(options, opts_low) if ol.startswith(("i am a human", "human")))
        if options and field_type in ("checkbox", "multiselect") and re.search(r"\blanguages?\b.*\b(?:speak|fluent|skill)", sl):
            return next((o for o, ol in zip(options, opts_low) if ol.startswith("english")), None)
        if options and re.search(r"how (?:should|can|do you prefer) we (?:communicate|contact)", sl):
            return next((o for o, ol in zip(options, opts_low) if ol.startswith("email")), None)
        if options and re.search(r"what finra licen[cs]es?.*(?:if any|currently hold)", sl) and not any(
            "series" in str(c).lower() or "finra" in str(c).lower() for c in self.profile.get("certifications") or []
        ):
            return next((o for o, ol in zip(options, opts_low) if ol in ("n/a", "none", "not applicable")), None)
        if options and field_type in ("checkbox", "multiselect") and re.search(r"\bcities\b.*available to work|available to work in.*\bcities\b", sl):
            hubs = [h.lower() for h in contact.get("preferred_hub_locations") or [contact.get("city", "")]]
            # fillers tick one option per answer: the first hub (home city) that is offered
            return next((o for h in hubs if h for o, ol in zip(options, opts_low) if ol == h or ol.startswith(h + ",")), None)

        # self-identification beyond the EEO profile (first-generation, cis/trans): decline
        if options and (re.search(r"\bfirst[- ]generation (?:professional|college|student)", sl) or (
                sl in ("i identify as", "i identify as:") and any(o in ("cisgender", "transgender") for o in opts_low))):
            return next((o for o in options if _is_decline_option(o.lower())), None)
        # interview logistics
        if options and "recording" in sl and "interview" in sl and "consent" in sl:
            return self.match_option("Yes", options) or next((o for o, ol in zip(options, opts_low) if re.match(r"^(?:i )?(?:consent|agree|accept)", ol)), None)
        if options and re.search(r"\bpython or go\b", sl) and "coding exercise" in sl:
            return next((o for o, ol in zip(options, opts_low) if ol == "python"), None)

        # formalities: a required single choice, certifications of truth, camera on, drug-free workplace
        yn = len(opts_low) == 2 and "yes" in opts_low and "no" in opts_low
        if field_type == "checkbox" and not any(opts_low) and re.search(r"^(?:.{0,200}\b)?i (?:confirm|agree|acknowledge|certify|attest)\b", sl):
            return "Yes"
        if len(options) == 1 and opts_low[0] and re.search(r"\b(?:yes|agree|acknowledge|confirm|understand|accept|i have reviewed)", opts_low[0]):
            return options[0]
        if yn and re.search(r"\b(?:i certify|true and correct|true, complete|true and complete|accurate and complete)\b", low):
            return self.match_option("Yes", options)
        if yn and sl in ("drug free workplace", "drug-free workplace"):
            return self.match_option("Yes", options)
        if yn and "camera on" in low and "interview" in low:
            return self.match_option("Yes", options)
        if yn and re.search(r"consent(?:ing)? to (?:the )?use of ai", low):
            return self.match_option(prefs.get("ai_policy_acknowledgement") or "Yes", options)
        if yn and re.search(r"were you referred .{0,80}\b(?:senior leader|decision.maker|government official|client)\b", low):
            return self.match_option("No", options)
        # "Are you currently a Starbucks partner (employee)?" / "...an employee of Starbucks?": a named company that
        # isn't the current employer is always No
        m = (re.match(r"^are you (?:currently )?(?:an? )?(.+?) (?:employee|team member|partner|associate)(?: \((?:employee|team member)\))?$", sl)
             or re.match(r"^are you (?:currently )?an? (?:employee|team member|partner) (?:of|at|with) (.+)$", sl))
        if yn and m and curr.get("company") and not company_matches(m.group(1), [curr["company"]]):
            return self.match_option("No", options)
        return None

    _YN_WORDS = {"yes", "no", "y", "n", "true", "false"}

    _PEOPLE_MGMT_RE = re.compile(r"direct reports?|people management|direct management|managing (?:people|a team|teams|staff)|"
                                 r"manag(?:ed|ing) (?:a )?team|supervis|people leader")
    _PEOPLE_MGMT_EVIDENCE = re.compile(r"direct reports?|team of \d+|(?:managed|led|built|hired|supervised) (?:a |an )?(?:\d+[- ]person )?team|"
                                       r"supervis|hired and|people manage")

    def _role_intervals(self):
        """[(start, end, text)] per job in the history, in fractional years."""
        import datetime as _dt
        months = {m: i for i, m in enumerate(("january", "february", "march", "april", "may", "june", "july", "august",
                                              "september", "october", "november", "december"), 1)}
        def when(txt, default_now=False):
            t = (txt or "").strip().lower()
            if not t or t == "present":
                n = _dt.date.today()
                return n.year + (n.month - 1) / 12 if (default_now or t == "present") else None
            m = re.match(r"([a-z]+)\s+(\d{4})", t)
            if m and m.group(1) in months:
                return int(m.group(2)) + (months[m.group(1)] - 1) / 12
            m = re.search(r"(\d{4})", t)
            return int(m.group(1)) if m else None
        out = []
        for j in (self.profile.get("chronological_history") or []):
            a = when(j.get("start_date"))
            b = when(j.get("end_date"), default_now=str(j.get("is_current")).lower() == "true")
            if a is not None and b is not None and b >= a:
                out.append((a, b, f"{j.get('title') or ''} {j.get('default_description') or ''}".lower()))
        return out

    def _years_for_topic(self, short_low: str) -> int:
        """Years documented for the subject of "How many years of experience do you have with X?": the union of
        the jobs whose title/description mention X (overlaps counted once). A general question gets total years;
        a subject the record never mentions gets 0. Never a flat 10 for everything (audit 2026-12-22)."""
        prefs = self.profile.get("work_preferences") or {}
        total = int(prefs.get("years_of_experience_total") or 0)
        self._years_qualifier_zero = False
        roles = self._role_intervals()
        def union_years(rs):
            spans = sorted((a, b) for a, b, _ in rs)
            yrs, cur = 0.0, None
            for a, b in spans:
                if cur is None or a > cur[1]:
                    if cur:
                        yrs += cur[1] - cur[0]
                    cur = [a, b]
                else:
                    cur[1] = max(cur[1], b)
            if cur:
                yrs += cur[1] - cur[0]
            return int(yrs)
        if self._PEOPLE_MGMT_RE.search(short_low):
            if str(prefs.get("years_of_experience_people_mgmt") or "").strip().isdigit():
                return int(prefs["years_of_experience_people_mgmt"])  # owner-stated (2026-12-22: 8)
            return union_years([r for r in roles if self._PEOPLE_MGMT_EVIDENCE.search(r[2])])
        pm = int(prefs.get("years_of_experience_pm") or total)
        ops = int(prefs.get("years_of_experience_ops") or total)
        if re.search(r"\b(?:total|overall|in general)\b|professional (?:work )?experience|work exp\w*|full[- ]time (?:work )?experience", short_low) \
                and not re.search(r"\b(?:in|with|as|using)\b(?! a comparable| this| similar)", short_low.split("experience")[-1] if "experience" in short_low else ""):
            return total
        if _FIN_INDUSTRY_RE.search(short_low):
            # owner ruling 2026-12-23: financial-services experience = the budget/financial background (6 years)
            if not prefs.get("worked_in_financial_services_industry"):
                return 0
            return int(prefs.get("years_of_experience_financial") or 0)
        if _AGENTIC_RE.search(short_low) and str(prefs.get("years_of_experience_agentic_ai") or "").strip().isdigit():
            return int(prefs["years_of_experience_agentic_ai"])
        if _FIN_SKILL_RE.search(short_low) and str(prefs.get("years_of_experience_financial") or "").strip().isdigit():
            return int(prefs["years_of_experience_financial"])
        if re.search(r"relevant|related to (?:this|the) (?:position|role|job)|related (?:role|position|field|area|discipline)s?\b|comparable|similar (?:role|position)|this (?:position|role|job)|closely align", short_low):
            return pm
        family = 0
        if re.search(r"program manag|project manag|product manag|product owner|product[- ]adjacent|product (?:ops|operations|lead|leadership|role)|"
                     r"\bt?pm\b|technical program|delivery lead|program lead|project lead|"
                     r"(?:deliver|manag|lead|run|direct|own)\w* (?:[\w-]+ ){0,2}(?:programs?|projects?)\b", short_low):
            family = pm
        if re.search(r"\boperations\b|\bops\b|process improvement|business operations", short_low) and not re.search(r"revenue|sales|marketing|security|devops|it ops", short_low):
            family = max(family, ops)
        # Owner ruling 2026-12-23: transformation, automation, AI/analytics and the core program skills are full
        # program/operations years ("I have plenty of years of transformation and automation experience")
        if re.search(_OWNER_SKILL_FAMILY, short_low) and not re.search(r"revenue|sales|marketing|devops|agentic", short_low):
            family = max(family, ops, pm)
        if family:
            # "as a Product Manager in digital healthcare or healthtech": the industry must be in the record too
            # the LAST "in / for / at / within <plain list>" ("at least 3 years ... for Enterprise Imaging, PACS, ...")
            q_ind = None
            for _m in reversed(list(re.finditer(r"\b(?:in|for|at|within)\s+(?:an?\s+|the\s+)?", short_low))):
                q_ind = re.match(r"([a-z0-9+&/-][a-z0-9+&/,\s-]{0,160}?)\??$", short_low[_m.end():])
                break
            if q_ind and not re.search(r"manag|program|project|product|operation|role|position|capacity", q_ind.group(1)) \
                    and not re.search(_OWNER_SKILL_FAMILY, q_ind.group(1)) \
                    and _topic_absent("experience in " + q_ind.group(1), _candidate_corpus(self.profile), qualifier_only=True):
                self._years_qualifier_zero = True  # the role family is held, the named industry/domain is not
                return 0
        m = re.search(r"\b(?:experience|worked|working)\b(.*)", short_low)
        topic = m.group(1) if m else short_low
        drop = r"\b(?:how many|years?|of|do you have|have you|you|in total|hands-on)\b"
        topic = re.sub(drop, " ", topic)
        words = [w for w in re.findall(r"[a-z][a-z0-9+#/-]{2,}", topic) if w not in _TOPIC_STOP]
        if not words and m:  # "How many years of manned airborne ISR experience do you have": the topic comes first
            words = [w for w in re.findall(r"[a-z][a-z0-9+#/-]{2,}", re.sub(drop, " ", short_low[:m.start()])) if w not in _TOPIC_STOP]
        if not words:
            return family or total
        def mentions(text):
            hits = 0
            for w in words:
                stem = w[:-1] if w.endswith("s") and len(w) > 4 else w
                if re.search(r"\b" + re.escape(stem), text):
                    hits += 1
            return hits * 2 >= len(words)
        # "AI, analytics, digital transformation, and/or automation": any one listed area counts (Boeing got
        # "Less than 1 year" because half of all the words had to appear in one job, 2026-12-22)
        parts = [p for p in re.split(r",|\band/or\b|\bor\b|/", re.sub(r"\([^)]*\)", " ", topic)) if p.strip()]
        if len(parts) >= 2:
            def mentions_any(text):
                for p in parts:
                    pw = re.findall(r"[a-z][a-z0-9+#-]{2,}", p)  # 3+ letters: a label cut off at "or ca" is not a topic
                    while pw and pw[0] in _TOPIC_STOP:
                        pw.pop(0)
                    while pw and pw[-1] in ("initiatives", "initiative", "projects", "project", "work", "efforts", "programs", "services", "capabilities"):
                        pw.pop()
                    if not pw or (len(pw) == 1 and pw[0] in _TOPIC_STOP):
                        continue
                    phrase = r"\s+".join(re.escape(w[:-1] if w.endswith("s") and len(w) > 4 else w) for w in pw)
                    if re.search(r"\b" + phrase, text):
                        return True
                return False
            return max(family, min(total, union_years([r for r in roles if mentions_any(r[2])])))
        return max(family, min(total, union_years([r for r in roles if mentions(r[2])])))

    def _audit_rules_1222(self, short_low, low, field_type, options, contact, prefs, company=""):
        """Rules for wrong answers found in the Dec 18-20 audit (Quest citizenship 'No', HP notice period
        'Amazon', Genesys 'more than one country' Yes, U.S. Bank 'conditional offer from us' Yes, Quest 'live in
        CA/NY/...' Yes, QVC 'confirm you have read the policy' No). None when the question isn't one of these."""
        opts = [o for o in (options or []) if o and o.strip()]
        yn = bool(opts) and all(o.strip().lower().rstrip(".") in self._YN_WORDS for o in opts)
        def yes():
            return self.match_option("Yes", opts) if opts else "Yes"
        def no():
            return self.match_option("No", opts) if opts else "No"
        def lead(o):
            return o.strip().lower()
        if re.search(r"^(?:if|please explain|explain|describe|list any|provide)", short_low) and "countr" not in short_low:
            return None

        # Employer size: "How many employees does your current company have?" was answered "Amazon"
        if re.search(r"how many (?:employees|people|staff)(?: does| are(?: there)? (?:at|in)| work (?:at|for))? (?:your )?(?:current |present )?(?:company|employer|organization)"
                     r"|(?:size|headcount|number of employees)(?: of| at| in)? your (?:current |present )?(?:company|employer|organization)"
                     r"|(?:your |current |present )+(?:company|employer|organization)(?:'s)? (?:size|headcount)", short_low) and not re.search(r"\byou(?: have| had)? (?:manag|led\b|lead|supervis|oversaw|oversee)|report(?:s|ed)? to you|\bteam\b|department|"
                                       r"prefer|ideal|desired|looking for|target|\bwant", short_low):
            n = (self.profile.get("current_employment") or {}).get("employee_count")
            if n:
                if not opts:
                    return "1,000,000+" if int(n) >= 1000000 else f"{int(n):,}"
                return pick_numeric_bucket(int(n), opts) or None

        # Head count, not years: "How many direct reports have you managed?" (owner: 10, 2026-12-22). The manage / lead
        # verb must sit in the head-count phrase itself (team or company size questions are not this).
        _verb = r"(?:managed|manage|supervised|supervise|led|lead(?!ership)|oversaw|oversee)"
        if not re.search(r"\byears?\b|your (?:current |previous )?(?:company|employer|organization)", short_low) and (
                re.search(r"how many (?:direct reports|people|employees|team members|individuals|staff)(?: (?:have|did|do) you)?(?: (?:directly|currently|previously))? " + _verb + r"\b", short_low)
                or re.search(r"how many (?:direct reports|people|employees|team members|individuals|staff)(?: (?:have|has))? report(?:ed|s)? (?:directly )?to you", short_low)
                or re.search(r"number of (?:direct reports|people (?:you(?:'ve| have)? )?" + _verb + r"\b)", short_low)
                or re.search(r"(?:largest |size of (?:the )?)(?:team|organization|org)s? (?:you(?:'ve| have)? )?(?:directly )?" + _verb + r"\b", short_low)
                or re.search(r"(?:managed|supervised) (?:people|direct reports|a team)\b.{0,40}\bif (?:so|yes),? how many", short_low)):
            raw = str(prefs.get("direct_reports_managed") or "").strip()
            m_n = re.match(r"\d+", raw)
            if m_n:
                n = int(m_n.group(0))
                if not opts:
                    return str(n)
                # bracket from each option's head count only ("100+ people, including 4+ people managers" is 100+)
                heads = [re.split(r",|;|\(| including ", o)[0] for o in opts]
                hit = pick_numeric_bucket(n, heads)
                return opts[heads.index(hit)] if hit in heads else None

        # Notice period: before the "current employer" rule, which answered HP's question with "Amazon"
        if re.search(r"notice period|how much notice|notice (?:do|will) you|notice to (?:give )?your current|notice (?:you )?(?:need|require)", low):
            want = prefs.get("notice_period") or "Two weeks"
            if opts:
                for o in opts:
                    if re.search(r"\b(?:2|two)\s*weeks?\b", o.lower()) and not re.search(r"less|under|fewer|more|over|greater|within", o.lower()):
                        return o
                def days(o):
                    ol = o.lower()
                    if re.search(r"immediate|no notice", ol) and not re.search(r"\d", ol):
                        return (0, 0)
                    mult = 30 if "month" in ol else 7 if "week" in ol else 1
                    nums = [int(n) * mult for n in re.findall(r"\d+", ol)]
                    if not nums:
                        return None
                    if len(nums) == 1:
                        if re.search(r"\+|above|more|over", ol):
                            return (nums[0], 10 ** 4)
                        if re.search(r"up to|less|under|within", ol):
                            return (0, nums[0])
                        return (nums[0], nums[0])
                    return (min(nums), max(nums))
                # The bracket holding 14 days, else the shortest one that is still at least two weeks (never
                # promise a shorter notice than the real one), else the longest.
                ranged = [(r, o) for o in opts for r in [days(o)] if r is not None]
                for r, o in ranged:
                    if r[0] <= 14 <= r[1]:
                        return o
                longer = sorted((r[0], o) for r, o in ranged if r[0] >= 14)
                if longer:
                    return longer[0][1]
                return max(ranged, key=lambda x: x[0][1])[1] if ranged else None
            return want

        # U.S. citizenship / green card requirement ("This role requires US Citizenship or a Permanent Resident...")
        if (prefs.get("is_us_citizen") and re.search(r"citizen", low)
                and re.search(r"u\.?\s?s\.?a?\b|united states|american|permanent resident|green card", low)
                and not re.search(r"sponsor|visa|dual|another country|other countr|country other|other than|besides|outside (?:of )?the|"
                                  r"any (?:other )?country|non-u\.?s|additional|foreign|second|which country|"
                                  r"what country|obtain|countries|cuba|iran|north korea|syria|country group|sanction|embargo|"
                                  r"hispanic|latino|spouse|family|relative", low)):
            if opts:
                for o in opts:
                    ol = lead(o)
                    if re.search(r"\bcitizen\b", ol) and re.search(r"u\.?\s?s\b|united states|american", ol) and not re.search(r"\bnot?\b|non-|naturaliz", ol):
                        return o
                for o in opts:
                    if lead(o).startswith("yes"):
                        return o
                return None
            return "Yes" if re.match(r"(?:are|do|is|will|can) ", short_low) else None

        # Work authorization in several countries: U.S. only
        if re.search(r"(?:authori[sz]\w*|eligib\w*|permitted|right|permission) to work in (?:more than one|multiple|other|additional|several) countr", low):
            return no()

        # "Are you currently earning / enrolled in a Bachelor's degree?" (Amgen co-op): not a current student
        if yn and re.search(r"(?:currently|presently|now) (?:enrolled|pursuing|earning|attending|working toward|in the process of (?:earning|completing|obtaining|pursuing))|"
                            r"are you (?:a )?(?:current|full[- ]time|part[- ]time) (?:college |university )?student", short_low) \
                and not re.search(r"completed|have you (?:earned|obtained|received)|or have|already", short_low):
            return no()
        if re.search(r"(?:list|which|what|name) (?:the |all )?countr", short_low) and re.search(r"authori[sz]|eligib|permitted|right to work", low):
            if opts:
                return self.match_option("United States", opts)
            return "United States"

        # "Do you currently live in California, Hawaii, New Jersey, New York, ...?" (a list of states)
        if yn and re.search(r"(?:do|are) you (?:currently )?(?:live|living|reside|residing|located|based)\b", short_low) \
                and not re.search(r"willing|relocat|commut|within|miles|near", short_low):
            named = [st for st in US_STATES if re.search(r"\b" + st + r"\b", short_low)]
            if named:
                mine = (contact.get("state_full") or "Texas").lower()
                return yes() if mine in named else no()

        # Prior offers from this employer ("Have you ever received a conditional job offer from U.S. Bank?")
        if yn and re.search(r"(?:received|accepted|been (?:extended|given|made)|had)\b.{0,30}\boffer\b.{0,40}\b(?:from|by|with|at)\b", short_low) \
                and re.match(r"(?:have|were|did) you", short_low):
            return no()

        # Worked for a named employer before ("Have you ever worked for <Company>?")
        m = re.match(r"(?:have|were) you (?:ever |previously |currently |formerly )*(?:worked|been employed|been an? (?:employee|contractor|intern))"
                     r"\b.{0,20}?\b(?:for|by|at|with)\s+(.+)", short_low)
        if yn and m and not re.match(r"(?:a|an|any|another|other|the following)\b", m.group(1).strip()):
            target = re.sub(r"[^a-z0-9 ]", " ", m.group(1)).strip()
            past = [re.sub(r"[^a-z0-9 ]", " ", str(j.get("company") or "").lower()).split() for j in (self.profile.get("chronological_history") or [])]
            tw = target.split()
            def _has(words, seq):  # whole-word sequence match ("extreme arts sciences" is not "extreme networks")
                return bool(seq) and any(words[i:i + len(seq)] == seq for i in range(len(words) - len(seq) + 1))
            if any(p and (_has(tw, p) or _has(p, tw[:len(p)])) for p in past):
                return yes()
            co = re.sub(r"[^a-z0-9 ]", " ", (company or "").lower()).split()
            if co and len(co[0]) >= 2 and target.split()[:1] == co[:1]:
                return no()  # asks about this employer, which isn't in the work history
            # anything else ("worked with engineering teams", "worked for a startup"): not this rule

        # "Please confirm you have read the <policy>" -> confirm
        if opts and re.search(r"(?:confirm|acknowledge|certify|attest)\b.{0,40}\b(?:read|reviewed|understand|received)\b", low) \
                and not re.search(r"\bif\b.{0,15}\b(?:not|cannot|unable)", low):
            for o in opts:
                ol = lead(o)
                if (ol.startswith(("yes", "i confirm", "i acknowledge", "i have read", "i certify", "confirm", "acknowledge", "agree", "i agree"))
                        and not re.search(r"\bnot\b|\bdo not\b|don't|\bno\b", ol)):
                    return o
        return None

    def _queue_blocker_rules(self, short_low, low, field_type, options, contact, prefs):
        """Rules for questions that left jobs stuck (CDK/PwC travel %, Unity export control, CDK preferred
        relocation cities answered 'Yes', PwC closest office answered 'No', Handoff 'which metrics' checkboxes).
        Returns None when the question isn't one of these."""
        opts = [o for o in (options or []) if o and o.strip()]
        yes_no = bool(opts) and all(o.strip().lower().rstrip(".") in self._YN_WORDS for o in opts)
        home = f"{contact.get('city') or 'Austin'}, {contact.get('state') or 'TX'}"

        # Travel: "What percentage (of time) are you willing to travel?" -> up to 50% (open to travel)
        if "travel" in low and re.search(r"percent|%|how much|what portion|amount of", low) and not yes_no and not re.search(r"^(?:are|is|can|will|would|do) ", short_low):
            if not prefs.get("open_to_travel", True):
                want = 0
            else:
                want = 50
            if opts:
                best, best_d = None, None
                for o in opts:
                    nums = [int(n) for n in re.findall(r"(\d{1,3})\s*%?", o)]
                    if not nums:
                        if want == 0 and re.search(r"\bno(?:ne| travel)?\b", o.lower()):
                            return o
                        continue
                    lo, hi = (min(nums), max(nums)) if len(nums) > 1 else ((0, nums[0]) if re.search(r"up to|less than|under|<|maximum|max", o.lower()) else (nums[0], nums[0]))
                    d = 0 if lo <= want <= hi else min(abs(lo - want), abs(hi - want))
                    if best_d is None or d < best_d or (d == best_d and hi < best_hi):
                        best, best_d, best_hi = o, d, hi
                return best
            return "Up to 50%" if want else "0%"

        # Export control / sanctioned-country citizenship lists -> "Not Applicable" (U.S. citizen); only when that choice exists
        if (("export control" in low or "export license" in low)
                or re.search(r"citizen (?:or|and) (?:a )?permanent resident of any of the following", low)) and prefs.get("is_us_citizen", True):
            # a U.S.-person status list ("U.S. Citizen / Lawful Permanent Resident / ... / None of the above") is not this
            if opts and not yes_no and not any(re.search(r"u\.?s\.? citizen|united states citizen|u\.?s\.? person|citizen or national", o.lower()) for o in opts):
                for kw in ("not applicable", "none of the above", "none of these", "n/a"):
                    for o in opts:
                        if kw in o.lower():
                            return o
            # yes/no or free-text export questions ("Are you a U.S. person?", acknowledgements) stay with the later rules

        # "Which office/location is closest to where you live?" -> Austin (or the nearest Texas office)
        if re.search(r"(?:office|location|site|hub|city)\b.{0,50}\b(?:closest|nearest)|\b(?:closest|nearest)\b.{0,50}\b(?:office|location|site|hub)", low) and not yes_no:
            if opts:
                for kw in ((contact.get("city") or "Austin").lower(), "austin", "texas", ", tx", "san antonio", "dallas", "houston", "remote"):
                    for o in opts:
                        if kw in o.lower():
                            return o
                return None
            return home

        # "If you are willing to relocate, what location(s) would you prefer?" (a text box, not yes/no)
        if (re.search(r"what (?:location|locations|location\(s\)|city|cities|area|areas|region|regions)\b.{0,40}\bprefer", low)
                or re.search(r"\bpreferred (?:work )?(?:location|locations|city|cities)\b", short_low)
                or re.search(r"which (?:location|locations|office|offices|city|cities)\b.{0,40}\b(?:prefer|interested)", low)) and not yes_no:
            if opts:
                for kw in ((contact.get("city") or "Austin").lower(), "austin", "texas", ", tx", "any", "open to all", "remote", "no preference"):
                    for o in opts:
                        if kw in o.lower():
                            return o
                return None
            if field_type in ("text", "textarea", "input", "input_text"):
                return f"{home}; open to relocating anywhere in the U.S." if prefs.get("open_to_relocation", True) else home

        # Multi-checkbox "Which <things> have you (directly) influenced / owned / used?" -> the option best
        # supported by the resume and knowledge bank text (never "Other"). One box is enough to proceed.
        if field_type in ("checkbox", "checkbox_group") and len(opts) > 1 and not yes_no and re.search(
                r"^(?:which|what)\b.{0,80}\b(?:have you|did you|do you)\b", short_low) and not re.search(
                r"language|pronoun|gender|race|ethnic|veteran|disab|relocat|office|location|city|country|hear about|source", low):
            corpus = self._experience_corpus()
            best, best_sc = None, 0
            for o in opts:
                ol = o.lower().strip()
                if ol in ("other", "none", "none of the above", "n/a") or ol.startswith("other"):
                    continue
                words = [w for w in re.findall(r"[a-z]{4,}", ol) if w not in ("with", "from", "rate", "time", "based")]
                sc = sum(corpus.count(w[:6]) for w in words)
                if sc > best_sc:
                    best, best_sc = o, sc
            if best:
                return best
        return None

    def _experience_corpus(self) -> str:
        if getattr(self, "_exp_corpus_cache", None) is None:
            parts = []
            for j in (self.profile.get("chronological_history") or []):
                parts += [str(j.get("title") or ""), str(j.get("default_description") or "")]
            try:
                parts.append(str(persona.private("knowledge_bank_text") or ""))
            except Exception:
                pass
            self._exp_corpus_cache = " ".join(parts).lower()
        return self._exp_corpus_cache

    def _answer_question_impl(
        self,
        label: str,
        field_type: str = "text",
        options: Optional[List[str]] = None,
        company: str = "",
        job_title: str = "",
        required: bool = False,
        field_name: str = "",
        description: str = ""
    ) -> Optional[str]:
        """
        Determines the appropriate value to fill for any form question.
        """
        self._last_answer_source = "deterministic"
        self._last_answer_blanket = False  # set when a required "how many" gets the blanket "10"
        options = options or []
        clean_label = scrub_prompt_injection(_strip_links(label or ""))
        raw_desc_no_html = _strip_links(re.sub(r"<[^>]+>", " ", description or ""))
        clean_desc = scrub_prompt_injection(raw_desc_no_html)
        short_low = self._normalize_label(clean_label)
        desc_low = self._normalize_label(clean_desc)
        low = f"{short_low} {desc_low}".strip()
        fname = (field_name or "").lower()
        ident = self.profile["identity"]
        contact = self.profile["contact"]
        links = self.profile["links"]
        prefs = self.profile["work_preferences"]
        eeo = self.profile["eeo_demographics"]
        curr = self.profile["current_employment"]

        # --- 0. Empty / Unlabeled Field Guard (Never guess 'Yes' on unlabeled fields; let Layer 3 Vision read the screen label!) ---
        canonical_fnames = {
            "first_name", "firstname", "last_name", "lastname", "name", "_systemfield_name",
            "email", "_systemfield_email", "phone", "country", "location", "candidate-location",
            "pronouns", "org", "gender", "eeo[gender]", "hispanic_ethnicity", "race", "eeo[race]",
            "veteran_status", "eeo[veteran]", "disability_status", "comments", "cover_letter"
        }
        if len(low) < 3 and fname not in canonical_fnames:
            return ""

        # --- 0a. Multiple-choice questions that kept jobs stuck in the queue (2026-12-18) ---
        picked = self._queue_blocker_rules(short_low, low, field_type, options, contact, prefs)
        if picked is None:
            picked = self._audit_rules_1222(short_low, low, field_type, options, contact, prefs, company)
        if picked is not None:
            return picked

        # --- 0b. Early Conditional Follow-Up Guard ('If no... select N/A' & 'If you answered yes to the previous question...') ---
        # Must run BEFORE Section 1/2/3/4 so words like 'country', 'location', 'title', or 'website' inside conditional prompts never misfire!
        # Strictly scoped so positive experience/qualification follow-up textareas (e.g. Equip 'If yes... If no, please put N/A') NEVER get 'N/A' after answering 'Yes'!
        is_neg_conditional_domain = any(
            neg_k in low
            for neg_k in (
                "country of citizenship", "permanent residency", "citizenship", "nationality",
                "cuba", "iran", "syria", "north korea", "dprk", "pakistan", "crimea", "donetsk", "luhansk",
                "sudan", "belarus", "venezuela", "afghanistan", "sanctioned", "embargoed", "ofac", "refugee", "asylee",
                "person / vendor", "person or vendor", "relationship / association", "relationship or association",
                "name, title, and relationship", "relationship to you", "contracting company", "provided services",
                "government entity", "u.s. government", "us government", "foreign government", "government official", "state government",
                "dates of employment", "most recent title, location", "employee id", "eid",
                "former employee", "previously employed", "previously worked", "conflict of interest", "outside business",
                "relative", "relatives", "family member", "household member", "sponsorship", "visa", "non-compete", "restrictive covenant",
                "prior invention", "if referred", "referred by",
            )
        )
        is_positive_exp_followup = (
            field_type == "textarea"
            or "— if yes" in low
            or short_low.startswith(("if yes", "if so", "do you have ", "have you "))
        ) and not is_neg_conditional_domain and "(not applicable)" not in low

        if not is_positive_exp_followup and (
            "(not applicable)" in low
            or (
                any(na_p in low for na_p in ("select 'n/a'", 'select "n/a"', "select n/a", "enter n/a", "enter 'n/a'", 'enter "n/a"', "type n/a", "type 'n/a'", "put n/a", "write n/a"))
                and (bool(options) or is_neg_conditional_domain or ("if no" in short_low and "if yes" not in short_low))
            )
            or (
                ("if no" in short_low or "if not" in short_low or "if you answered no" in short_low)
                and any(c_k in low for c_k in ("country of citizenship", "permanent residency", "citizenship", "nationality", "not applicable"))
            )
        ):
            if options:
                for na_target in ("n/a", "not applicable", "none", "united states", "united states of america"):
                    for opt in options:
                        if opt.strip().lower() == na_target:
                            return opt
            return "N/A" if required else ""

        if (
            short_low.startswith((
                "if yes", "if so", "if you answered yes", "if you answered 'yes'", 'if you answered "yes"',
                "if you answered “yes", "if answer is yes", "if answer is 'yes'", 'if answer is "yes"',
                "if your answer is yes", "if your answer is 'yes'"
            ))
            and not any(pos_k in low for pos_k in ("sponsorship", "sponsor", "visa", "authorized to work", "work authorization"))
            and (
                "(not applicable)" in low
                or is_neg_conditional_domain
            )
        ):
            if options:
                for opt in options:
                    if opt.strip().lower() in ("n/a", "not applicable", "none", "no"):
                        return opt
            return "Not applicable" if required else ""

        # Follow-ups that only apply when the candidate's history says Yes ("If you have been employed previously by
        # Roche ... please provide details", "If you have ever been discharged, suspended, terminated ... please explain",
        # and a bare "Please provide details." under a sponsorship question) got essays on 2026-12-22. The record says No.
        _bare_details = re.sub(r"[\s*:.]+$", "", short_low) in (
            "please provide details", "provide details", "please explain", "please specify", "details")
        _emp = r"(?:[^?.]{0,40}?\b(?:us|our|this company|any of (?:its|our)|subsidiar\w*|affiliates?|" + (re.escape(company.lower().strip()[:20]) if company and company.strip() else "@@") + r"))"
        _hist_cond = re.match(r"if (?:you|there)\b[^?.]{0,140}?\b(?:(?:employed previously|previously employed|previously worked|worked (?:for|at)|been employed by|former employee)" + _emp + r"|"
                              r"discharged|terminated|suspended|resigned without|fired|convicted|disciplin|"
                              r"related to (?:an?y?one|an? (?:current )?(?:employee|director|officer|member))|relative|family member|"
                              r"non-compete|restrictive covenant|conflict of interest|debarred|sanction|denied|revoked|enforcement action)", short_low)
        if not options and (_bare_details or (_hist_cond and re.search(r"\b(?:please|provide|explain|list|describe|specify|include)\b", short_low))):
            return "N/A"

        # "Please confirm you have NO pending criminal charges" / "I certify that I have never been convicted" / "Can you
        # confirm that you are not subject to a non-compete?": Yes asserts the clean record (grammar, not topic; the
        # adverse-word rules below read these backwards; 2026-12-23 holdout + backtest)
        if re.search(r"\b(?:confirm|certify|attest|verify|affirm|declare)\w*\b[^?.]{0,30}?\b(?:that )?(?:you|i)\b[^?.]{0,25}?"
                     r"\b(?:have|has|are|am|were|was|had|do|did)\b(?:\s+\w+)?\s+(?:no|not|never)\b", short_low) \
                and re.search(r"crimin|convict|felon|misdemeanor|charge|arrest|non-?compete|non-?solicit|restrictive covenant|"
                              r"debar|sanction|exclud|terminat|discharg|disciplin|revoked|denied|lawsuit|litigation|bankrupt|"
                              r"conflict of interest|enforcement|prohibit|violat", short_low):
            yes_opt = next((o for o in options if re.match(r"\s*(?:yes|i confirm|i certify|i agree|true|correct)\b", o.lower())), None) if options else "Yes"
            if yes_opt:
                return yes_opt
        # "Confirm that no employer has ever terminated you for cause" (fresh F002): the same, with "no" before the subject
        if re.search(r"\b(?:confirm|certify|attest|verify|affirm|declare)\w*\b(?:\s+that)?\s+(?:no|none of|neither)\b", short_low) \
                and not short_low.startswith(("if ", "please explain", "please describe")):
            yes_opt = next((o for o in options if re.match(r"\s*(?:yes|i confirm|i certify|i agree|true|correct)\b", o.lower())), None) if options else "Yes"
            if yes_opt:
                return yes_opt
        # "Are you aware of any reason why you could not pass a background screening?" (fresh F017; the rules said Yes)
        if re.search(r"\b(?:aware of|know of)\s+(?:any|a)\s+(?:reason|circumstance|issue|fact)s?\b", short_low) and re.search(
                r"\b(?:not|unable|prevent|disqualif|fail)\w*\b", short_low):
            no_opt = next((o for o in options if re.match(r"\s*no\b", o.lower())), None) if options else "No"
            if no_opt:
                return no_opt
        # "I understand that submitting false information may result in termination." (fresh F045): an acknowledgement
        if re.match(r"(?:i|by \w+ing[^,]{0,60},? i)\s+(?:understand|acknowledge|agree|accept)\b", short_low) and "?" not in short_low \
                and options and any(re.match(r"\s*yes\b", o.lower()) for o in options):
            return next(o for o in options if re.match(r"\s*yes\b", o.lower()))

        # --- 1. Core Identity, Legal Signatures & Contact ---
        if not options and (
            "first and last name" in low
            or "first, middle" in low
            or "electronic signature" in low
            or "please sign by typing" in low
            or "type your full" in low
            # "By typing my name below I verify the resume ... is truthful" got an essay (Guidehouse, 2026-12-22)
            or bool(re.search(r"\b(?:by )?typing (?:my|your) (?:full |legal )?name\b|\btype (?:my|your) (?:full |legal )?name\b", low))
        ):
            return ident["full_name"]
        if fname == "first_name" or short_low in ("first name", "legal first name", "what is your legal first name?", "what is your first name?"):
            return ident["first_name"]
        if fname == "last_name" or short_low in ("last name", "legal last name", "surname", "family name", "what is your legal last name?", "what is your last name?"):
            return ident["last_name"]
        if ("preferred" in short_low or "nickname" in short_low or "chosen name" in short_low or "prefer us to use" in short_low) and "name" in short_low and "last" not in short_low:
            return ident["preferred_name"]
        if "preferred last name" in short_low:
            return ident["last_name"] if required else ""
        if (
            fname in ("name", "_systemfield_name")
            or short_low in ("full name", "legal name", "your name", "candidate name")
            or "full legal name" in low
            or "name as it appears" in low
            or "legal full name" in low
        ):
            return ident["full_name"]
        if "pronounce your name" in low or "personal preferences" in short_low:
            return ""
        if "pronoun" in short_low or fname == "pronouns":
            if "not listed above" in short_low and not required:
                return ""
            return self.match_option(ident["pronouns"], options) if options else ident["pronouns"]

        _alias = self._profile_alias_answer(short_low, low, options, field_type, company)
        if _alias is not None:
            return _alias

        if fname in ("email", "_systemfield_email") or short_low in ("email", "email address", "e-mail"):
            return self.portal_email()
        if "country phone code" in short_low or "phone code" in short_low:
            if options:
                for opt in options:
                    if "united states" in opt.lower() or "+1" in opt:
                        return opt
            return "+1"
        if (fname == "phone" or short_low in ("phone", "phone number", "mobile phone", "mobile") or field_type == "tel") and field_type != "radio" and not options:
            return contact["phone"]

        # --- 2. Location / Address / Country (matched on short_low so legal descriptions don't false-trigger) ---
        if fname == "country" or short_low == "country":
            return self.match_option(contact["country"], options) if options else contact["country"]
        if "address line 2" in short_low:
            return ""
        if (
            "address city" in short_low
            or "current city" in short_low
            or short_low in ("city", "city*")
            or ("enter" in short_low and "city" in short_low and "state" not in short_low)
        ):
            return self.match_option(contact["city"], options) if options else contact["city"]
        if (
            "address state" in short_low
            or "current state" in short_low
        ):
            return self.match_option(contact["state_full"], options) if options else contact["state_full"]
        if "address from which you plan on working" in low:
            if "relocating" in low and self._is_relocation_needed_for_job(company, job_title):
                return "relocating"
            addr = (contact.get("address_line") or "").strip()
            if addr:
                return f"{addr}, {contact['city']}, {contact['state']} {contact['postal_code']}"
            return f"{contact['city']}, {contact['state']} {contact['postal_code']}"
        if (
            "street address" in short_low
            or "mailing address" in short_low
            or "legal address" in short_low
            or short_low.startswith("address line 1")
            or short_low in ("address", "address*")
            or "streetaddress" in fname
        ):
            return (contact.get("address_line") or "").strip()
        is_binary_yn_opts = bool(options) and all(
            o.strip().lower() in ("yes", "no", "true", "false", "select one", "select an option", "--", "choose one")
            for o in options if o and o.strip()
        )
        is_non_location_compliance_q = (
            any(
                k in low
                for k in (
                    "sponsorship", "sponsor", "visa", "authorized", "eligible", "entitled", "permitted",
                    "allowed to work", "able to work", "contractor", "employed", "worked", "relocat",
                    "commute", "reside", "support", "citizen", "clearance", "covenant", "non-compete",
                    "relative", "family", "physically based", "current or future situation"
                )
            )
            or any("relocat" in o.lower() or "authorized to work" in o.lower() for o in options if o)
        )
        if (
            not is_binary_yn_opts
            and not is_non_location_compliance_q
            and (
                "location preference" in short_low
                or "preferred location" in short_low
                or "desired working location" in short_low
                or "working location" in short_low
                or "which office" in short_low
                or ("location" in short_low and options)
            )
        ):
            is_current_residence_q = any(
                p in short_low
                for p in ("what is your location", "current location", "where are you located", "where are you based", "where do you live", "your location")
            )
            if options and is_current_residence_q:
                matched_res = self.match_option(contact["location_string"], options)
                if matched_res and matched_res in options:
                    return matched_res
            hubs = contact.get("preferred_hub_locations", ["Austin", "Seattle", "Bellevue", "Portland", "Denver", "Boulder", "Fort Collins", "Colorado", "Los Angeles", "Costa Mesa", "Remote"])
            if options:
                for hub in hubs:
                    for opt in options:
                        if hub.lower() in opt.lower():
                            return opt
                matched_loc = self.match_option(contact["location_string"], options)
                if matched_loc and matched_loc in options:
                    return matched_loc
                if (
                    short_low in ("location", "location*", "what is your location", "what is your location?", "office location", "preferred location", "location preference", "work location", "desired working location", "which office")
                    or "which office" in short_low
                    or "office location" in short_low
                    or "preferred location" in short_low
                ):
                    return options[0]
            return contact["location_string"]
        if (
            not is_binary_yn_opts
            and not is_non_location_compliance_q
            and (
                fname in ("location", "candidate-location")
                or "current location" in short_low
                or "where are you" in short_low
                or "where do you" in short_low
                or "plan on working from" in short_low
                or "city, state" in short_low
                or "city and state" in short_low
                or "location (city)" in short_low
                or short_low in ("location", "location*", "city", "city, state")
            )
        ):
            if field_type in ("textarea", "text", "input_text") and fname not in ("location", "candidate-location") and (
                "where are you" in short_low
                or "where do you" in short_low
                or "city, state" in short_low
                or "city and state" in short_low
            ):
                if self._is_relocation_needed_for_job(company, job_title):
                    return f"{contact['city']}, {contact['state']} (Open to relocation)"
                return f"{contact['city']}, {contact['state']}"
            return contact["location_string"]
        if "postal" in short_low or "zip" in short_low:
            return contact["postal_code"]
        if (
            (
                "do you reside in " in short_low or "do you currently reside in " in short_low or "do you live in " in short_low or "do you currently live in " in short_low
                or (
                    re.search(r"^are you (?:currently )?(?:a )?(?:legal )?resident of\b|^are you (?:currently )?(?:located|based) in\b", short_low)
                    # "any of these / the following" with no place named anywhere: leave it to later rules
                    and (not re.search(r"\b(?:these|following|listed|below|above)\b", short_low) or re.search(
                        r"\b(?:united states|u\.s\.|usa|china|canada|europe|european|kingdom|india|mexico|brazil|germany|france)\b", low))
                )
            )
            and "relocat" not in low
            and "commut" not in low
            and "office" not in low
        ):
            home_words = [w.lower() for w in (contact.get("city"), contact.get("state_full")) if w]
            home_state = (contact.get("state") or "").strip().lower()
            place_text = low if re.search(r"\b(?:these|following|listed|below|above)\b", short_low) else short_low
            is_tx_or_us = (
                any(w in place_text for w in home_words)
                or (len(home_state) == 2 and bool(re.search(r"\b" + re.escape(home_state) + r"\b", place_text)))
                or any(loc_w in place_text for loc_w in ("united states", "u.s.", "usa"))
                or bool(re.search(r"\bus\b", place_text))
            )
            ans_res = "Yes" if is_tx_or_us else "No"
            return self.match_option(ans_res, options) if options else ans_res
        # "Do you plan to move out of the state/country in which you reside in the next 6-12 months?": a plan question,
        # not "which state" (picking Texas would say "I plan to move to Texas"; backtest B110, 2026-12-23)
        if re.search(r"\b(?:move|moving|relocat\w*) (?:out of|away from)\b|\bleav\w* (?:the|your) (?:state|country|area|city)\b", short_low) \
                and not re.search(r"\bwilling\b|\bopen to\b|(?:move|relocate|relocating|moving) to\b|for (?:this|the) (?:role|position|job)", short_low):
            if options:
                hit = next((o for o in options if re.search(r"\bno\b.*\bplans?\b|\bnot (?:planning|moving)\b|^no\b", o.strip().lower())), None)
                if hit:
                    return hit
            else:
                return "No"
        if (
            "sponsorship" not in low
            and "visa" not in low
            and "authorized" not in low
            and "united states" not in short_low
            and (
                short_low in ("state", "province", "state/province", "state/region")
                or "state/region" in short_low
                or "state or region" in short_low
                or "state/province" in short_low
                or "which state" in short_low
                or (bool(re.search(r"\breside\b", short_low)) and ("state" in short_low or "region" in short_low or "province" in short_low))
            )
        ):
            if options:
                for st_cand in (contact["state_full"], contact["state"], "Another State in the US", "United States", "US", "Other"):
                    for opt in options:
                        if st_cand.lower() == opt.strip().lower() or st_cand.lower() in opt.strip().lower():
                            return opt
                return None  # state not in the list: never guess the first option
            return contact["state_full"]

        # --- 2a-1. "Have you applied to <company> before?": from the applied ledger (other roles at this company only) ---
        if re.search(r"\bapplied\b[^?]{0,60}\b(?:before|previous(?:ly)?|prior|past|earlier)\b|\bpreviously applied\b|\bprevious(?:ly)? (?:submitted|application)", low) and not re.search(
            r"\b(?:been employed|employed by|worked (?:for|at|with)|interviewed|as a contractor)\b", short_low
        ):
            ans_prev = "Yes" if _applied_elsewhere_at(company, job_title) else "No"
            return self.match_option(ans_prev, options) if options else ans_prev

        # --- 2a0. SMS / text messages about the application or recruiting: opt in (owner ruling 2026-12-23).
        # WhatsApp, newsletters, marketing, talent communities and job alerts stay opted out (below).
        if re.search(r"text message|\bsms\b|\btexts?\b|via text|by text", low) and re.search(
            r"\b(?:receive|opt|consent|agree|subscribe|sign up|send you|contact you|communicat\w*|updates?)\b", low
        ) and not re.search(r"whatsapp|newsletter|marketing|promotion|talent community|job alerts?\b|similar (?:jobs|roles|opportunities)", low):
            if options:
                inn = next((o for o in options if re.search(r"opt[- ]?in|^yes\b|\bi agree\b|\bi consent\b|\bagree\b|\bconsent\b", o.lower())
                            and not re.search(r"\bnot?\b|don't|do not|decline|opt[- ]?out", o.lower())), None)
                if inn:
                    return inn
            else:
                return "Yes"

        # --- 2a0. Marketing / SMS / WhatsApp opt-ins: opt out (application-status consents are not affected) ---
        if re.search(r"text message|\bsms\b|whatsapp|newsletter|marketing (?:email|communication|message)|talent community|job alerts?\b", low) and re.search(
            r"\b(?:receive|opt|subscribe|sign up|join|send you|contact you)\b", low
        ):
            if options:
                out = next((o for o in options if re.search(r"opt[- ]?out|do not|don't|no thanks|\bno\b|decline|not interested|unsubscribe", o.lower())), None)
                if out:
                    return out
            elif not required:
                return ""

        # --- 2a. Military spouse/partner/dependent status (profile eeo_demographics.veteran_spouse_or_family) ---
        if re.search(r"\b(?:spouse|partner|dependent|family member)\b", short_low) and re.search(
            r"uniformed services|armed forces|military|active duty|service member|servicemember|veteran", low
        ):
            fam = str(eeo.get("veteran_spouse_or_family") or "").strip()
            fam_yes = fam.lower().startswith(("yes", "true", "i am"))
            if options:
                if fam_yes:
                    hit = self.match_option(fam, options)
                    if hit:
                        return hit
                no_opt = next((o for o in options if re.match(r"\s*no\b", o.strip().lower()) or "not a military" in o.lower() or "not the spouse" in o.lower()
                               or re.match(r"\s*i am not (?:a |an )?(?:protected )?(?:veteran|military|spouse)", o.strip().lower())), None)
                return no_opt or next((o for o in options if _is_decline_option(o.strip().lower())), None) or ""
            return "Yes" if fam_yes else "No"

        # --- 2a2. "Associate status / affiliation with <company>" option lists: never / former / current from work history ---
        if options and len(options) >= 2 and re.search(r"associate status|employment status with|affiliation|current or former (?:employee|associate)|relationship (?:to|with) (?:the company|us)", short_low):
            never_opt = next((o for o in options if re.search(r"\bnever\b|\bnot (?:a |an )?(?:current|former|previous)\b|\bnone\b|have not (?:worked|been)|no (?:prior|previous) ", o.lower())), None)
            if company_matches((company or "").lower()):
                former = next((o for o in options if re.search(r"\b(?:former|previous|past)\b", o.lower())), None)
                if former:
                    return former
            elif never_opt:
                return never_opt

        # --- 2b. Country lists / other nationality / time zone (answers come from the profile's contact block) ---
        other_country_q = bool(_OTHER_COUNTRY_RE.search(low))
        if options and _looks_like_country_list(options):
            if other_country_q:
                none_opt = next((o for o in options if o.strip().lower() in ("none", "n/a", "na", "not applicable", "no", "none of the above")
                                 or o.strip().lower().startswith(("none", "no,", "no "))), None)
                return none_opt or ""
            if any(k in short_low for k in ("countr", "based", "reside", "residence", "located", "live in", "where are you", "nationality", "citizenship", "work from", "working in")):
                home = _home_country_option(contact.get("country", ""), options)
                if home:
                    return home
        if other_country_q and (not options or all(o.strip().lower() in ("yes", "no") for o in options if o and o.strip())):
            return self.match_option("No", options) if options else "No"
        if re.search(r"\btime ?zone\b", short_low):
            tz = _US_STATE_TZ.get((contact.get("state") or "").strip().upper())
            if tz:
                if options:
                    hit = next((o for o in options if any(_contains_term(o.strip().lower(), t) for t in _TZ_TOKENS[tz])), None)
                    if hit:
                        return hit
                else:
                    return _TZ_TOKENS[tz][0].title() + " Time (" + _TZ_TOKENS[tz][1].upper() + ")"
        if (
            options
            and re.search(r"\bstate\b", short_low)
            and "united states" not in short_low
            and re.search(r"\b(?:located|live|reside|based)\b", short_low)
            and not any(k in low for k in ("sponsor", "visa", "authorized", "relocat", "license"))
        ):
            for st_cand in (contact["state_full"], contact["state"]):
                hit = next((o for o in options if o.strip().lower() == st_cand.lower()), None)
                if hit:
                    return hit

        # --- 3. Links / Portfolios / Profiles ---
        if "linkedin" in short_low or "linkedin" in fname:
            return links["linkedin"]
        if "github" in short_low or "github" in fname:
            return links["github"]
        if "website" in short_low or "portfolio" in short_low or "personal site" in short_low:
            return links["portfolio"]
        if (
            short_low in ("url", "web address", "web url")
            or "webaddress" in fname
            or field_type == "url"
        ):
            return links["linkedin"] if required else ""
        if any(soc in short_low or soc in fname for soc in ("facebook", "twitter", "fka twitter", "x (fka twitter)", "instagram", "tiktok", "youtube", "dribbble", "behance", "medium", "stackoverflow")):
            return ""
        if any(msg_k in short_low for msg_k in ("message to the hiring", "let the company know about your interest", "message to hiring")) and not required:
            return ""

        # --- 4. Current Company / Title & Context-Scoped Work History Repeaters ---
        rep_idx_m = re.search(r"(?:__|---|--|[-_\[\]])(\d+)\b", fname)
        rep_idx = int(rep_idx_m.group(1)) if rep_idx_m else None
        if (
            fname.startswith(("employment__", "work_experience__", "company-name", "company_name", "employer", "title-", "current-role", "start-date-", "end-date-"))
            or "employment" in fname
            or "work_experience" in fname
        ):
            rep_sec = "employment"
        elif (
            fname.startswith(("education__", "school", "degree", "discipline", "start-month--", "end-month--", "start-year--", "end-year--"))
            or "education" in fname
        ):
            rep_sec = "education"
        else:
            rep_sec = ""

        work_history = self.profile.get("chronological_history") or [curr]
        role_idx = rep_idx if (rep_idx is not None and 0 <= rep_idx < len(work_history)) else (
            self._last_repeater_context[1] if self._last_repeater_context[0] == "employment" and rep_idx is None else 0
        )
        target_role = work_history[min(role_idx, len(work_history) - 1)]

        # Honorific / Prefix Guard: Never map 'Title' to Job Title when options have Mr./Ms./Dr. or field is a name prefix
        has_honorific_opts = bool(options) and any(
            re.sub(r"[\.\s]+$", "", o.strip().lower()) in ("mr", "ms", "mrs", "miss", "dr", "mx", "prof", "rev")
            for o in options if o
        )
        is_honorific_field = (
            has_honorific_opts
            or any(hk in low for hk in ("prefix", "salutation", "honorific", "mr.", "ms.", "mrs.", "mr ", "ms ", "mrs ", "title/prefix", "name prefix"))
            or any(hk in fname for hk in ("prefix", "salutation", "honorific", "name_prefix"))
        )
        if is_honorific_field and any(tk in short_low for tk in ("title", "prefix", "salutation", "honorific")):
            if options:
                return self.match_option("Mr.", options) or (options[0] if required else "")
            return "Mr." if required else ""

        is_polar_prefix = short_low.startswith(("do you ", "have you ", "are you ", "will you ", "did you ", "were you "))
        if not is_polar_prefix and not options and (
            fname in ("org", "company", "company_name", "employer")
            or fname.startswith(("company-name", "company_name", "employer"))
            or fname.endswith(("__company-name", "__company_name", "__company", "__employer"))
            or short_low in ("company", "company*", "company name", "company name*", "employer", "employer*", "employer name", "current company", "current employer", "most recent company", "most recent employer")
            or "current company" in low
            or "current employer" in low
            or "most recent company" in low
            or "most recent employer" in low
            or "current or previous employer" in low
            or re.search(r"\bname of (?:your )?current\b[^?]{0,25}\b(?:company|employer)\b", low)
        ):
            self._last_repeater_context = ("employment", role_idx if rep_idx is not None else 0)
            if rep_idx is not None and 0 <= rep_idx < len(work_history):
                return work_history[rep_idx].get("company") or curr["company"]
            return curr["company"]

        if not is_polar_prefix and not is_honorific_field and not options and (
            "current title" in low
            or "current job title" in low
            or "most recent title" in low
            or "current or previous job title" in low
            or short_low in ("job title", "job title*", "position title", "role title", "current title", "current job title", "most recent title")
            or fname.startswith(("job_title", "job-title", "title-", "title--"))
            or re.search(r"(?:^|__)title(?:-\d+|--\d+)?$", fname)
            or (
                short_low in ("title", "title*")
                and (rep_sec == "employment" or self._last_repeater_context[0] == "employment" or field_type in ("input", "text", ""))
            )
        ):
            self._last_repeater_context = ("employment", role_idx)
            return target_role.get("title") or curr["title"]

        if fname.startswith("current-role") or "current-role" in fname or short_low in ("current role", "i currently work here", "currently work here"):
            is_curr_role = bool(target_role.get("is_current", role_idx == 0))
            ans_cr = "Yes" if is_curr_role else "No"
            return self.match_option(ans_cr, options) if options else ans_cr

        # --- 5. Visa Sponsorship, Work Authorization & Export Control Ontology ---
        # Step 4.9: Sanctioned / Embargoed / Restricted Countries, Standalone Refugee/Asylee & Dual Citizenship MUST be checked BEFORE generic 'export control'
        # (e.g. Asana / Salesforce: 'complying with U.S. export control laws... Are you a citizen or legal permanent resident of Cuba, Iran, North Korea, Syria, Pakistan, or Ukraine (Crimea/Donetsk/Luhansk)?' -> MUST be 'No'!)
        # Guard: Exclude EEO Hispanic/Latino questions (which mention 'Cuban, Mexican, Puerto Rican') and multi-option Export Control dropdowns where 'United States citizen' is an explicit option.
        is_hispanic_eeo_q = ("hispanic" in short_low or "latino" in short_low) and fname != "export_control"
        has_explicit_us_citizen_opt = bool(options) and any(
            ("united states citizen" in o.lower() or "u.s. citizen" in o.lower() or "us citizen" in o.lower() or "citizen of the u.s." in o.lower() or "citizen of the united states" in o.lower())
            and "not a " not in o.lower()
            and "non-" not in o.lower()
            for o in options if o
        )
        is_standalone_refugee_or_asylee_q = (
            ("refugee" in low or "asylee" in low)
            and not any(usc in low for usc in (
                "u.s. citizen", "us citizen", "united states citizen",
                "citizen of the u.s.", "citizen of the us", "citizen of the united states",
                "u.s. person", "us person", "protected individual",
                "lawful permanent resident of the u.s.", "lawful permanent resident of the us",
            ))
        )
        sanctioned_or_restricted_countries = (
            "cuba", "cuban", "iran", "iranian", "north korea", "north korean", "dprk", "syria", "syrian",
            "crimea", "donetsk", "luhansk", "sevastopol", "sudan", "sudanese", "belarus", "belarusian",
            "pakistan", "pakistani", "venezuela", "venezuelan", "afghanistan", "afghan", "burma", "myanmar",
            "libya", "somalia", "yemen", "zimbabwe", "nicaragua", "eritrea",
            "country group d", "country group e", "group d:", "group e:",
            "sanctioned", "embargoed", "ofac", "denied persons", "entity list", "specially designated national",
            "exports software and technology internationally",
        )
        if not is_hispanic_eeo_q and not has_explicit_us_citizen_opt and (
            any(sc in low for sc in sanctioned_or_restricted_countries)
            or is_standalone_refugee_or_asylee_q
            or "additional citizenship" in low
            or "dual citizenship" in low
            or "dual nationality" in low
            or "second citizenship" in low
            or "other citizenship" in low
            or "foreign citizenship" in low
            or "citizen of another" in low
            or "citizen of any other" in low
            or "citizenship in any other" in low
            or "hold citizenship in" in low
            or "nationality other than" in low
        ):
            if options:
                for opt in options:
                    ol = opt.strip().lower()
                    if ol in ("no", "none", "none of the above", "not applicable", "n/a"):
                        return opt
                for opt in options:
                    ol = opt.strip().lower()
                    if ol.startswith("no,") or ol.startswith("no ") or "do not" in ol or "not a citizen" in ol or "not applicable" in ol or "none of" in ol:
                        return opt
            return self.match_option("No", options) if options else "No"

        # Step 5.0: Option-Aware Ontology Cross-Referencing (inspect the actual option strings FIRST so truncated/varied question titles never misfire!)
        if options:
            opts_lower_joined = " | ".join(o.strip().lower() for o in options if o)
            # Ontology A: Export Controls / Protected Individual (8 U.S.C. 1324b / ITAR / EAR) option sets
            # status questions only: "Do you have 8-10+ years of experience in export control?" is an experience claim
            # (TerraPower got "Yes", 2026-12-22)
            if not _EXP_NOT_STATUS(short_low) and (
                "export control" in low
                or "arms export" in low
                or bool(re.search(r"\b(?:itar|ear)\b", low))
                or "protected individual" in low
                or "1324b" in low
                or "u.s. person" in low
                or any("citizen or national" in o.lower() or "u.s. person" in o.lower() or "1324b" in o.lower() for o in options)
            ):
                for opt in options:
                    ol = opt.lower()
                    if (
                        ("united states citizen" in ol or "u.s. citizen" in ol or "us citizen" in ol or "citizen or national" in ol or "u.s. person" in ol)
                        and "not a " not in ol
                        and "non-" not in ol
                    ):
                        return opt
                for opt in options:
                    if opt.strip().lower() == "yes":
                        return opt

            # Ontology B: Multi-choice Work Authorization status options (e.g., Hadrian: 'I am authorized to work in the United States for any employer' vs 'I require sponsorship' vs 'I am not authorized')
            has_auth_statement_opts = (
                any("authorized to work" in o.lower() or "eligible to work" in o.lower() or "u.s. citizen" in o.lower() or "united states citizen" in o.lower() for o in options)
                and any("not authorized" in o.lower() or "require sponsorship" in o.lower() or "present employer only" in o.lower() or "need sponsorship" in o.lower() for o in options)
            )
            if has_auth_statement_opts:
                for opt in options:
                    ol = opt.lower()
                    if (
                        ("for any employer" in ol or "u.s. citizen" in ol or "united states citizen" in ol or "us citizen" in ol or "permanently authorized" in ol or "without restriction" in ol)
                        and "not " not in ol
                        and "non-" not in ol
                        and "present employer only" not in ol
                    ):
                        return opt
                for opt in options:
                    ol = opt.lower()
                    if ("authorized to work" in ol or "eligible to work" in ol) and "not " not in ol and "sponsorship" not in ol and "present employer only" not in ol:
                        return opt

        # Step 5.1: Export Control / ITAR / EAR / U.S. Person (strictly word-bounded \bitar\b so 'military' never false-matches!)
        # status questions only, never "years of experience in export control" (TerraPower 2026-12-22)
        if not _EXP_NOT_STATUS(short_low) and (
            "export control" in low
            or "export laws" in low
            or "arms export" in low
            or bool(re.search(r"\b(?:itar|ear)\b", low))
            or "protected individual" in low
            or "1324b" in low
            or "u.s. person" in low
            or "us person" in low
        ):
            if options:
                for opt in options:
                    ol = opt.lower()
                    if ("citizen" in ol and "not a citizen" not in ol and "non-citizen" not in ol) or "u.s. person" in ol or ol.strip() == "yes":
                        return opt
            return self.match_option("Yes", options) if options else "Yes"

        # Step 5.2: Specify/state work authorization or citizenship status (e.g. 'Please specify your work authorization status below (H1B, H4 EAD, GC, GC EAD, TN, or USC)')
        is_specify_auth_status_q = (
            (
                "work authorization status" in low
                or "citizenship status" in low
                or "specify your work authorization" in low
                or "what is your work authorization" in low
                or ("authorization status" in low and any(c in low for c in ("usc", "u.s. citizen", "us citizen", "green card", "gc")))
            )
            and not any(req_w in short_low for req_w in ("require", "need", "will you", "do you now", "in the future"))
        )
        if is_specify_auth_status_q:
            if options:
                for opt in options:
                    ol = opt.lower()
                    if ("citizen" in ol or ol.strip() == "usc" or "permanently authorized" in ol or "authorized" in ol) and "not " not in ol and "non-" not in ol:
                        return opt
            return "USC (U.S. Citizen)" if "usc" in low else "U.S. Citizen"

        # Step 5.3: Standalone 'Are you a permanent resident / Green Card holder?' (when asked separately from U.S. Citizen, e.g. NODA AI)
        if (
            ("permanent resident" in short_low or "green card" in short_low)
            and "citizen" not in short_low
            and "national" not in short_low
            and "u.s. person" not in short_low and "us person" not in short_low
            and "or permanent resident" not in low
        ):
            return self.match_option("No", options) if options else "No"

        # Step 5.4: Combined 'Authorized/Permitted to work WITHOUT current or future sponsorship' (e.g. Midi Health, Fullscript) -> always YES!
        is_auth_without_sponsorship = (
            any(
                p in low
                for p in (
                    "authorized to work", "legally authorized", "lawfully authorized",
                    "eligible to work", "legally eligible", "lawfully eligible",
                    "permitted to work", "legally permitted", "allowed to work", "lawfully allowed", "legally allowed",
                )
            )
            and ("without " in low or "without current" in low or "without restriction" in low)
        )

        # Primary Work Authorization / Citizenship check on short_low FIRST (so option/description text never hijacks a pure Work Auth question!)
        is_restrictive_agreement_q = any(
            rk in low
            for rk in (
                "restricts your right", "restrict your right", "party to any", "personal services agreement",
                "consulting or personal services", "non-compete", "noncompete", "restrictive covenant",
            )
        )
        is_pure_work_auth_short = (
            not is_restrictive_agreement_q
            and not any(sp in short_low for sp in ("sponsorship", "sponsor", "visa", "h-1b", "h1b", "employer support", "company support", "immigration case", "immigration filing"))
            and any(
                p in short_low
                for p in (
                    "authorized to work", "legally authorized", "lawfully authorized",
                    "allowed to work", "lawfully allowed", "legally allowed",
                    "able to work", "legally able to work", "lawfully able to work",
                    "eligible to work", "legally eligible", "lawfully eligible",
                    "eligible for employment", "authorized for employment", "eligible to be hired", "eligible to get hired", "eligible for hire",
                    "right to work", "entitled to work", "permitted to work", "legally permitted",
                    "u.s. work authorization", "us work authorization", "legal us work authorization",
                    "are you a u.s. citizen", "are you a us citizen", "are you a united states citizen",
                    "citizen of the united states", "citizen of the u.s.", "citizen of the us",
                    "citizen of the country you'll be employed in", "citizen of the country you will be employed in",
                )
            )
        )

        is_sponsorship_or_support_q = (
            not is_auth_without_sponsorship
            and not is_pure_work_auth_short
            and "immigration and naturalization act" not in low
            and (
                # Explicit sponsorship / visa / immigration terms with word boundaries (so 'opt' never matches 'options' or 'opportunity'!)
                (
                    bool(re.search(r"\b(?:sponsorship|sponsor|visa|h-1b|h1b|opt|cpt|immigration)\b", low))
                    and any(k in low for k in ("require", "need", "future", "seek", "transfer", "petition", "support", "commence", "filing"))
                )
                or ("sponsorship" in low and "status" in low)
                # Workday & corporate employer/company support phrasing
                or "employer support" in low
                or "company support" in low
                or "immigration-related support" in low
                or "immigration support" in low
                or "visa support" in low
                or "support to obtain" in low
                or "support to maintain" in low
                or "obtain or maintain authorization" in low
                or "obtain or maintain work authorization" in low
                or "attain or maintain authorization" in low
                or "attain or maintain work authorization" in low
                or "maintain that authorization" in low
                or "extend your current work authorization" in low
                or "require the support of" in low
                or "now or in the future, require" in low
                or "now, or in the future, require" in low
                or "now or in the future require" in low
                or "require immigration sponsorship" in low
                or "require employment sponsorship" in low
                or "require visa sponsorship" in low
                or "currently on a visa" in low
                or bool(re.search(r"\b(?:require|need)[a-z\s]*sponsorship\b", low))
                or bool(re.search(r"\b(?:require|need)[a-z\s]*visa\b", low))
                or (
                    bool(re.search(r"\b(?:require|need)[a-z\s]*support\b", low))
                    and any(ctx in low for ctx in ("authorization", "immigration", "visa", "employer", "company", "work in the country", "employment eligibility", "work status"))
                )
            )
        )
        if is_sponsorship_or_support_q:
            # "If you're not authorized ..., what sponsorship would you require?" is a text box, not Yes/No (Brex got "No")
            if not options and not prefs["requires_sponsorship_future"] and re.search(r"\b(?:what|which) (?:type|kind) of (?:sponsorship|visa)\b|\b(?:what|which) (?:sponsorship|visa)\b", short_low):
                return "Not applicable, U.S. Citizen"
            ans = "No" if not prefs["requires_sponsorship_future"] else "Yes"
            return self.match_option(ans, options) if options else ans

        # Authorization to work in a named country other than the U.S. ("Are you legally entitled to work in Canada?"
        # was answered Yes for Instacart, 2026-12-22): the profile holds U.S. authorization only.
        m_ctry = re.search(r"\b(?:authori[sz]ed|entitled|eligible|permitted|right|allowed|legally able)\b[^?.]{0,25}\bwork\b[^?.]{0,20}\bin\s+(?:the\s+)?"
                           r"(canada|mexico|united kingdom|uk|ireland|germany|france|spain|india|australia|singapore|israel|netherlands|poland|japan|brazil|european union|eu|the eu)\b", short_low)
        if m_ctry and not re.search(r"\b(?:united states|u\.s\.|usa|america)\b|(?<!let )(?<!tell )(?<!give )(?<!inform )(?<!contact )\bus\b", short_low):
            return self.match_option("No", options) if options else "No"

        if not is_restrictive_agreement_q and (
            is_auth_without_sponsorship
            or is_pure_work_auth_short
            or "without sponsorship" in low
            or "authorized to work" in low
            or "legally authorized" in low
            or "lawfully authorized" in low
            or "allowed to work" in low
            or "lawfully allowed" in low
            or "legally allowed" in low
            or "legally able to work" in low
            or "lawfully able to work" in low
            or "legally eligible to work" in low
            or "lawfully eligible to work" in low
            or "eligible to work" in low
            or "eligible for employment" in low
            or "eligible to be hired" in low
            or "eligible to get hired" in low
            or "eligible for hire" in low
            or "authorized for employment" in low
            or "eligibility to work" in low
            or "eligibility for employment" in low
            or "proof of eligibility" in low
            or "proof of work authorization" in low
            or "proof of authorization" in low
            or "right to work" in low
            or "entitled to work" in low
            or "permitted to work" in low
            or "legally permitted" in low
            or "unrestricted right to work" in low
            or "legal right to work" in low
            or "legal us work authorization" in low
            or "are you a u.s. citizen" in low
            or "are you a us citizen" in low
            or "are you a united states citizen" in low
            or "citizen of the united states" in low
            or "citizen of the u.s." in low
            or "citizen of the us" in low
            or "citizen of the country you'll be employed in" in low
            or "citizen of the country you will be employed in" in low
            or "citizenship status" in short_low
            or "work authorization status" in short_low
            or "work authorization" in short_low
        ):
            if options:
                for opt in options:
                    ol = opt.lower()
                    if ("for any employer" in ol or "citizen" in ol or "permanently authorized" in ol or "authorized" in ol or "permitted" in ol) and "not " not in ol and "non-" not in ol and "temporary" not in ol and "present employer only" not in ol:
                        return opt
            ans = "Yes" if prefs["authorized_to_work_us"] else "No"
            return self.match_option(ans, options) if options else ans

        # --- 5b. Accommodation Requests vs. Essential Job Functions + Standard Knockout Filters ---
        # First: Separate "Need/Require Interview or Application Accommodation?" (No / blank follow-up) from "Essential Functions" (Yes)
        is_essential_functions_q = (
            "essential functions" in low
            or "essential duties" in low
            or ("with or without" in low and "accommodation" in low)
            or ("able to perform" in low and "accommodation" in low)
        )
        # Only when the question itself is about accommodation, not a side note ("If you need an accommodation, we'll
        # partner with you... Are you able to commit to the office on Anchor Days?")
        _q_sentences = [x for x in re.split(r"(?<=[.!?])\s+", short_low) if x.strip()]
        _last_q = next((x for x in reversed(_q_sentences) if x.strip().endswith("?")), _q_sentences[-1] if _q_sentences else short_low)
        accommodation_is_the_question = "accommodation" in _last_q or not re.search(
            r"\b(?:commit|office|offices|onsite|on-site|in person|in-person|relocat\w*|able to work|adhere|agree|acknowledge|confirm|available)\b", _last_q
        )
        if not is_essential_functions_q and accommodation_is_the_question and ("accommodation" in low or "adjustments to the recruitment" in low or "adjustments we can make" in low):
            if not options and any(w in low for w in ("if yes", "please describe", "please specify", "describe the", "specify the", "what accommodation", "details")):
                return ""
            if options:
                return self.match_option("No", options)  # never guess the first option
            if short_low.startswith(("do you ", "will you ", "would you ", "are you requesting")):
                return "No"
            return ""

        is_legal_age_q = (
            not any(gk in low for gk in ("government", "household member", "relative", "conflict of interest", "18 u.s.c", "18 usc"))
            and (
                "at least 18" in low
                or "18 years of age" in low
                or "over the age of 18" in low
                or "age 18" in low
                or "18 or over" in low
                or "18 or older" in low
                or "18 and older" in low
                or "18+" in low
                or "age 21" in low
                or "21 years of age" in low
                or "21 or older" in low
                or "21 or over" in low
                or "21+" in low
                or "legal working age" in low
                or "legal age to work" in low
                or "minimum age" in low
                or (re.search(r"\b18\b", short_low) and any(w in short_low for w in ("age", "old", "over", "older", "years of age", "+", "at least")))
            )
        )

        # Demographic Age Bracket Question (e.g., Sierra: 'What is your current age?')
        if not is_legal_age_q and (
            "what is your current age" in low
            or "what is your age" in low
            or "age bracket" in low
            or "age group" in low
            or "age range" in low
            or short_low in ("age", "your age", "current age")
        ):
            if options:
                for age_pref in ("30-39", "30 - 39", "35-44", "35 - 44", "25-39", "30-44", "25-34", "25 - 34", "prefer not", "decline", "18-39", "18+"):
                    for opt in options:
                        if age_pref in opt.strip().lower():
                            return opt
                for opt in options:
                    ol = opt.strip().lower()
                    if not any(bad_age in ol for bad_age in ("under 18", "< 18", "60", "65", "50-59", "55-64", "18-24")):
                        return opt
            return "35"

        is_degree_polar_q = (
            any(
                deg_k in low
                for deg_k in (
                    "bachelor's degree", "bachelors degree", "bachelor degree", "ba/bs", "bs/ba",
                    "master's degree", "masters degree", "mba", "college degree", "university degree",
                    "4-year degree", "four-year degree",
                )
            )
            and (
                is_binary_yn_opts
                or short_low.startswith(("do you ", "have you ", "are you ", "did you "))
            )
        )

        if (
            is_legal_age_q
            or is_degree_polar_q
            or "background check" in low
            or "drug test" in low
            or "drug screen" in low
            or is_essential_functions_q
            or (("driver's license" in low or "drivers license" in low) and "commercial" not in low)
            or "bachelor's degree or" in low
            or "high school diploma" in low
        ):
            return self.match_option("Yes", options) if options else "Yes"

        # --- 6. Relocation / Hybrid / In-Office / Travel ---
        # Separate 'Do you require relocation assistance?' (No) from 'Are you open/willing to relocate?' (Yes)
        if (
            ("relocation assistance" in low or "relocation support" in low or "relocation package" in low or "relocation sponsorship" in low)
            and any(r_cue in low for r_cue in ("require", "need", "will not provide", "does not provide", "not offer"))
        ):
            return self.match_option("No", options) if options else "No"

        if ("relocat" in low or "current or future situation" in low or "physically based in the office" in low) and not short_low.startswith(
                ("describe ", "tell us ", "tell me ", "explain ", "walk us through ", "share an example ", "share ")):
            ans = "Yes" if prefs["open_to_relocation"] else "No"
            if options:
                if prefs["open_to_relocation"]:
                    for kw in ("willing to relocate", "open to relocating", "open to relocation", "plan to relocate", "relocate", "anywhere", "nationwide", "yes", "open", "willing", "currently live", "local", "statewide"):
                        for opt in options:
                            ol = opt.lower()
                            if kw in ol and "not " not in ol and "unable" not in ol and not ol.startswith("no"):
                                return opt
                matched = self.match_option(ans, options)
                if matched and matched.strip().lower() not in ("select one", "select an option"):
                    return matched
                if not prefs["open_to_relocation"]:
                    for kw in ("not interested", "no", "none"):
                        for opt in options:
                            if kw in opt.lower():
                                return opt
            return ans

        if (
            "in-person" in low
            or "in-office" in low
            or "work in an office" in low
            or "regularly commute" in low
            or "from our" in low
            or "days per week" in low
            or "hybrid" in low
            or "on-site" in low
            or "onsite" in low
            or "office listed for this role" in low
            or "work from a " in low
        ):
            if options and self._is_relocation_needed_for_job(company, job_title):
                for opt in options:
                    ol = opt.lower()
                    if ("relocat" in ol or "willing to relocate" in ol or "open to relocation" in ol) and not ol.startswith("no"):
                        return opt
            ans = "Yes" if prefs["open_to_hybrid_in_office"] else "No"
            return self.match_option(ans, options) if options else ans

        if "fluent in any of these languages" in low or "which of these languages" in low or "languages do you speak" in low:
            if options:
                for opt in options:
                    if "english" in opt.lower():
                        return opt
                if not required:
                    return ""
                for opt in options:
                    if "none" in opt.lower() or "prefer not" in opt.lower() or "n/a" in opt.lower():
                        return opt
            return "English" if required else ""

        if "travel" in low and ("willing" in low or "open" in low or "able" in low or "%" in low):
            return self.match_option("Yes", options) if options else "Yes"

        # --- 6b. Education vs. Employment Repeater Section Fields ---
        edu_list = self.profile.get("education") or []
        edu_idx = rep_idx if (rep_idx is not None and 0 <= rep_idx < max(1, len(edu_list))) else 0
        if "school" in fname or short_low in ("school", "school*", "university", "institution", "school or university"):
            self._last_repeater_context = ("education", edu_idx)
            if edu_idx > 0 and edu_idx < len(edu_list):
                return edu_list[edu_idx].get("school") or persona.text("school_answer")
            return persona.text("school_answer")
        if "degree" in fname or short_low in ("degree", "degree*"):
            self._last_repeater_context = ("education", edu_idx)
            if edu_idx > 0 and edu_idx < len(edu_list):
                b_deg = edu_list[edu_idx].get("degree") or "Bachelor's Degree"
                return self.match_option(b_deg, options) if options else b_deg
            if options:
                for kw in ("master of business administration", "m.b.a.", "mba", "master's degree", "masters"):
                    for opt in options:
                        if kw in opt.lower():
                            return opt
            return "Master of Business Administration (M.B.A.)"
        if (
            "discipline" in fname
            or short_low in (
                "discipline", "discipline*", "major", "major*", "what is your major", "what is your major?",
                "field of study", "field of study*", "what was your field of study", "what is your field of study",
                "area of study", "concentration",
            )
            or ("what is your major" in short_low and "highest level" not in short_low)
        ):
            self._last_repeater_context = ("education", edu_idx)
            if edu_idx > 0 and edu_idx < len(edu_list):
                b_disc = edu_list[edu_idx].get("discipline") or "Business Administration"
                return self.match_option(b_disc, options) if options else b_disc
            if options:
                for kw in ("business administration", "business", "management", "operations", "supply chain", "other"):
                    for opt in options:
                        if kw in opt.lower():
                            return opt
            return "Business Administration"

        is_emp_date_ctx = (
            rep_sec == "employment"
            or (rep_sec != "education" and self._last_repeater_context[0] == "employment")
        )
        month_num_to_name = {
            "01": "January", "1": "January", "02": "February", "2": "February",
            "03": "March", "3": "March", "04": "April", "4": "April",
            "05": "May", "5": "May", "06": "June", "6": "June",
            "07": "July", "7": "July", "08": "August", "8": "August",
            "09": "September", "9": "September", "10": "October",
            "11": "November", "12": "December",
        }
        if "start-month" in fname or "start-date-month" in fname or "start date month" in short_low:
            if is_emp_date_ctx:
                raw_sm = str(target_role.get("start_month") or "").strip()
                sm_name = month_num_to_name.get(raw_sm) or str(target_role.get("start_date") or "April 2025").split()[0]
                return self.match_option(sm_name, options) if options else sm_name
            return self.match_option("August", options) if options else "August"
        if "end-month" in fname or "end-date-month" in fname or "end date month" in short_low:
            if is_emp_date_ctx:
                if target_role.get("is_current", role_idx == 0):
                    if not required:
                        return ""
                    now_m = datetime.now().strftime("%B")
                    return self.match_option(now_m, options) if options else now_m
                raw_em = str(target_role.get("end_month") or "").strip()
                em_name = month_num_to_name.get(raw_em) or str(target_role.get("end_date") or "April 2025").split()[0]
                return self.match_option(em_name, options) if options else em_name
            return self.match_option("May", options) if options else "May"
        if "start-year" in fname or "start-date-year" in fname or "start date year" in short_low:
            if is_emp_date_ctx:
                sy = str(target_role.get("start_year") or "").strip()
                if not sy:
                    ym = re.search(r"\b(20\d{2}|19\d{2})\b", str(target_role.get("start_date") or "2025"))
                    sy = ym.group(1) if ym else "2025"
                return sy
            return "2020"
        if "end-year" in fname or "end-date-year" in fname or "end date year" in short_low:
            if is_emp_date_ctx:
                if target_role.get("is_current", role_idx == 0):
                    return str(datetime.now().year) if required else ""
                ey = str(target_role.get("end_year") or "").strip()
                if not ey:
                    ym = re.search(r"\b(20\d{2}|19\d{2})\b", str(target_role.get("end_date") or "2025"))
                    ey = ym.group(1) if ym else "2025"
                return ey
            return "2022"

        # --- 7. Start Date / Timeline / Notice Period (Simplified, Direct, Non-Robotic) ---
        if (
            "notice period" in low
            or "how much notice" in low
            or "what is your notice" in low
            or "notice do you require" in low
            or "notice to your current" in low
        ):
            return "Two weeks"

        if (
            ("earliest" in low and "start" in low)
            or "when can you start" in low
            or "want to start working" in low
            or "like to start working" in low
            or "preferred start date" in low
            or "start date" in short_low
            or "date available" in low
            or re.search(r"\b(?:available|able|ready) to (?:start|begin|commence|join)\b|\bwhen (?:could|would|can|will) you (?:start|begin|join)\b", low)
        ):
            return earliest_start_date("%Y-%m-%d" if field_type == "date" else "%m/%d/%Y")

        if "deadline" in low or "timeline consideration" in low:
            return "No deadlines, available two weeks after offer."

        # --- 7a. Nationality / citizenship asked on its own: a U.S. citizen ---
        if re.fullmatch(r"(?:your |what is your )?(?:nationality|citizenship|country of citizenship|citizenship country)(?: \(.*\))?", short_low.strip(" *?:✱")):
            if options:
                for want in ("united states of america", "united states", "american", "u.s.", "usa", "us"):
                    for o in options:
                        ol = o.strip().lower()
                        if ol == want or ol.startswith(want + " ") or ol.startswith(want + ",") or ol.startswith(want + "("):
                            return o
                return None
            return "American" if "nationality" in short_low else "United States"

        # --- 7b. Conditional Visa Type / Accommodations / Referral Name Fields ---
        if "what type of visa" in low or "what sponsorship would you require" in low:
            return "Not applicable, U.S. Citizen" if required else ""
        if "basis of your current employment authorization" in low:
            return "U.S. Citizen (permanent authorization, no expiration)" if required else ""
        if (
            "accommodations to interview" in low
            or "additional accommodations" in low
            or "adjustments to the recruitment" in low
            or "adjustments we can make" in low
            or re.search(r"\b(?:adjustments?|accommodations?)\b[^?]{0,50}\b(?:recruitment|interview|hiring|application|assessment|selection)", low)
        ):
            if options:
                return self.match_option("No", options)  # never guess the first option
            return "No accommodations needed." if required else ""
        if not options and (
            ("referred" in low or "referral" in low or "know any current" in low)
            and ("name" in low or "who" in low or "specify" in low or "enter" in low or "employee" in low)
        ):
            return "No" if ("did a current" in low or "do you know" in low) and required else ("Not applicable" if required else "")

        # --- 8. Company History, Clearance, Export Controls, Conflict of Interest ---
        if "clearance" in low or "polygraph" in low:
            is_eligibility_only = (
                ("eligib" in low or "able to obtain" in low or "willing to obtain" in low or "obtain and maintain" in low)
                and "ever held" not in low
                and "currently hold" not in low
                and "clearance level" not in low
                and "polygraph" not in low
            )
            if is_eligibility_only:
                if options:
                    for opt in options:
                        ol = opt.lower()
                        if "eligible" in ol and "hold" not in ol and "active" not in ol:
                            return opt
                        if "n/a" in ol or "never held" in ol:
                            return opt
                return self.match_option("Yes", options) if options else "Yes"
            if options:
                for opt in options:
                    ol = opt.strip().lower()
                    if (
                        ol == "no"
                        or ol.startswith("no,")
                        or ol.startswith("no ")
                        or "never" in ol
                        or "none" in ol
                        or "n/a" in ol
                        or "not applicable" in ol
                        or "do not hold" in ol
                        or "not held" in ol
                    ):
                        return opt
            return self.match_option("No", options) if options else ("N/A" if "level" in low or "which" in low or "type" in low else "No")

        if "school location" in low:
            return persona.text("school_location")

        # Conditional 'If no, please identify your most recent country of citizenship... If yes, select N/A' (e.g. CoreWeave)
        if not is_positive_exp_followup and (
            "(not applicable)" in low
            or (
                any(na_p in low for na_p in ("select 'n/a'", 'select "n/a"', "select n/a", "enter n/a", "enter 'n/a'", 'enter "n/a"', "type n/a", "put n/a", "write n/a"))
                and (bool(options) or is_neg_conditional_domain or ("if no" in short_low and "if yes" not in short_low))
            )
            or (
                ("if no" in short_low or "if not" in short_low or "if you answered no" in short_low)
                and any(c_k in low for c_k in ("country of citizenship", "permanent residency", "citizenship", "nationality", "not applicable"))
            )
        ):
            if options:
                for na_target in ("n/a", "not applicable", "none", "united states", "united states of america"):
                    for opt in options:
                        if opt.strip().lower() == na_target:
                            return opt
            return "N/A" if required else ""

        # Dual Citizenship / Other Citizenship / Sanctioned or Embargoed Countries (Iran, Cuba, Syria, North Korea, Pakistan, Crimea, Donetsk, Luhansk, Sudan, Belarus, Venezuela, Afghanistan, etc.)
        if not is_hispanic_eeo_q and not has_explicit_us_citizen_opt and (
            any(sc in low for sc in sanctioned_or_restricted_countries)
            or is_standalone_refugee_or_asylee_q
            or "additional citizenship" in low
            or "dual citizenship" in low
            or "dual nationality" in low
            or "second citizenship" in low
            or "other citizenship" in low
            or "foreign citizenship" in low
            or "citizen of another" in low
            or "citizen of any other" in low
            or "citizenship in any other" in low
            or "hold citizenship in" in low
            or "nationality other than" in low
            or "in which country did you obtain citizenship" in low
        ):
            if options:
                for opt in options:
                    ol = opt.strip().lower()
                    if ol in ("no", "none", "none of the above", "not applicable", "n/a", "united states", "united states of america", "other"):
                        return opt
                for opt in options:
                    ol = opt.strip().lower()
                    if ol.startswith("no,") or ol.startswith("no ") or "do not" in ol or "not applicable" in ol or "none of" in ol:
                        return opt
            if "in which country" in low and not options:
                return "United States"
            return self.match_option("No", options) if options else "No"

        if not _EXP_NOT_STATUS(short_low) and (
                "export control" in low or "arms export" in low or bool(re.search(r"\b(?:itar|ear)\b", low)) or "protected individual" in low or "u.s. person" in low):
            if options:
                for opt in options:
                    ol = opt.lower()
                    if ("citizen" in ol and "not a citizen" not in ol and "non-citizen" not in ol) or "u.s. person" in ol or ol.strip() == "yes":
                        return opt
            return self.match_option("Yes", options) if options else "Yes"

        # --- 8a. Current & Prior Company Employment ("Do you currently work at [Company]?" / "Have you ever worked for [Company]?") ---
        is_gov_or_coi_employment_q = any(
            gk in low
            for gk in (
                "government", "armed forces", "military", "served", "department of defense",
                "federal", "civilian", "official", "legislat", "parliament", "state-owned",
                "regulatory", "government procurement", "federal procurement", "public procurement", "procurement official", "contracting officer",
                "any of the following", "within the last three", "within the last 3",
                "deloitte", "pwc", "pricewaterhouse", "ernst", "kpmg", "auditor",
                "healthcare professional", "active license"
            )
        )
        # Current Employee Guard (strictly scoped to current internal employment phrasing; never bare 'affiliate' or 'subsidiary')
        is_current_emp_only_q = bool(
            re.search(
                r"\bcurrently\s+(?:work|employed|working)\s+(?:at|for|by|with)\b"
                r"|\bcurrent\s+(?:employee|colleague|team member|worker)\b"
                r"|\bactive\s+employee\b"
                r"|\binternal\s+(?:candidate|applicant)\b",
                low,
            )
        ) and not any(past_k in low for past_k in ("ever been", "ever worked", "previously", "former", "in the past"))
        if not is_gov_or_coi_employment_q and is_current_emp_only_q:
            comp_low = (company or "").strip().lower()
            named_non_amazon = any(
                other_co in low
                for other_co in (
                    "cvs", "aetna", "minuteclinic", "oak street", "signify", "miter",
                    "alphabet", "google", "capital one", "deloitte", "pwc", "kpmg", "ernst",
                    "deutsche telekom", "softbank", "authorized dealer", "northrop", "expedia",
                    "anduril", "crowdstrike", "visa", "amgen", "adyen", "thomson reuters", "cushman", "t-mobile",
                )
            )
            is_current_contractor_q = "current contractor" in low or "currently working as a contractor" in low or "as a contract" in low or "provided services" in low
            is_amazon_target = (not named_non_amazon) and (not is_current_contractor_q) and company_matches(comp_low, ("amazon", "aws"))
            ans = "Yes" if is_amazon_target else "No"
            return self.match_option(ans, options) if options else ans

        if not is_gov_or_coi_employment_q and (
            "ever been employed" in low
            or "been employed by" in low
            or "been employed or" in low
            or ("employed with" in low and not re.search(r"\b(?:while|when|once|if)\s+(?:you are\s+|you're\s+)?employed with\b", low))
            or "directly employed" in low
            or "authorized dealer" in low
            or "ever been an employee" in low
            or "employee, intern" in low
            or "temp, vendor" in low
            or ("current or former" in low and any(w in low for w in ("employee", "intern", "vendor", "contractor", "temp")))
            or "previously employed" in low
            or "previously worked for" in low
            or "previously worked at" in low
            or "ever worked for" in low
            or "ever worked at" in low
            or "worked at " in low
            or "former employee" in low
            or bool(re.search(r"\bformer\b.*\b(?:employee|worker|contractor|intern)\b", low))
            or "worked as an employee or contractor" in low
            or "working as a contractor" in low
            or "worked as a contractor" in low
            or "as a contractor" in low
            or "as a contract " in low
            or "contract worker" in low
            or "current contractor" in low
            or "contingent worker" in low
            or "performed services" in low
            or "provided services" in low
            or "provide services" in low
            or (
                ("affiliates in any capacity" in low or "subsidiaries or affiliates" in low)
                and any(emp_w in low for emp_w in ("employed", "worked", "employee", "worker", "contractor", "intern", "services"))
            )
        ):
            comp_low = (company or "").strip().lower()
            named_other = any(other_co in low for other_co in ("alphabet", "google", "capital one", "deloitte", "pwc", "kpmg", "ernst", "deutsche telekom", "softbank", "authorized dealer", "northrop", "expedia", "anduril", "crowdstrike", "visa", "amgen", "adyen", "thomson reuters", "cushman", "t-mobile", "3m", "epic", "pricewaterhouse"))
            is_current_contractor_q = "current contractor" in low or "currently working as a contractor" in low or "as a contract" in low or "provided services" in low or "provide services" in low
            is_prior_employer = (not named_other) and (not is_current_contractor_q) and company_matches(comp_low)
            ans = "Yes" if is_prior_employer else "No"
            return self.match_option(ans, options) if options else ans

        # --- 8a2. Explicit Regulated License / Clinical Professional Guard (No Short State/Driver Collisions) ---
        is_non_commercial_driver_lic = ("driver's license" in low or "drivers license" in low or "driver license" in low) and "commercial" not in low
        if not is_non_commercial_driver_lic and (
            "healthcare professional" in low
            or "active license" in low
            or "credential/license number" in low
            or "if licensed in us" in low
            or "state in which you are licensed" in low
            or "pharmacist" in low
            or "pharmacy intern" in low
            or "hours towards licensure" in low
            or "hours towards licens" in low
            or "board of pharmacy" in low
            or "registered nurse" in low
            or "nursing license" in low
            or "doctor of medicine" in low
            or "licensed physician" in low
            or "active bar admission" in low
            or "certified public accountant" in low
            or "commercial driver's license" in low
            or "commercial drivers license" in low
        ):
            if options:
                for opt in options:
                    ol = opt.strip().lower()
                    if ol in ("no", "none", "n/a", "not applicable", "other"):
                        return opt
                if "choose the profession" in low:
                    return ""
                return self.match_option("No", options) or "No"
            if field_type in ("select", "combobox", "radio", "checkbox", "button_pair") or short_low.startswith(("are you ", "do you ", "have you ")):
                return "No"
            return "Not applicable" if required else ""

        # --- 8b. Non-Compete, Restrictive Covenants, Conflict of Interest, Relatives, Known Employees & External Auditors ---
        # First: Positive attestation of having NO restrictions (e.g. Salesforce: 'I attest/confirm that I have no post-government employment restrictions currently in effect')
        if (
            any(att in low for att in ("i attest", "i confirm", "i certify", "attest/confirm"))
            and ("have no " in low or "no post-government" in low or "no restrictions" in low)
        ):
            if options:
                for opt in options:
                    if opt.strip().lower() in ("not applicable", "n/a", "yes", "i agree", "i confirm", "i attest"):
                        return opt
            return self.match_option("Yes", options) if options else "Yes"

        veteran_choice = bool(options) and any(re.search(r"\bnot an? (?:protected )?veteran\b|identify as one or more of the classifications", o.lower()) for o in options)
        if not veteran_choice and (  # a veteran-status dropdown is answered by the EEO rules, not this "No" list
            "non-compete" in low
            or "noncompete" in low
            or "non-solicitation" in low
            or "nonsolicitation" in low
            or "restrictive covenant" in low
            or "bound by any agreement" in low
            or "subject to any agreement" in low
            or "agreement that would restrict" in low
            or "agreement that restricts" in low
            or "contractual obligation" in low
            or "prevent you from performing" in low
            or "prevent you from working" in low
            or "conflict of interest" in low
            or "is a government contractor" in low
            or "does business all over the world" in low
            or "non-u.s. government" in low or "non-us government" in low
            or "foreign government" in low
            or "state government" in low
            or "employed by or served" in low
            or "in any of the following" in low
            # "in the last 3 years" only signals a conflict question when it's about employment/government
            # service, not "Have you led a project in the last 3 years?"
            or (
                bool(re.search(r"\b(?:within|in) the (?:last|past) (?:three \(3\)|3|three) years\b", low))
                and any(w in low for w in ("empl", "worked for", "work for", "government", "public official", "served", "contractor", "consultant", "are you currently, or within"))
            )
            or "outside employment" in low
            or "outside business" in low
            or "side business" in low
            or "advisory, consulting, or board" in low
            or "engage in any outside" in low
            or "false claims act" in low
            or "found liable" in low
            or "violation of the civil" in low
            or "suspended or debarred" in low
            or bool(re.search(r"\brelatives?\b", low))
            or "household member" in low
            or bool(re.search(r"\brelated to (?:any|an?|someone|anybody|current|employees?|staff|members?|board|persons?|people)\b", low))
            or "family member" in low
            or "immediate family" in low
            or "close personal relationship" in low
            or "personal relationship with" in low
            or "do you know anyone" in low
            or "know anyone who" in low
            or "know any current" in low
            or "has been or is employed" in low
            or "friends or relatives" in low
            or "friends or family" in low
            or "friends or professional colleagues" in low
            or "professional colleagues working" in low
            or "deloitte" in low
            or "pwc" in low
            or "pricewaterhouse" in low
            or "ernst & young" in low
            or "kpmg" in low
            or "external auditor" in low
            or "independent auditor" in low
            or "ever interviewed" in low
            or "previously interviewed" in low
            or "previously applied" in low
            or bool(re.search(r"\b(?:employment|work|working|prior|previous) history with\b|\bhistory with (?:us|our|the company|this company)\b", low))
            or bool(company and f"history with {company.lower()}" in low)
            or "current employee" in low
            or "are you a current " in low
            or "worked for the us government" in low
            or "worked for the u.s. government" in low or "worked for the us government" in low
            or "employed by the u.s. government" in low or "employed by the us government" in low
            or "government employment" in low
            or "employee of a u.s." in low or "employee of a us" in low
            or "government agency" in low
            or "government official" in low
            or "debarred" in low
            or "felony" in low
            or "convicted" in low
            or "currently enrolled" in low
            or "intend to enroll in a postgraduate" in low
            or "tax credit" in low
            or "wotc" in low
            or "work opportunity" in low
            or bool(re.search(r"\bsnap\b", low))
            or "food stamps" in low
            or "tanf" in low
            or "afdc" in low
            or "supplemental security income" in low
            or "ssi" in short_low.split()
            or "unemployment compensation" in low
            or "unemployed for" in low
            or "vocational rehabilitation" in low
            or "ticket to work" in low
            or "empowerment zone" in low
            or "rural renewal" in low
            or "conditional certification" in low
            or "sworn statement" in low
            or "targeted group" in low
        ):
            return self.match_option("No", options) if options else "No"

        # --- 8c. Intellectual Property (IP), Prior Inventions, Patents, Copyrights & Trade Secrets ---
        if (
            "intellectual property" in low
            or "prior invention" in low
            or "any invention" in low
            or ("invention" in low and any(w in low for w in ("own", "create", "conceive", "develop", "exclude", "disclose", "list", "attach", "claim", "patent", "agreement", "prior")))
            or "patent" in low
            or ("copyright" in low and "all rights reserved" not in low)
            or "trade secret" in low
            or "proprietary information" in low
            or "encumbered by any" in low
        ):
            # If this is an interview/confidentiality policy undertaking (e.g., Block's 'refraining from sharing any proprietary or trade secret information')
            is_policy_undertaking = (
                any(p in low for p in ("how we interview", "refraining from sharing", "agree to adhere", "agree to these expectations", "i acknowledge", "i certify", "i confirm"))
                or short_low.startswith(("do you agree not to", "do you agree that you will not", "will you comply"))
                or (bool(options) and any("i agree" in o.lower() or "i acknowledge" in o.lower() for o in options) and not any(o.strip().lower() in ("yes", "no") for o in options))
            )
            if is_policy_undertaking:
                if options:
                    return self.match_option("Yes", options)  # never guess the first option
                return "Yes"
            if options or field_type in ("select", "combobox", "radio", "checkbox"):
                return self.match_option("No", options) if options else "No"
            is_list_or_describe_ip = (
                field_type == "textarea"
                or any(w in low for w in ("list ", "describe ", "identify ", "specify ", "if yes", "if applicable", "please provide", "attach "))
                or not short_low.startswith(("do you ", "have you ", "are you ", "will you ", "would you ", "did you ", "is there "))
            )
            if is_list_or_describe_ip:
                return "None" if required else ""
            return "No"

        # --- 9. Policies, Arbitration, Terms, AI Policy, Safe Sender, GDPR Consent, Interview Recording Consent ---
        if (
            "arbitration" in low
            or "ai policy" in low
            or "authenticity and originality" in low
            or "originality of responses" in low
            or "value the authenticity" in low
            or "terms and privacy" in low
            or "privacy policy" in low
            or "privacy notice" in low
            or "read and agree to the privacy" in low
            or "you declare that you have read" in low
            or "i confirm i have read" in low
            or "i confirm that the information" in low
            or "information i provide is true" in low
            or "i acknowledge" in low
            or "i hereby certify" in low
            or "by checking this box" in low
            or "i consent" in low
            or "i agree to allow" in low
            or "retain my data" in low
            or "talent community" in low
            or "safe sender" in low
            or "stay connected" in short_low
            or "metaview" in low
            or "transcribe all your interviews" in low
            or "record and transcribe" in low
            or ("notetaking tool" in low and "interview" in low)
            or "consent" in fname
            or "gdpr" in fname
        ):
            if options:
                matched = self.match_option("Yes", options)
                if matched:
                    return matched
                return None  # no consent-style option found: let the fallback read the options
            return "Yes"

        # --- 9b. Structural Option-Shape Consent Check (e.g., LivaNova Confidentiality Agreement: 'I AGREE' vs 'I DO NOT AGREE') ---
        # Deterministically select affirmative consent BEFORE any LLM fallback whenever options pair agree vs. refuse,
        # unless the prompt explicitly asks about an existing prior-employer restrictive covenant.
        if options and not any(
            rc in low for rc in ("non-compete", "noncompete", "restrictive covenant", "former employer", "current employer", "prevent you from working")
        ):
            has_agree_opt = any(
                any(pos in o.strip().lower() for pos in ("i agree", "i accept", "i acknowledge", "i consent"))
                and "do not" not in o.strip().lower()
                and "don't" not in o.strip().lower()
                for o in options
            )
            has_refuse_opt = any(
                any(neg in o.strip().lower() for neg in ("do not agree", "don't agree", "i decline", "do not accept", "do not consent", "disagree"))
                for o in options
            )
            if has_agree_opt and has_refuse_opt:
                for opt in options:
                    ol = opt.strip().lower()
                    if any(pos in ol for pos in ("i agree", "i accept", "i acknowledge", "i consent")) and "do not" not in ol and "don't" not in ol:
                        return opt

        # --- 10. Compensation / Salary Expectations (exclude behavioral 'Describe a...' essay prompts) ---
        is_essay_prompt = short_low.startswith(("describe ", "tell us ", "explain ", "walk us through ", "share an example "))
        if not is_essay_prompt and ("salary" in low or "compensation" in low or "pay expectation" in low or "pay range" in low):
            if (
                any(s_ok in low for s_ok in (
                    "within the posted salary", "accept the listed salary", "accept the salary", "comfortable with the salary",
                    "comfortable with the listed", "comfortable with the compensation", "within your expectations",
                    "align with your", "meet your expectations", "work for you"
                ))
                or is_binary_yn_opts
            ):
                return self.match_option("Yes", options) if options else "Yes"
            # "annual salary requirements (annual rate = hourly rate x 2080)" is an annual question (Guidehouse got $0-$40k, 2026-12-22)
            is_hourly = any(h in low for h in ("hourly", "per hour", "/hr", "hr rate", "hour rate")) and not re.search(r"\bannual|\byearly|per year|\bx\s*2080|\*\s*2080", low)
            target_sal_str = "85" if is_hourly else str(self._resolve_target_salary_int(company, job_title))
            if options:
                bucket = pick_numeric_bucket(float(target_sal_str), options, unit=1 if is_hourly else 1000)
                return bucket or self.match_option(target_sal_str, options) or self.match_option(str(prefs["desired_salary_target"]), options) or options[-1]
            if field_type == "textarea":
                return prefs["desired_salary_text"]
            return target_sal_str

        # --- 11. Years of Experience & Education ---
        # Range-Safe Experience Minimum Guard: only on binary Yes/No experience questions (excluding age or recency windows)
        is_exp_years_q = (
            "years" in low
            and any(ek in low for ek in ("experience", "exp.", "exp ", "leadership", "working"))
            and not any(age_k in low for age_k in ("years of age", "years old", "within the last", "in the last", "over the last", "past "))
        )
        if is_exp_years_q and (
            is_binary_yn_opts
            or (not options and field_type in ("select", "combobox", "radio", "checkbox", "button_pair"))
            or (not options and short_low.startswith(("do you ", "have you ", "are you ")))
        ):
            rng_m = re.search(r"\b(\d{1,2})\s*(?:[-–—]|to)\s*(\d{1,2})\+?\s*years\b", low)
            if rng_m:
                min_req_yrs = int(rng_m.group(1))
            else:
                single_m = re.search(r"\b(\d{1,2})\s*(?:\+|\s+or\s+more|\s+or\s+greater|\s+plus)?\s*years\b", low)
                min_req_yrs = int(single_m.group(1)) if single_m else 0
            target_yn = "No" if min_req_yrs >= 13 else "Yes"
            # a subject the record never mentions is No ("8-10+ years of experience in export control" was Yes, TerraPower 2026-12-22)
            if target_yn == "Yes" and min_req_yrs >= 1 and self._years_for_topic(short_low) == 0 and (
                    getattr(self, "_years_qualifier_zero", False) or _topic_absent(short_low, _candidate_corpus(self.profile))):
                target_yn = "No"
            # owner-stated exact years (agentic AI 3, financial/budget 6; ruling 2026-12-23): compare, never round up
            if target_yn == "Yes" and min_req_yrs >= 1 and (_AGENTIC_RE.search(short_low) or _FIN_SKILL_RE.search(short_low) or _FIN_INDUSTRY_RE.search(short_low)) \
                    and self._years_for_topic(short_low) < min_req_yrs:
                target_yn = "No"
            return self.match_option(target_yn, options) if options else target_yn

        if "years of experience" in low or "how many years" in low or ("do you have" in low and "years of" in low and options):
            yrs = self._years_for_topic(short_low)
            if options:
                yn_match = self.match_option("Yes", options)
                if yn_match and any(o.strip().lower().startswith("yes") for o in options):
                    return yn_match
                return pick_numeric_bucket(yrs, options) or options[-1]
            return str(yrs)

        # Hands-on SQL / BI / Data Analytics Experience (e.g., Newsbreak, Equip)
        if bool(re.search(r"\bsql\b", low)) and not is_essay_prompt:
            if options:
                if is_binary_yn_opts:
                    return self.match_option("Yes", options) or "Yes"
                for sql_kw in ("intermediate", "working", "proficient", "write queries", "advanced", "regularly", "basic", "yes"):
                    for opt in options:
                        ol = opt.strip().lower()
                        if sql_kw in ol and not ol.startswith("none") and "no experience" not in ol:
                            return opt
                non_none = [o for o in options if not o.strip().lower().startswith(("none", "no ", "never"))]
                if non_none:
                    return non_none[0]
            if short_low.startswith(("do you ", "have you ", "are you ", "can you ")):
                return "Yes"

        if ("highest level of education" in low or "degree" in low) and not is_binary_yn_opts and not short_low.startswith(("do you ", "have you ", "are you ", "did you ")):
            if options:
                for kw in ("mba", "business administration", "m.b.a", "master's degree", "masters degree", "master's", "masters", "master", "graduate"):
                    for opt in options:
                        ol = opt.lower()
                        if kw in ol and not any(bad_d in ol for bad_d in ("partial", "incomplete", "some ", "in progress", "uncompleted")):
                            return opt
            if "what was your field of study" in low or "and what was your" in low:
                return "__NEEDS_LIVE_OPTIONS__"
            return "Master of Business Administration (MBA)"

        if "if other, please specify" in low or "if you selected other" in low or "if (f) other" in low or "previous google" in low or "provide your ldap" in low:
            return "Not applicable" if required else ""

        if "how familiar were you" in low and options:
            for kw in ("already familiar", "heard of"):
                for opt in options:
                    if kw in opt.lower():
                        return opt
            return options[0]

        if "hear about" in low or "how did you hear" in low or "where did you hear" in low or "how did you find" in low or "where did you find" in low or "source" in short_low or re.search(
            r"\b(?:how|where) did you (?:first )?(?:learn|hear) (?:about|of)\b|\bwhere have you seen\b.*\bprior to applying\b", short_low
        ):
            if options:
                non_ref_opts = [o for o in options if "recruiter contacted" not in o.lower() and "referred by" not in o.lower()]
                search_pool = non_ref_opts or options
                for kw in ("linkedin job", "linkedin", "google", "indeed", "company website", "careers page", "job board", "other"):
                    for opt in search_pool:
                        if kw in opt.lower():
                            return opt
                return search_pool[0]
            return prefs["referral_source_default"]

        # --- 12. EEO / Demographics ---
        if fname in ("gender", "eeo[gender]") or "gender" in fname or "gender" in short_low or re.sub(r"[*:]+$", "", short_low).strip() == "sex":
            return self.match_option(eeo["gender"], options) if options else eeo["gender"]
        race_opts = bool(options) and any(re.search(r"\bwhite\b|\basian\b|\bblack\b|two or more", o.lower()) for o in options)
        if (fname == "hispanic_ethnicity" or "hispanic" in fname or "hispanic" in short_low or "latino" in short_low) and not race_opts:
            # (a dropdown listing races is the race question even when its label mentions Hispanic/Latino)
            return self.match_option(eeo["hispanic_ethnicity"], options) if options else eeo["hispanic_ethnicity"]
        if fname in ("race", "eeo[race]") or "ethnicity" in fname or "race" in short_low or "ethnic" in short_low:
            # Option-shape check: if dropdown contains race categories (e.g. Genworth's combined "ethnicity" dropdown),
            # ALWAYS match the profile race instead of grabbing the first "(Not Hispanic or Latino)" option!
            has_race_options = bool(options) and any(
                any(rc in o.strip().lower() for rc in ("white", "asian", "black", "african american", "american indian", "native hawaiian"))
                for o in options
            )
            if "ethnic" in short_low and "race" not in short_low and not has_race_options:
                if options:
                    for opt in options:
                        ol = opt.strip().lower()
                        if (
                            "not hispanic" in ol
                            or "non-hispanic" in ol
                            or "not latino" in ol
                            or "non-latino" in ol
                            or ol == "no"
                            or ol.startswith("no,")
                            or ol.startswith("no ")
                        ):
                            return opt
                return self.match_option(eeo["race"], options) or self.match_option("No", options) or eeo["race"]
            return self.match_option(eeo["race"], options) if options else eeo["race"]
        if ("spouse" in low or "family" in low or "dependent" in low or "domestic partner" in low) and ("veteran" in low or "military" in low or "armed forces" in low or "served" in low):
            return self.match_option("No", options) if options else "No"
        if (
            "national guard" in low
            or "reserves" in low
            or "active duty" in low
            or "current military status" in low
            or "served in the u.s. military" in low or "served in the us military" in low
            or "served in the military" in low
            or "section 4212" in low
        ):
            if options:
                for opt in options:
                    ol = opt.strip().lower()
                    if ol in ("no", "n/a", "not applicable", "none", "never served"):
                        return opt
            return self.match_option(eeo["veteran_status"], options) if options else "No"
        if (
            fname in ("veteran_status", "eeo[veteran]")
            or "veteran" in fname
            or "veteran" in low
            or "military connected" in low
            or any("protected veteran" in o.lower() for o in options)
        ):
            return self.match_option(eeo["veteran_status"], options) if options else eeo["veteran_status"]
        if any(
            dei_k in low
            for dei_k in (
                "lgbt", "2slgbt", "queer", "sexual orientation", "transgender",
                "caregiving", "childcare", "eldercare",
                "neurodiverse", "attention deficit", "dyslexia", "autism",
                "mental or physical health condition", "under-represented group", "underrepresented group",
            )
        ):
            lgbtq_val = str(eeo.get("lgbtq_identity") or "").strip()
            if lgbtq_val and re.search(r"lgbt|queer", low) and not re.search(r"sexual orientation|transgender|under-?represented", low):
                if options:
                    hit = self.match_option(lgbtq_val, options)
                    if hit:
                        return hit
                else:
                    return lgbtq_val
            if options:
                decline_opt = next((o for o in options if _is_decline_option(o.strip().lower())), None)
                if "under-represented" in low or "underrepresented" in low or "sexual orientation" in low:
                    for opt in options:
                        if _is_decline_option(opt.strip().lower()) or opt.strip().lower() == "no":
                            return opt
                # Never fall back to the first option of an identity list (e.g. 'Asexual'): leave it for a human.
                return self.match_option("No", options) or decline_opt or ""
            return "No"
        if fname == "disability_status" or "disability" in fname or "disability" in short_low or "disabled" in short_low:
            return self.match_option(eeo["disability_status"], options) if options else eeo["disability_status"]

        if "employee id" in short_low:
            return ""

        # --- 13. Cover Letter & Optional Open-Ended Gate ---
        if ("cover letter" in short_low or "cover_letter" in fname) and "anything else" not in low and "additional information" not in low:
            if not required:
                return ""
            return "__SKIP_REQUIRED_COVER_LETTER__"

        if not required and ("(optional)" in low or low.startswith("optional")):
            return ""

        if "personal preferences" in low:
            return ""

        if "additional information" in low or "anything else" in low or fname == "comments" or "candidate comments" in low:
            if not required:
                return ""
            reloc_tag = persona.text("reloc_tag_relocating") if self._is_relocation_needed_for_job(company, job_title) else persona.text("reloc_tag_local")
            return persona.text("additional_info_answer", reloc_tag=reloc_tag)

        # --- 13a. Domain Competency, Track Record & Multi-Select Skill Area Prompts (e.g. Western Digital SmartRecruiters) ---
        if "influencing executive leadership" in low or ("without direct reporting authority" in low and "track record" in low):
            if options:
                bad_exec = ("no ", "none", "limited", "minimal", "never", "occasionally", "have not", "haven't", "not had", "not led", "primarily through", "little")
                for kw in ("extensively", "regularly", "proven", "consistently", "frequently", "successfully", "led", "drove", "presented", "influenced", "multiple", "5+"):
                    for opt in options:
                        ol = opt.strip().lower()
                        if kw in ol and not any(bad in ol for bad in bad_exec):
                            return opt
                strong_opts = [o for o in options if not any(bad in o.strip().lower() for bad in bad_exec)]
                if strong_opts:
                    return strong_opts[-1]
            if field_type in ("select", "combobox"):
                return "__NEEDS_LIVE_OPTIONS__"
        if "organizational change management" in low and ("user adoption" in low or "new processes" in low):
            if options:
                bad_cm = ("no ", "none", "limited", "minimal", "never", "have not", "haven't", "not had", "not led", "only participated", "but have not")
                for kw in ("end-to-end", "enterprise", "global", "extensive", "successfully led", "led change", "drove", "designed", "managed", "multiple", "5+", "proven"):
                    for opt in options:
                        ol = opt.strip().lower()
                        if kw in ol and not any(bad in ol for bad in bad_cm):
                            return opt
                strong_opts = [o for o in options if not any(bad in o.strip().lower() for bad in bad_cm)]
                if strong_opts:
                    return strong_opts[-1]
            if field_type in ("select", "combobox"):
                return "__NEEDS_LIVE_OPTIONS__"
        # "Which project management software do you have experience using?": only tools named in the work history
        if re.search(r"project management (?:software|tools?|platforms?|applications?)|(?:software|tools?) .{0,40}manage projects", low):
            history = json.dumps(self.profile.get("chronological_history") or "").lower()
            if options:
                for opt in options:
                    tool = re.sub(r"\(.*?\)", "", opt).strip().lower()
                    if len(tool) >= 3 and not tool.startswith(("none", "other", "no ")) and re.search(rf"\b{re.escape(tool)}\b", history):
                        return opt
            elif field_type in ("select", "combobox", "checkbox"):
                return "__NEEDS_LIVE_OPTIONS__"
        if "supplier management areas" in low or ("hands-on working experience" in low and "select all that apply" in low):
            if options:
                for kw in ("all of the above", "supplier performance", "qbr", "scorecard", "sourcing", "procurement", "contract", "planning", "risk", "execution"):
                    for opt in options:
                        ol = opt.strip().lower()
                        if kw in ol and not ol.startswith(("none", "no experience")):
                            return opt
                non_neg = [o for o in options if not o.strip().lower().startswith(("none", "no "))]
                if non_neg:
                    return non_neg[0]
            if field_type in ("select", "combobox"):
                return "__NEEDS_LIVE_OPTIONS__"

        # --- 13a. "Please confirm you have read the above" style acknowledgements ---
        if options and re.search(r"\b(?:confirm|acknowledge|certify|indicate)\b[^.?]{0,40}\b(?:you |that you )?(?:have )?(?:read|reviewed|understand|understood)\b", low):
            affirm = [o for o in options if o and re.search(r"\b(?:have read|read and|i acknowledge|acknowledged?|i understand|understood|i agree|agree|yes|i confirm|confirmed?|i certify)\b", o.lower())
                      and not re.search(r"\b(?:not|no|don't|do not|haven't|have not|decline|disagree)\b", o.lower())]
            if affirm:
                return affirm[0]

        # --- 13b. Polar Yes/No Question Guardrail (Never allow 'Do you...', 'Have you...', 'Are you...', 'Will you...' or comboboxes to become essays) ---
        is_discrete_field = bool(options) or field_type in ("select", "combobox", "radio", "checkbox")
        is_polar_yes_no = (
            (field_type != "textarea" or (len(short_low) < 160 and not re.search(r"\b(?:if (?:so|yes)|please (?:list|describe|explain|provide|specify|share)|which|what|examples?)\b", short_low)))
            and short_low.startswith((
                "do you ", "have you ", "are you ", "will you ", "would you ", "can you ", "did you ", "were you ", "has anyone ", "is there any "
            ))
            and not any(w in low for w in ("describe ", "explain ", "tell us ", "if yes, please", "if so, who", "additional information"))
        )

        if is_polar_yes_no:
            neg_cues = (
                "sponsorship", "visa", "employer support", "company support", "support to obtain", "support to maintain",
                "obtain or maintain", "maintain authorization", "immigration-related support", "immigration support",
                "visa support", "conflict", "non-compete", "noncompete", "restrict", "covenant",
                "intellectual property", "prior invention", "invention", "patent", "copyright", "trade secret", "proprietary information",
                "outside employment", "engage in any outside", "false claims", "liable", "violation",
                "felony", "convicted", "debarred", "suspended", "government", "official", "auditor", "deloitte",
                "pwc", "kpmg", "ernst", "relative", "relatives", "household member", "family", "know anyone", "know any",
                "employed by", "previously employed", "ever been an", "current or former",
                "worked for", "worked at", "performed services", "provided services", "provide services", "as a contract", "contractor", "contingent",
                "previously", "interviewed", "applied to", "applied for", "applied at", "applied with", "applied here", "accommodations", "adjustments",
                "national guard", "reserves", "active duty", "ever held a security clearance",
                "cuba", "iran", "syria", "north korea", "dprk", "pakistan", "crimea", "donetsk", "luhansk", "sudan", "belarus", "sanctioned", "embargoed",
                "lgbt", "2slgbt", "queer", "caregiving", "neurodiverse", "health condition",
                "spouse", "domestic partner", "dependent of", "uniformed services",
                # factual claims about the candidate's record and background: never default them to Yes
                "criminal", "pending charge", "charges", "arrested", "guilty", "misdemeanor", "disciplin", "terminated",
                "served in", "serving in", "military", "armed forces",
                "were you referred", "been referred", "referred by", "referred to this", "referral", "other employment", "engagements with", "board of directors", "shareholder",
                "consulting firm", "investment bank", "manufacturing plant", "languages other than",
                "tax credit", "wotc", "work opportunity", "snap benefits", "(snap", "food stamps", "tanf", "afdc",
                "supplemental security", "unemployment", "vocational rehabilitation", "ticket to work",
                "empowerment zone", "rural renewal", "targeted group"
            )
            neg_cues = neg_cues + (
                "familial", "romantic", "intimate", "extraprofessional", "extra-professional", "relationship with", "relationships with",
                "personal relationship", "close connection", "connections you may have", "shared financial", "financial interest",
                "partner, principal", "principal, ", "non-compet", "non-solicit",
                "optional practical training", "(opt)", "opt extension", "stem opt", "curricular practical", "(cpt)", "f-1", "h-1b", "h1b", "j-1",
                "finra", "exchange registration", "series 7", "series 63", "state issued", "state-issued", "professional license",
                "subject of", "investigation", "recruitment process", "interview process with", "assigned to work",
            )
            # adverse-record and third-party-representation questions (TerraPower 2026-12-22: "denied access to a Nuclear
            # Power Facility", "NRC enforcement action against you", "Right to Represent agreements with a Staffing Agency"
            # were all answered Yes). Not for reverse wording ("not through a staffing agency") or acknowledgements
            # ("offers may be revoked", "do you agree ...").
            adverse_cues = ("denied", "enforcement action", "order of prohibition", "prohibition order", "administrative order", "consent order", "cease and desist", "against you", "revoked", "disqualified", "barred from", "excluded from",
                            "lawsuit", "litigation", "bankrupt", "right to represent", "staffing agency", "staffing firm",
                            "recruiting agency", "recruitment agency", "search agency", "search firm", "third-party recruiter",
                            "third party recruiter", "represented by")
            adverse_hit = any(c in low for c in adverse_cues) and not re.search(
                r"\bnot (?:represented|through|via|by)\b|\bon your own behalf\b|\bdirectly\b|\b(?:may|might|could|will|can|would) (?:be|result)\b|"
                r"\b(?:agree|accept|acknowledge|certify|understand|aware|consent|comfortable|willing|able to)\b", short_low)
            low_nc = low.replace("unrestricted", "").replace("non-restricted", "")
            # holding a license (medical, professional, state-issued): No, unless the profile lists one; driver's licenses are separate
            holds_license_q = bool(re.search(r"\blicen[sc]", low)) and "driver" not in low and not re.search(r"\b(?:experience|familiar)\b", low)
            if holds_license_q and re.search(r"\blicen[sc]", _certification_corpus(self.profile)):
                holds_license_q = False
            ans = "No" if (holds_license_q or adverse_hit or any(nc in low_nc for nc in neg_cues)) else "Yes"
            acronyms_checked = False
            if ans == "Yes":
                # "Are you currently working as a <role>?": compare with the current title
                m_role = re.match(r"are you currently (?:working|employed|serving) as an? ([a-z][a-z /&-]{2,40}?)(?:\s+(?:for|at|in|on|with)\b|[?,(]|$)", short_low)
                if m_role:
                    cur_title = str((curr or {}).get("title") or "").lower()
                    ans = "Yes" if m_role.group(1).strip() in cur_title else "No"
                # "Do you have GRC / TPRM / SOX experience?": named acronyms must appear somewhere in the candidate's record
                elif (re.search(r"\b(?:experience|familiar|knowledge|background|exposure|worked with|used|certifi\w*|certified|licen[sc]\w*|credential)\b", short_low)
                      or any(a in _CREDENTIAL_ACRONYMS for a in re.findall(r"\b[A-Z][A-Za-z]{1,5}\b", clean_label) if a.upper() == a or a == "PgMP")) and not re.search(
                    r"\bor\s+(?![A-Z]{2})[A-Za-z]{3,}", clean_label
                ):
                    acronyms = [a for a in re.findall(r"\b[A-Z][A-Z0-9&]{1,6}\b", clean_label) if a not in _COMMON_ACRONYMS]
                    if acronyms:
                        acronyms_checked = True
                        is_cred_q = bool(re.search(r"\b(?:certifi\w*|certified|licen[sc]\w*|credential\w*)\b", short_low)) or (
                            any(a.upper() in _CREDENTIAL_ACRONYMS for a in acronyms)
                            and not re.search(r"\b(?:experience|familiar|knowledge|exposure|background|understanding)\b", short_low))
                        corpus = _certification_corpus(self.profile) if is_cred_q else _candidate_corpus(self.profile)
                        def _known(a: str) -> bool:
                            if re.search(r"\b" + re.escape(a.lower()) + r"\b", corpus):
                                return True
                            m_exp = re.search(r"((?:[A-Za-z]+[\s-]+){1,5})\(\s*" + re.escape(a) + r"\s*\)", clean_label)
                            return bool(m_exp and m_exp.group(1).strip().lower() in corpus)
                        if not any(_known(a) for a in acronyms):
                            ans = "No"
                # "Do you have EHR / telehealth / power-generation experience?": Yes only when the topic is in the record
                if ans == "Yes" and not acronyms_checked and _is_experience_claim(short_low) and not _topic_in_record(short_low, _candidate_corpus(self.profile)):
                    ans = "No"
                # financial-services Yes only for experience claims (owner 2026-12-23); employment/offer/prohibition questions stay No
                if ans == "Yes" and _FIN_INDUSTRY_RE.search(short_low) and not (
                        (self.profile.get("work_preferences") or {}).get("worked_in_financial_services_industry")
                        and _is_experience_claim(short_low) and not re.search(r"\b(?:employed by|offer|prohibit\w*|order|sanction\w*|barred)\b", short_low)):
                    ans = "No"
            return self.match_option(ans, options) if options else ans

        # --- 14. Multi-Pass Semantic Question Understanding Engine (Strictly for open-ended text/textarea fields, NEVER combobox/select/radio) ---
        if not is_discrete_field:
            if not required and field_type == "textarea":
                return ""
            essay_ans = self.run_three_pass_question_engine(
                label=clean_label,
                description=clean_desc,
                company=company,
                job_title=job_title,
                required=required,
                field_type=field_type
            )
            if essay_ans is not None:
                self._last_answer_source = "essay"
                return essay_ans
            if not required and (field_type == "textarea" or is_positive_exp_followup):
                return ""

        # --- 14b. "How much experience do you have with <area>?" brackets, graded against the candidate's record ---
        m_area = re.search(r"how (?:much|many years of) experience (?:do )?you have (?:working )?(?:with|in) (.+?)[\s?*.:]*$", short_low)
        if m_area and options:
            pick = _experience_bracket(m_area.group(1), options, self.profile)
            if pick:
                return pick

        # --- 15. Check Learned Memory Only for Short Factual Dropdown/Radio/Input Fields ---
        learned_map = self.memory.get("learned_answers", {})
        for mem_key in (short_low, low):
            if not mem_key:
                continue
            if mem_key in learned_map:
                entry = learned_map[mem_key]
                saved = self._sanitize_outbound_answer(entry.get("answer", ""))
                if saved and entry.get("field_type") != "textarea" and len(saved) <= 80:
                    self._last_answer_source = "memory"
                    return self.match_option(saved, options) if options else saved

        # --- 16. Layer 2 Local Ollama Smart Question & Option Parser (qwen2.5:3b) + Safe Fallbacks ---
        if required and is_discrete_field:
            neg_cues = (
                "sponsorship", "visa", "employer support", "company support", "support to obtain", "support to maintain",
                "obtain or maintain", "maintain authorization", "immigration-related support", "immigration support",
                "visa support", "conflict", "non-compete", "felony", "convicted",
                "intellectual property", "prior invention", "invention", "patent", "copyright", "trade secret", "proprietary information",
                "government", "previously", "employed by", "ever been an", "current or former",
                "relatives", "know anyone", "family", "tax credit", "wotc", "work opportunity",
                "snap", "food stamps", "tanf", "afdc", "supplemental security", "unemployment",
                "vocational rehabilitation", "ticket to work", "empowerment zone", "rural renewal",
                "targeted group"
            )
            if any(nc in low for nc in neg_cues):
                return self.match_option("No", options) if options else "No"

            # Check if this is a binary Yes/No field where label is corrupted, degraded, or pure option text
            # E.g. "Yes\n\nNo", "Yes", "No", "Select an option", ""
            lbl_words = [w.lower() for w in re.findall(r"[a-zA-Z]+", clean_label)]
            placeholder_words = {"yes", "no", "select", "one", "option", "options", "choice", "choices", "an", "a", "the", "please", "pick", "choose"}
            is_pure_opts = (not lbl_words) or (len(lbl_words) <= 4 and all(w in placeholder_words for w in lbl_words)) or len(clean_label.strip()) <= 3
            clean_opts_low = [o.strip().lower() for o in options]
            is_binary_yn = len(options) == 2 and any(o in ("yes", "true", "i agree") for o in clean_opts_low) and any(o in ("no", "false") for o in clean_opts_low)

            if is_binary_yn and is_pure_opts:
                # Corrupted/unreadable label with Yes/No options:
                # Defaulting to "No" is a fatal knockout disqualifier!
                # Compliance guard guarantees "Yes" for age/eligibility/work auth
                return self.match_option("Yes", options) or "Yes"

            if options and not is_pure_opts:
                try:
                    from ollama_helper import ask_ollama_question_fallback
                    ol_pick = ask_ollama_question_fallback(
                        label=clean_label,
                        field_type=field_type,
                        options=options,
                        company=company,
                        job_title=job_title,
                        description=clean_desc,
                    )
                    if ol_pick:
                        self._last_answer_source = "ollama_fallback"
                        return ol_pick
                except Exception:
                    pass
            if not options and field_type in ("select", "combobox") and not short_low.startswith((
                "do you ", "have you ", "are you ", "will you ", "would you ", "can you ", "did you ", "were you ", "is there "
            )):
                return "__NEEDS_LIVE_OPTIONS__"
            # Last resort after rules and Ollama found nothing: a guess, so it must never be learned.
            self._last_answer_source = "fallback_guess"
            yn = self.match_option("Yes", options) if options else "Yes"
            if yn:
                return yn
            # No rule, no model answer, no Yes option: leave it for a human (the filler reports it and notifies)
            # instead of guessing the first option.
            self._last_answer_source = "needs_human"
            return ""

        if required and not is_discrete_field:
            if "how many" in low and "year" in low:
                return str(self._years_for_topic(short_low))
            if field_type == "number" or "how many" in low:
                self._last_answer_blanket = True
                return "10"
            if field_type != "textarea" and not any(w in low for w in ("explain", "describe", "elaborate")) and any(k in low for k in ("if yes", "if applicable", "please specify", "if other", "dates of employment", "dates of contract")):
                return "Not applicable"
            if field_type == "textarea" or short_low in ("why", "why?") or any(w in low for w in ("describe ", "tell us ", "tell me ", "explain ", "briefly ", "why ", "walk us through ", "share ")):
                return self.generate_custom_essay_with_backoff(
                    prompt_label=clean_label,
                    job_description=clean_desc,
                    company=company,
                    job_title=job_title
                )
            try:
                from ollama_helper import ask_ollama_question_fallback
                ol_short = ask_ollama_question_fallback(
                    label=clean_label,
                    field_type=field_type,
                    options=[],
                    company=company,
                    job_title=job_title,
                    description=clean_desc,
                )
                if ol_short:
                    self._last_answer_source = "ollama_fallback"
                    return ol_short
            except Exception:
                pass
            return "Not applicable"

        return None

    @staticmethod
    def _clean_natural_english(text: str) -> str:
        """
        Ensures open-ended prose answers read in clean, natural English with ZERO em-dashes,
        ZERO en-dashes, and ZERO word-slashes (e.g., 'defense/aerospace' -> 'defense and aerospace').
        Explicitly skips URLs, email addresses, numeric dates, and option tokens.
        """
        if not text:
            return ""
        s = str(text).strip()
        # Never touch URLs, emails, numeric dates (MM/DD/YYYY or YYYY-MM-DD), or sentinel tokens
        if (
            s.startswith(("http://", "https://", "www.", "__SKIP_"))
            or "@" in s
            or "linkedin.com" in s.lower()
            or "github.com" in s.lower()
            or re.fullmatch(r"[\d/\-\.\s\+()]+", s)
        ):
            return s
        # Replace em-dashes, en-dashes, and spaced double-hyphens with natural commas or 'to'
        s = re.sub(r"(\d)\s*[–—]\s*(\d)", r"\1 to \2", s)
        s = re.sub(r"\s*[—–]\s*", ", ", s)
        s = re.sub(r"\s+--\s+", ", ", s)
        # Strip Workday/ATS forbidden characters (< > [ ] " { } \) from prose
        s = s.replace("“", "").replace("”", "").replace('"', "")
        s = s.replace("[", "(").replace("]", ")").replace("{", "(").replace("}", ")")
        s = s.replace("<", "").replace(">", "").replace("\\", " ")
        # Replace common slash shorthands in prose sentences
        s = re.sub(r"(?i)\band/or\b", "and", s)
        s = re.sub(r"(?i)\bn/a\b", "Not applicable", s)
        s = re.sub(r"\b([A-Za-z]+)/([A-Za-z]+)/([A-Za-z]+)\b", r"\1, \2, and \3", s)
        s = re.sub(r"\b([A-Za-z]+)/([A-Za-z]+)\b", r"\1 and \2", s)
        # Clean up any double punctuation or extra spaces
        s = re.sub(r",\s*,+", ",", s)
        s = re.sub(r"\s{2,}", " ", s).strip()
        return s

    def select_matching_star_story(
        self,
        question_text: str,
        required_topics: List[str],
        company_key: str,
        seed_val: int = 0
    ) -> Optional[str]:
        """
        Evaluates all 24 STAR stories in star_stories_bank.json:
          1. 'Does this story fit and answer the question? Yes or No?' (Topic & keyword alignment check)
          2. Rotates evenly across all matching stories (avoiding cherry-picking the same story repeatedly).
        """
        if not self.star_stories:
            return None

        q_low = (question_text or "").lower()
        req_set = set(required_topics or [])

        # Infer additional topic cues directly from the question text
        inferred_topics = set(req_set)
        keyword_topic_map = {
            "complex": ["complex_project", "complex_problem"],
            "project": ["complex_project", "project_delivery", "build_from_scratch"],
            "forecast": ["forecasting", "capacity_model"],
            "capacity": ["capacity_model", "capacity_optimization", "resource_planning"],
            "scratch": ["build_from_scratch"],
            "process": ["process_improvement", "process_ritual", "standardization", "sops"],
            "ritual": ["process_ritual", "tracking_system", "team_adoption"],
            "tracking": ["tracking_system", "data_analytics", "visibility"],
            "adopt": ["team_adoption", "change_management", "influence"],
            "roadblock": ["roadblock", "obstacle", "tight_deadline"],
            "obstacle": ["obstacle", "roadblock", "root_cause"],
            "disagree": ["disagreement", "pushback", "stakeholder_pushback", "unpopular_stance"],
            "pushback": ["pushback", "stakeholder_pushback", "influence"],
            "resist": ["team_adoption", "pushback", "change_management"],
            "budget": ["budget", "cost_management", "cost_savings", "frugality"],
            "cost": ["cost_savings", "cost_management", "budget"],
            "financial": ["financial_turnaround", "financial_accountability", "budget"],
            "billing": ["billing", "quote_to_cash", "deal_to_billing", "financial_turnaround"],
            "quote": ["quote_to_cash", "deal_to_billing", "contracts"],
            "contract": ["contracts", "quote_to_cash", "vendor_management"],
            "client": ["client_trust", "difficult_customer", "client_management", "account_expansion"],
            "customer": ["customer_experience", "customer_needs", "difficult_customer", "client_trust"],
            "vendor": ["vendor_management", "partner_alignment"],
            "partner": ["partner_alignment", "vendor_management"],
            "team": ["team_restructure", "underperforming_team", "team_adoption", "coaching", "leadership"],
            "mistake": ["mistake", "integrity", "quality_standards"],
            "fail": ["mistake", "root_cause", "team_restructure"],
            "deadline": ["tight_deadline", "roadblock"],
            "autom": ["automation", "workflow_automation", "ai_tools"],
            "ai ": ["ai_tools", "automation"],
            "data": ["data_analytics", "data_integrity", "data_accuracy", "metrics"],
            "metric": ["metrics", "data_analytics", "kpis"],
            "kpi": ["kpis", "metrics", "program_governance"],
            "security": ["security", "compliance"],
            "compliance": ["compliance", "governance", "security"],
            "audit": ["audit_governance", "compliance", "security", "root_cause"],
            "event": ["events_programs", "brand_events"],
            "brand": ["brand_events", "events_programs", "gtm"],
            "defense": ["defense_aerospace"],
            "aerospace": ["defense_aerospace"],
            "flight": ["defense_aerospace"],
            "quality": ["quality_assurance", "quality_standards", "lean_six_sigma", "quality_control"],
            "qa": ["quality_control", "quality_assurance", "quality_standards", "lean_six_sigma"],
            "validation": ["quality_control", "data_integrity", "data_accuracy"],
            "scorecard": ["metrics", "kpis", "data_analytics", "quality_control", "program_governance"],
            "training": ["onboarding", "sops", "knowledge_management", "coaching", "standardization"],
            "enablement": ["onboarding", "sops", "knowledge_management", "coaching", "team_adoption"],
            "coaching": ["coaching", "onboarding", "leadership", "underperforming_team"],
            "performance": ["metrics", "kpis", "quality_standards", "data_analytics", "coaching"],
            "robot": ["hardware", "ai_project", "complex_project", "budget"],
            "hardware": ["hardware", "manufacturing", "ai_project"],
            "warehouse": ["automation", "workflow_automation", "capacity_optimization", "program_governance", "system_fix"],
            "distribution": ["automation", "workflow_automation", "capacity_optimization", "program_governance"],
            "logistics": ["automation", "workflow_automation", "capacity_optimization", "program_governance"],
            "facility": ["hardware", "automation", "capacity_optimization", "system_fix"],
            "strategy": ["strategy", "vision", "think_big"],
            "vision": ["vision", "strategy", "think_big"],
            "onboard": ["onboarding", "sops", "knowledge_management"],
            "sop": ["sops", "standardization", "knowledge_management"],
        }
        for kw, mapped in keyword_topic_map.items():
            if kw in q_low:
                inferred_topics.update(mapped)

        # Evaluate Yes/No fit for every story in the bank
        is_niche_domain_q = any(k in q_low for k in ("defense", "aerospace", "air force", "flight", "event", "trade show", "brand event", "catalog", "barcode"))
        fitting_stories: List[Tuple[int, Dict[str, Any]]] = []
        for idx, st in enumerate(self.star_stories):
            sid = st.get("id", "")
            is_niche_story = sid in persona.private("niche_story_ids", [])
            if is_niche_story and not is_niche_domain_q:
                continue
            st_topics = set(st.get("topics", []))
            if req_set:
                fits = bool(st_topics & req_set)
                overlap_count = len(st_topics & req_set) * 2 + len(st_topics & inferred_topics)
            else:
                fits = bool(st_topics & inferred_topics)
                overlap_count = len(st_topics & inferred_topics)
            if fits:
                fitting_stories.append((overlap_count, st))

        is_behavioral_or_project_prompt = any(
            k in q_low
            for k in (
                "time when", "describe a", "tell us about", "tell me about",
                "walk us through", "share an example", "give an example", "example of",
                "complex project", "a project", "past project", "project you",
                "accomplishment", "achievement", "proud of", "impressive",
                "challenge", "obstacle", "roadblock", "built", "from scratch", "designed",
                "explain your experience", "describe your experience", "hands on experience",
                "hands-on experience", "experience evaluating", "experience with", "if yes"
            )
        )
        if not is_behavioral_or_project_prompt and not req_set:
            return None

        if not fitting_stories:
            fitting_stories = [
                (1, st) for st in self.star_stories
                if "complex_project" in st.get("topics", []) and st.get("id") not in persona.private("niche_story_ids_no_fallback", [])
            ]

        # Sort fitting stories highest score first
        fitting_stories.sort(key=lambda x: x[0], reverse=True)
        max_score = fitting_stories[0][0]
        strong_fit_pool = [st for score, st in fitting_stories if score >= max(1, max_score - 1)]

        used_company = self._used_essay_keys_by_company.setdefault(company_key, [])

        # Let local Ollama (qwen2.5:3b) review the question and pick the best story_id from the unused candidate stories in star_stories_bank.json (zero prose generation!)
        # If Ollama returns "NONE" (because the question asks for a software/CRM tool list, industry opinion, or non-story topic), return None so it falls through to gemini-2.5-flash!
        unused_candidates = [st for score, st in fitting_stories[:10] if st["id"] not in used_company]
        if unused_candidates:
            try:
                from ollama_helper import select_story_id_with_ollama
            except ImportError:
                from auto_applier.ollama_helper import select_story_id_with_ollama
            ollama_picked_id = select_story_id_with_ollama(question_text, unused_candidates)
            if ollama_picked_id == "NONE":
                return None
            if ollama_picked_id:
                picked_st = next((st for st in unused_candidates if st["id"] == ollama_picked_id), None)
                if picked_st:
                    used_company.append(ollama_picked_id)
                    if ollama_picked_id not in self._used_story_ids_global:
                        self._used_story_ids_global.append(ollama_picked_id)
                        if len(self._used_story_ids_global) >= min(15, len(self.star_stories)):
                            self._used_story_ids_global.pop(0)
                    return self._clean_natural_english(picked_st["star_narrative"])

        if len(strong_fit_pool) > 1 and seed_val:
            shift = seed_val % len(strong_fit_pool)
            strong_fit_pool = strong_fit_pool[shift:] + strong_fit_pool[:shift]

        # First pass: pick a strong-fitting story not yet used for this company AND not yet used in the current global cycle
        for st in strong_fit_pool:
            sid = st["id"]
            if sid not in used_company and sid not in self._used_story_ids_global:
                used_company.append(sid)
                self._used_story_ids_global.append(sid)
                if len(self._used_story_ids_global) >= min(15, len(self.star_stories)):
                    self._used_story_ids_global.pop(0)
                return self._clean_natural_english(st["star_narrative"])

        # Second pass: pick any strong-fitting story not yet used on this company's form
        for st in strong_fit_pool:
            sid = st["id"]
            if sid not in used_company:
                used_company.append(sid)
                return self._clean_natural_english(st["star_narrative"])

        return self._clean_natural_english(strong_fit_pool[0]["star_narrative"])

    def _analyze_question_semantics(self, label: str, description: str, company: str, job_title: str) -> Dict[str, Any]:
        """
        PASS 1: Reads and deconstructs the full question prompt + helper description to determine:
          - Primary question intent ('why_company_ethos', 'why_role_fit', 'purpose_meaning',
            'build_from_scratch', 'gtm_revops_comp', 'ai_tools', 'mastery_accomplishment',
            'domain_specialization', 'exploring_leaving', 'star_project_or_behavioral', or 'general_open')
          - Required STAR topic tags for Yes/No story matching
        """
        short_low = self._normalize_label(label)
        desc_low = self._normalize_label(description)
        full_low = f"{short_low} {desc_low}".strip()
        comp_low = (company or "").strip().lower()

        has_na_escape = any(
            p in full_low
            for p in ("please put na", "please put n/a", "type na", "type n/a", "if none, put na")
        )
        has_involvement_clause = (
            "haven't owned one" in full_low
            or "haven’t owned one" in full_low
            or "how you've been involved" in full_low
            or "how you’ve been involved" in full_low
        )

        # 1. Explicit Purpose / Mission Meaning
        if "purpose is" in full_low and "means to you" in full_low:
            return {"intent": "purpose_meaning", "sub_topic": "purpose", "has_na_escape": has_na_escape}

        # 2. Why [Company] / Company Ethos / What Excites You About Working Here
        is_why_company = (
            (comp_low and f"why {comp_low}" in full_low)
            or (comp_low and f"join {comp_low}" in full_low and "why" in full_low)
            or (comp_low and f"work at {comp_low}" in full_low and "why" in full_low)
            or (comp_low and f"work for {comp_low}" in full_low and "why" in full_low)
            or short_low in ("why", "why?")
            or "why anthropic" in full_low
            or "why do you want to work" in full_low
            or "why do you want to join" in full_low
            or "why would you like to work" in full_low
            or "why would you like to join" in full_low
            or "why are you interested in working" in full_low
            or "why are you interested in joining" in full_low
            or "what excites you about working" in full_low
            or "what excites you most about joining" in full_low
            or "what draws you to" in full_low
            or "why you're applying to work here" in full_low
            or "why you’re applying to work here" in full_low
            or ("what excites you" in full_low and "this role" not in short_low and "this position" not in short_low)
        )
        if is_why_company:
            return {"intent": "why_company_ethos", "sub_topic": "company_ethos", "has_na_escape": has_na_escape}

        # 3. Why This Role / Position / What Makes You a Great Fit
        is_why_role = (
            "why are you interested in this position" in full_low
            or "why are you interested in this role" in full_low
            or "what makes you a great fit" in full_low
            or "why are you a good fit" in full_low
            or "why you’re a fit" in full_low
            or "why you're a fit" in full_low
            or "what excited you about this role" in full_low
            or "what excites you about this role" in full_low
            or "why are you applying" in full_low
        )
        if is_why_role and "air force" not in full_low and "defense industry" not in full_low:
            return {"intent": "why_role_fit", "sub_topic": "role_fit", "has_na_escape": has_na_escape}

        # 4. AI Tools & Workflow Automation ("What AI tools are you using? What are you using them for?")
        if "what ai tools" in full_low or "ai tools are you using" in full_low or "how do you use ai" in full_low:
            return {"intent": "ai_tools", "sub_topic": "ai_workflow", "has_na_escape": has_na_escape}

        # 5. Build From Scratch: Forecasting/Capacity Model vs. Scorecard/QA/Training vs. Operational Process/Ritual/Tracking System
        if (
            "forecasting or capacity model" in full_low
            or "capacity model you built" in full_low
            or "forecasting model" in full_low
            or ("from scratch" in full_low and any(w in full_low for w in ("model", "process", "ritual", "tracking system", "system", "program", "built", "scorecard", "qa", "training")))
        ):
            if "forecast" in full_low or "capacity" in full_low:
                sub = "capacity_forecasting"
            elif any(w in full_low for w in ("scorecard", "qa ", "quality", "training", "enablement", "onboarding", "coaching")):
                sub = "scorecard_qa_training"
            else:
                sub = "process_tracking_system"
            return {"intent": "build_from_scratch", "sub_topic": sub, "has_na_escape": has_na_escape}

        # 6. GTM / RevOps / Variable Compensation / Quote-to-Cash / Deal-to-Billing Alignment
        if (
            "variable compensation" in full_low
            or "compensation plan you designed" in full_low
            or ("quotes" in full_low and "contracts" in full_low)
            or "deal structuring" in full_low
            or "handoff to billing" in full_low
            or "quote-to-cash" in full_low
        ):
            sub = "variable_comp" if ("compensation plan" in full_low or "variable compensation" in full_low or has_involvement_clause) else "deal_to_billing"
            return {"intent": "gtm_revops_comp", "sub_topic": sub, "has_involvement_clause": has_involvement_clause}

        # 7. Mastery / Hard Work Over Long Period vs. Most Impressive Accomplishment / Complex Project
        if (
            "sought mastery" in full_low
            or "worked really hard over a long period" in full_low
            or "get better at" in full_low
        ):
            return {"intent": "mastery_accomplishment", "sub_topic": "long_term_mastery", "has_na_escape": has_na_escape}

        # 8. Technical Specialization / Defense / Aerospace / Niche Domain Experience
        if (
            "engineering expertise or specialization" in full_low
            or "technical program management" in full_low
            or "defense industry experience" in full_low
            or "air force experience" in full_low
            or "aerospace" in full_low
            or "cryptocurrencies and blockchain" in full_low
            or "employer brand events" in full_low
        ):
            if "defense" in full_low or "air force" in full_low or "aerospace" in full_low:
                sub = "defense_aerospace"
            elif "employer brand" in full_low or "events" in full_low:
                sub = "events_programs"
            elif "cryptocurrencies" in full_low or "blockchain" in full_low:
                sub = "emerging_tech"
            else:
                sub = "tpm_specialization"
            return {"intent": "domain_specialization", "sub_topic": sub, "has_na_escape": has_na_escape}

        # 9. Why Exploring New Opportunities / Why Leaving
        if (
            "exploring new opportunities" in full_low
            or "why did you leave" in full_low
            or "reason for leaving" in full_low
            or "looking for a new role" in full_low
        ):
            return {"intent": "exploring_leaving", "sub_topic": "career_move", "has_na_escape": has_na_escape}

        # 10. Project / Complexity / Accomplishment / Behavioral STAR Questions
        if any(
            w in full_low
            for w in (
                "most impressive thing",
                "greatest accomplishment",
                "biggest achievement",
                "most proud of",
                "proud of",
                "complex",
                "project",
                "challenge",
                "difficult",
                "conflict",
                "ambiguity",
                "stakeholder",
                "obstacle",
                "roadblock",
                "turnaround",
                "tell us about a time",
                "tell me about a time",
                "describe a time",
                "walk us through",
                "share an example",
                "give an example",
            )
        ):
            return {"intent": "star_project_or_behavioral", "sub_topic": "star_match", "has_na_escape": has_na_escape}

        return {"intent": "general_open", "sub_topic": "general", "has_na_escape": has_na_escape}

    def run_three_pass_question_engine(
        self,
        label: str,
        description: str,
        company: str,
        job_title: str,
        required: bool,
        field_type: str = "text"
    ) -> Optional[str]:
        """
        Executes the 3-Pass Question Understanding & STAR Response Pipeline:
          - Pass 1: Deconstruct question semantics and sub-questions.
          - Pass 2: Match against natural, company-name-free boilerplates ('a company like this')
                    or the 24-story STAR Knowledge Bank using Yes/No question-fit matching.
          - Pass 3: Sanitize natural English (zero dashes, zero slashes) and guarantee zero duplicate answers.
        """
        sem = self._analyze_question_semantics(label, description, company, job_title)
        intent = sem["intent"]
        sub_topic = sem.get("sub_topic", "")
        full_q_text = f"{label or ''} {description or ''}".strip()

        if intent in ("general_open", "star_project_or_behavioral"):
            short_low = self._normalize_label(label)
            is_open_q = (
                field_type == "textarea"
                or any(
                    short_low.startswith(p)
                    for p in (
                        "describe ", "tell us ", "tell me ", "explain ", "briefly ",
                        "walk us through ", "share ", "give an example", "why ",
                        "what is the most impressive", "what's the most impressive",
                        "what is your greatest", "what's something you"
                    )
                )
            )
            if not is_open_q or (intent == "general_open" and not required):
                return None

        if intent == "exploring_leaving" and not required:
            return ""

        co = (company or "").strip()
        seed_val = sum(ord(c) for c in f"{co.lower()}::{label.lower()}")
        comp_key = re.sub(r"[^a-z0-9]", "", co.lower()) or "default"
        used_keys = self._used_essay_keys_by_company.setdefault(comp_key, [])

        candidates: List[Tuple[str, str]] = []

        # --- A. Why This Company / What Excites You (Simple, Natural English, 'a company like this', Zero Company Name Mad-Libs) ---
        if intent == "why_company_ethos":
            candidates = [
                ("why_co_simple_1", persona.canned_answer("why_co_simple_1")),
                ("why_co_simple_2", persona.canned_answer("why_co_simple_2")),
                ("why_co_simple_3", persona.canned_answer("why_co_simple_3")),
                ("why_co_simple_4", persona.canned_answer("why_co_simple_4")),
                ("why_co_simple_5", persona.canned_answer("why_co_simple_5")),
            ]

        elif intent == "purpose_meaning":
            candidates = [
                ("purpose_meaning_1", persona.canned_answer("purpose_meaning_1"))
            ]

        elif intent == "why_role_fit":
            candidates = [
                ("why_role_1", persona.canned_answer("why_role_1")),
                ("why_role_2", persona.canned_answer("why_role_2")),
                ("why_role_3", persona.canned_answer("why_role_3")),
            ]

        elif intent == "ai_tools":
            candidates = [
                ("ai_tools_1", persona.canned_answer("ai_tools_1"))
            ]

        elif intent == "build_from_scratch":
            if sub_topic == "capacity_forecasting":
                star_ans = self.select_matching_star_story(
                    full_q_text,
                    required_topics=["forecasting", "capacity_model"],
                    company_key=comp_key,
                    seed_val=seed_val
                )
            elif sub_topic == "scorecard_qa_training":
                star_ans = self.select_matching_star_story(
                    full_q_text,
                    required_topics=["quality_control", "quality_assurance", "knowledge_management", "sops", "onboarding", "coaching", "metrics", "data_analytics"],
                    company_key=comp_key,
                    seed_val=seed_val
                )
            else:
                star_ans = self.select_matching_star_story(
                    full_q_text,
                    required_topics=["build_from_scratch", "tracking_system", "process_ritual"],
                    company_key=comp_key,
                    seed_val=seed_val
                )
            if star_ans:
                return star_ans

        elif intent == "gtm_revops_comp":
            if sub_topic == "variable_comp":
                candidates = [
                    ("gtm_comp_1", persona.canned_answer("gtm_comp_1"))
                ]
            else:
                star_ans = self.select_matching_star_story(
                    full_q_text,
                    required_topics=["quote_to_cash", "deal_to_billing", "billing"],
                    company_key=comp_key,
                    seed_val=seed_val
                )
                if star_ans:
                    return star_ans

        elif intent == "mastery_accomplishment":
            candidates = [
                ("mastery_long_1", persona.canned_answer("mastery_long_1"))
            ]

        elif intent == "domain_specialization":
            if sub_topic == "defense_aerospace":
                star_ans = self.select_matching_star_story(
                    full_q_text,
                    required_topics=["defense_aerospace"],
                    company_key=comp_key,
                    seed_val=seed_val
                )
                if star_ans:
                    return star_ans
            elif sub_topic == "events_programs":
                star_ans = self.select_matching_star_story(
                    full_q_text,
                    required_topics=["events_programs", "brand_events"],
                    company_key=comp_key,
                    seed_val=seed_val
                )
                if star_ans:
                    return star_ans
            elif sub_topic == "emerging_tech":
                if not required:
                    return ""
                candidates = [
                    ("domain_emerging_1", persona.canned_answer("domain_emerging_1"))
                ]
            else:
                candidates = [
                    ("domain_tpm_1", persona.canned_answer("domain_tpm_1"))
                ]

        elif intent == "exploring_leaving":
            candidates = [
                ("exploring_1", persona.canned_answer("exploring_1"))
            ]

        elif intent == "star_project_or_behavioral":
            star_ans = self.select_matching_star_story(
                full_q_text,
                required_topics=[],
                company_key=comp_key,
                seed_val=seed_val
            )
            if star_ans:
                return star_ans

        # Pass 3: Select a candidate that has NOT yet been used on this company's application or recent global cycle
        candidates = [(k, t) for k, t in candidates if t]  # texts live in persona_private.json
        if candidates:
            ordered = candidates[seed_val % len(candidates):] + candidates[:seed_val % len(candidates)]
            for key_id, text_val in ordered:
                if key_id not in used_keys and key_id not in self._used_story_ids_global:
                    used_keys.append(key_id)
                    self._used_story_ids_global.append(key_id)
                    if len(self._used_story_ids_global) >= 12:
                        self._used_story_ids_global.pop(0)
                    return self._clean_natural_english(text_val)
            for key_id, text_val in ordered:
                if key_id not in used_keys:
                    used_keys.append(key_id)
                    return self._clean_natural_english(text_val)
            return self._clean_natural_english(ordered[0][1])

        # For general open questions, check if a STAR story fits first before falling back
        star_fallback = self.select_matching_star_story(
            full_q_text,
            required_topics=[],
            company_key=comp_key,
            seed_val=seed_val
        )
        if star_fallback:
            return star_fallback

        return self.generate_custom_essay_with_backoff(
            prompt_label=label,
            job_description=description,
            company=company,
            job_title=job_title
        )

    @staticmethod
    def _sanitize_outbound_answer(ans: Optional[str]) -> str:
        """Guarantees that no 'Error', 'None', '429', or 'RESOURCE_EXHAUSTED' string is ever typed into a form field."""
        if ans is None:
            return ""
        s = str(ans).strip()
        bad_tokens = ("resource_exhausted", "429 ", "rate limit", "traceback", "exception:", "error:")
        if s.lower() in ("none", "null", "error", "undefined") or any(bt in s.lower() for bt in bad_tokens):
            return ""
        return scrub_prompt_injection(s)

    def generate_custom_essay_with_backoff(self, prompt_label: str, job_description: str = "", company: str = "", job_title: str = "") -> str:
        """
        Resilient open-text answer generator with exponential backoff + jitter (2s -> 5s -> 12s)
        and STAR story bank fallback that aligns with the specific question asked.
        """
        clean_q = scrub_prompt_injection(prompt_label)
        clean_jd = scrub_prompt_injection(job_description)[:2500]
        api_key = os.getenv("GEMINI_API_KEY", "").strip()
        if api_key:
            import urllib.request
            models = ["gemini-2.5-flash", "gemini-2.0-flash"]
            delays = [2.0, 5.0, 12.0]
            for attempt, base_delay in enumerate(delays):
                model = models[min(attempt, len(models) - 1)]
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
                sys_prompt = (
                    f"{persona.text('essay_prompt_intro')}"
                    f"STRICT RULES: (1) Directly answer what the question asks using a natural STAR story flow rather than a robotic list of metrics. "
                    f"(2) NEVER use em-dashes, en-dashes, or forward slashes. "
                    f"(3) Never claim hands-on SQL query writing or software engineering. "
                    f"Question: {clean_q}\nContext: {clean_jd}\n"
                    f"Write 3 to 4 natural sentences. No placeholders, no markdown."
                )
                body = json.dumps({"contents": [{"parts": [{"text": sys_prompt}]}]}).encode("utf-8")
                req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
                try:
                    with urllib.request.urlopen(req, timeout=12) as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                        cand_text = data.get("candidates", [{}])[0].get("content", {}).get("parts", [{}])[0].get("text", "")
                        sanitized = self._clean_natural_english(self._sanitize_outbound_answer(cand_text))
                        if len(sanitized) > 30:
                            return sanitized
                except Exception:
                    time.sleep(base_delay + random.uniform(0.2, 1.4))

        # Route to the dedicated Resume-Grounded Short-Answer Persona on local 7B Ollama (qwen2.5vl:7b)
        # so non-STAR prompts get a tailored 2-3 sentence answer from the candidate's resume without touching Chrome's Carbon Gem!
        try:
            from ollama_helper import ask_ollama_resume_short_answer
        except ImportError:
            from auto_applier.ollama_helper import ask_ollama_resume_short_answer
        persona_ans = ask_ollama_resume_short_answer(clean_q, company=company, job_title=job_title)
        if persona_ans:
            return persona_ans

        co = (company or "").strip()
        comp_key = re.sub(r"[^a-z0-9]", "", co.lower()) or "default"
        seed_val = sum(ord(c) for c in f"{co.lower()}::{clean_q.lower()}")
        star_ans = self.select_matching_star_story(clean_q, required_topics=[], company_key=comp_key, seed_val=seed_val)
        if star_ans:
            return star_ans

        return self._clean_natural_english(
            "Over the past 10 years, I have focused on building high-quality operational systems and executing complex cross-functional programs at scale, "
            "clearing operational bottlenecks, aligning teams around a single source of truth, and delivering consistent, measurable results."
        )

    @staticmethod
    def parse_career_xpert_v4_2_output(raw_llm_output: str) -> Dict[str, Any]:
        """
        Extracts Phase 6 (```markdown resume) and Phase 7 (```text Workday injection payload)
        from a full Career Xpert v4.2 - The Hybrid Architect Edition response.
        """
        result: Dict[str, Any] = {
            "socratic_pause": False,
            "pause_message": "",
            "phase6_markdown": "",
            "phase7_workday_payload": "",
            "parsed_workday_roles": {}
        }

        if "⚠️ SOCRATIC PAUSE:" in raw_llm_output:
            result["socratic_pause"] = True
            idx = raw_llm_output.find("⚠️ SOCRATIC PAUSE:")
            result["pause_message"] = raw_llm_output[idx:idx + 500].strip()
            return result

        # Extract ```markdown ... ``` block (Phase 6)
        md_matches = re.findall(r"```markdown\s*(.*?)```", raw_llm_output, flags=re.DOTALL | re.IGNORECASE)
        if md_matches:
            result["phase6_markdown"] = md_matches[-1].strip()
        else:
            # Fallback if fence lacked language specifier but starts with "## <CANDIDATE NAME>"
            name_hdr = re.escape(persona.full_name().upper())
            generic_blocks = re.findall(r"```\w*\s*(## " + name_hdr + r".*?)```", raw_llm_output, flags=re.DOTALL | re.IGNORECASE)
            if generic_blocks:
                result["phase6_markdown"] = generic_blocks[-1].strip()

        # Extract ```text ... ``` block (Phase 7 Workday injection payload)
        txt_matches = re.findall(r"```text\s*(.*?)```", raw_llm_output, flags=re.DOTALL | re.IGNORECASE)
        if txt_matches:
            payload = txt_matches[-1].strip()
            result["phase7_workday_payload"] = payload
            # Parse Company :: [Name] Description :: [Text]
            pattern = re.compile(r"Company\s*::\s*(.*?)\s+Description\s*::\s*(.*?)(?=Company\s*::|$)", re.DOTALL)
            for comp, desc in pattern.findall(payload):
                result["parsed_workday_roles"][comp.strip()] = desc.strip()

        return result
