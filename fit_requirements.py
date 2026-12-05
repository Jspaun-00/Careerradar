"""Reads a job description's qualification sections and reports where the candidate falls short.

Only stated requirements count. A domain word in the company blurb ("we make semiconductors", "Silicon Valley")
is not a requirement; "5+ years of semiconductor program experience" under Minimum Qualifications is.

Each gap has a severity:
- hard: listed as required, with no "or equivalent" / "related field" escape and no business-degree option.
        These are roles the candidate would usually skip.
- soft: listed as preferred, or required but with an equivalent-experience option. Worth reading, not a blocker.
- info: worth knowing, no penalty (e.g. a clearance the candidate could obtain, an adjacent domain).

The candidate's facts live in CANDIDATE below; keep them true (they come from the resume: MBA, a non-technical
bachelor's, ~10 years, Lean Six Sigma Black Belt, CSM, U.S. citizen without a clearance, wireless/mmWave exposure).
"""
import html
import re
from typing import Dict, List, Optional, Tuple

CANDIDATE = {
    "has_mba": True,
    "has_technical_degree": False,
    "years_experience": 10,
    "certifications": {"lean six sigma black belt", "csm"},
    "holds_clearance": False,
    "us_citizen": True,
    # domains the candidate has real (if lighter) exposure to: shown as "adjacent", never penalised
    "adjacent_domains": {"RF / wireless"},
}

# Bump when the rules change: stored scores are recomputed once per version (database.rescore_fit_if_needed).
SCORING_VERSION = "fit-gaps-3"

# ---------------------------------------------------------------- sections

_PREF_H = re.compile(r"prefer|nice[- ]to[- ]have|bonus|desired|even better|stand out|\bplus\b|ideal(?:ly)?\b|you might thrive|would be great|extra credit|great to have|a plus", re.I)
_REQ_H = re.compile(
    r"(?:minimum|basic|required|must[- ]have|key|core|essential)\s+(?:qualifications?|requirements?|skills|experience)"
    r"|^(?:requirements?|qualifications?|required|skills(?: and| &) experience|experience|education)\b"
    r"|what you(?:['’]ll| will)? (?:need|bring|have)|what you need|you (?:have|bring|are)|who you are|about you"
    r"|what we(?:['’]re| are) looking for|your (?:experience|background|profile|qualifications)|you should have"
    r"|qualifications you must have|to be successful|you(?:['’]ll)? be a great fit|skills you(?:['’]ll)? need", re.I)
_OTHER_H = re.compile(
    r"what you(?:['’]ll| will)? (?:do|own|achieve|be doing|work on|be working on)|responsibilit|about (?:us|the|our)|benefits|perks"
    r"|compensation|\bpay\b|salary|why (?:join|work)|who we are|our (?:team|mission|values|culture)|equal (?:employment )?opportunity"
    r"|what we offer|the role|the team|location|physical|accommodation|how we work|life at|day in the life|impact you", re.I)


def _plain(text: str) -> str:
    t = html.unescape(text or "")
    t = re.sub(r"(?i)<br\s*/?>|</(?:p|div|li|h\d|tr)>", "\n", t)
    t = re.sub(r"<[^>]+>", " ", t)
    return t.replace("\xa0", " ")


def _heading_kind(line: str) -> Optional[str]:
    if re.match(r"\s*(?:[•●▪◦·]|\*(?!\*)|-\s|–\s|\d+[.)]\s)", line):
        return None  # a bullet is content, never a heading
    s = line.strip().strip("•*#:-–— ").strip()
    if not s or len(s) > 90 or s.endswith(".") and len(s) > 40:
        return None
    # a heading is short, or ends with a colon, or is in caps
    looks_heading = len(s) <= 60 or line.rstrip().endswith(":") or s.isupper()
    if not looks_heading:
        return None
    if _PREF_H.search(s):
        return "preferred"
    m = _REQ_H.search(s)
    if m and (not re.match(r"(?:requirements?|qualifications?|required|skills|experience|education)\b", s, re.I) or len(s.split()) <= 4):
        return "required"
    if _OTHER_H.search(s):
        return "other"
    return None


def split_sections(description: str) -> List[Tuple[str, str]]:
    """[(section, line)] with section in required / preferred / other / unknown (before any heading)."""
    out, cur, seen_qual = [], "unknown", False
    for raw in _plain(description).splitlines():
        line = raw.strip()
        if not line:
            continue
        kind = _heading_kind(line)
        if kind:
            cur = kind
            seen_qual |= kind in ("required", "preferred")
            # "Preferred: 5+ years in X" carries content after the colon
            rest = line.split(":", 1)[1].strip() if ":" in line[:60] else ""
            if rest and len(rest) > 15:
                out.append((cur, rest))
            continue
        out.append((cur, line))
    if not seen_qual:
        # no qualification headings at all: judge each line by its own words
        out = [("required" if re.search(r"\b(?:required|must|minimum)\b", l, re.I) else "unknown", l) for _, l in out]
    return out

# ---------------------------------------------------------------- rules

# escapes that let experience stand in for the credential
_EQUIV = re.compile(r"or (?:an? )?equivalent|equivalent (?:practical |work |professional |combination of )?(?:experience|education)|or comparable|in lieu of"
                    r"|or (?:\w+ ){0,2}experience|other industries|or similar experience|or \d[\d\-–+]*\s*\+?\s*(?:years|yrs)"
                    r"|substitut|commensurate experience|or related (?:roles|experience|areas?|industr)", re.I)
# "or a related (technical) field": softens a generic engineering ask, not a named discipline
# Only an open-ended escape counts: "or a related field", "or another quantitative/analytical field".
# "or a related technical / engineering / scientific field" still asks for a technical degree.
_RELATED = re.compile(r"or (?:an?(?:nother)? |other )?related (?:field|discipline|area|degree|major)"
                      r"|or (?:an?(?:nother)? |other )?(?:[\w-]+ or )?(?:quantitative|analytical) (?:field|discipline)|or similar", re.I)
_BUSINESS_OK = re.compile(r"\bbusiness\b|\bmba\b|management|economics|finance|operations|supply chain|any (?:field|discipline)|liberal arts|communications|marketing", re.I)
_DEGREE = re.compile(r"(?i:\bdegree\b|\bbachelor|\bmaster['’]?s\b|\bph\.?\s?d\b|\bdoctorate|\bundergraduate degree)|\bB\.S\.|\bBSc?\b|\bM\.S\.|\bMSc?\b|\bBS/MS\b|\bMS/PhD\b")
_ADV = re.compile(r"\b(?:master|m\.?\s?s\.?\b|ph\.?\s?d|doctorate|graduate degree|advanced degree|ms/phd)", re.I)
_TECH_FIELDS = [
    ("electrical engineering", r"electrical(?: and computer)? engineering|\bee\b|electronics engineering"),
    ("mechanical engineering", r"mechanical engineering"),
    ("aerospace engineering", r"aerospace|aeronautical"),
    ("computer engineering", r"computer engineering"),
    ("computer science", r"computer science|\bcs\b"),
    ("chemical engineering", r"chemical engineering|chemistry"),
    ("industrial engineering", r"industrial engineering"),
    ("systems engineering", r"systems engineering"),
    ("materials science", r"materials science|materials engineering"),
    ("physics", r"physics"),
    ("engineering", r"engineering|\bstem (?:field|degree|discipline)|technical (?:field|discipline|degree)|hard science"),
]
_REQ_STRENGTH = re.compile(r"\d+\s*\+?\s*(?:years|yrs)|\bmust\b|\brequired\b|proven|extensive|deep\b|strong|demonstrated|significant|hands-on|direct\b|expert", re.I)
_SOFT_WORDS = re.compile(r"familiar|exposure|understanding of|knowledge of|awareness|a plus|preferred|preferabl|ideally|nice to have|bonus|interest in"
                         r"|advantage|several of|one or more of|any of the following|\be\.g\.|such as|helpful", re.I)
# industries / areas the candidate's own background covers (Amazon cloud, operations, wireless, consumer tech)
_CANDIDATE_GROUND = re.compile(r"\bcloud|saas|\bsoftware\b|high-tech|\btech(?:nology)?\b|operations|supply chain|logistics|e-?commerce|retail|consumer|wireless|telecom|\bai\b", re.I)
_NEGATED = re.compile(r"\bno\b[^.\n]{0,40}\b(?:required|needed|necessary)|not (?:required|necessary|needed)|isn['’]t required|don['’]t need|do not need", re.I)
# fields that make "or a related field" a genuine opening for a non-engineer
_GENERIC_FIELDS = {"engineering", "computer science"}
_GENERIC_MARKERS = re.compile(r"information systems|analytic|mathematic|\bmath\b|statistics|data science|business|quantitative", re.I)
_EXPERIENCE_WORDS = re.compile(r"experience|background|knowledge|familiar|expertise|years|understanding|proficien|hands-on|track record|worked (?:in|on|with)", re.I)

_DOMAINS = [
    ("Semiconductor / chip", r"semiconductor|silicon (?!valley)|\basic\b|\bfpga\b|wafer|microelectronic|chip (?:design|development|manufactur)|tape-?out|foundry|lithograph|\bsoc (?:design|development|architecture)|\bmems\b|advanced packaging"),
    ("Electrical / hardware design", r"\bpcb\b|schematic|circuit design|electrical design|hardware (?:design|engineering|development)|electronics design|power electronics|board bring-?up"),
    ("Mechanical design", r"mechanical (?:design|engineering)|\bcad\b|gd&t|solidworks|catia|\bcreo\b|finite element|\bfea\b|thermal (?:design|analysis)|tolerance stack"),
    ("Embedded / firmware", r"firmware|embedded (?:software|systems|development|linux)|\brtos\b|device drivers?"),
    ("Aerospace / defense programs", r"avionics|propulsion|spacecraft|launch vehicle|missile|munitions|weapons? systems?|aerospace program|aircraft systems|\bdod\b|department of defense|defense (?:programs?|acquisition|industry|contract)|dfars|\bdcma\b|\bitar\b|mil-std|as9100"
     r"|aerospace ?(?:/|and|or|&) ?defen[cs]e|defen[cs]e ?(?:/|and|or|&) ?aerospace|(?:aerospace|defen[cs]e) (?:industry|sector|customers?)|shipbuilding|naval\b|defen[cs]e (?:development|systems?)"),
    ("Government contracting", r"government contracts?|federal contracts?|\bevms\b|earned value|\bfar\b"),
    ("Software engineering (hands-on)", r"(?:as a|professional) software (?:engineer|developer)|software (?:development|engineering) experience|experience (?:in|with) software (?:development|engineering)|hands-on (?:coding|programming|software)|writing (?:production )?code|programming experience|coding experience|proficien\w* in (?:python|java|c\+\+|go\b|rust)"),
    ("ML / AI research", r"machine learning (?:research|engineering)|\bml engineering|training (?:large )?(?:language )?models|deep learning research|published research"),
    ("Clinical / medical device", r"medical devices?|\bfda\b|iso 13485|clinical trials?|\bgxp\b|21 cfr|\bgmp\b"),
    ("Nuclear / energy engineering", r"nuclear|reactor|power plant engineering|grid interconnection engineering"),
    ("RF / wireless", r"\brf\b|radio frequency|antenna|microwave|mmwave|millimeter[- ]wave|wireless"),
]
_LICENSES = [
    ("Professional Engineer license", r"\bp\.?e\.? licen|professional engineer"),
    ("CPA", r"\bcpa\b"),
    ("Nursing license", r"\brn\b licen|registered nurse"),
    ("Law degree / bar", r"juris doctor|\bj\.?d\.?\b|bar admission|licensed attorney"),
    ("CISSP / security certification", r"\bcissp\b|\bcism\b|\bcisa\b"),
]
_PM_CERT = re.compile(r"\bpmp\b|\bpgmp\b|project management professional", re.I)
_CLEAR_HELD = re.compile(r"(?:active|current|existing|currently (?:hold|possess)|must (?:hold|have|possess)|hold an?|possess an?|in-scope)\b[^.\n]{0,50}(?:clearance|ts/sci)|ts/sci|top secret (?:security )?clearance|clearance[^.\n]{0,30}top secret|polygraph|\bsci\b eligib", re.I)
_CLEAR_OBTAIN = re.compile(r"(?:ability|able|eligib\w*|willing(?:ness)?|must be able) to (?:obtain|maintain|acquire|receive|be granted)[^.\n]{0,50}clearance|clearance (?:is )?(?:required|preferred)|security clearance", re.I)
_YEARS = re.compile(r"(\d{1,2})\s*\+?\s*(?:\+\s*)?(?:or more\s+)?(?:years|yrs)", re.I)


def _short(line: str, n: int = 220) -> str:
    line = re.sub(r"\s+", " ", line).strip("•*- ")
    return line if len(line) <= n else line[: n - 1].rstrip() + "…"


def _fields(line: str) -> List[str]:
    """Technical fields named after a degree word ('Bachelor's in Electrical Engineering'), in order of appearance."""
    m = _DEGREE.search(line)
    if not m:
        return []
    tail = _RELATED.sub(" ", line[m.start(): m.start() + 180]).lower()  # "or a related technical field" names no field
    found, taken = [], []
    for name, pat in _TECH_FIELDS:
        for fm in re.finditer(pat, tail):
            if not any(a <= fm.start() < b for a, b in taken):
                found.append((fm.start(), name))
                taken.append((fm.start(), fm.end()))
                break
    return [n for _, n in sorted(found)]


def assess(title: str, description: str, candidate: Dict = CANDIDATE) -> Dict:
    """Gaps and alignments for one job. Pure function: no I/O."""
    gaps: List[Dict] = []
    aligned: List[Dict] = []
    seen = set()

    rank = {"info": 0, "soft": 1, "hard": 2}

    def _what(label):
        # "Needs X", "Asks for X (or equivalent)" and "Prefers X" are the same gap at different strengths
        return re.sub(r"^(?:Needs|Requires|Asks for|Prefers)\s+|\s*\(or equivalent\)$", "", label)

    def add(kind, severity, label, section, line):
        key = (kind, _what(label))
        if key in seen:
            # keep one entry per gap, at its strongest
            for g in gaps:
                if (g["kind"], _what(g["label"])) == key and rank[severity] > rank[g["severity"]]:
                    g.update(severity=severity, label=label, section=section, evidence=_short(line))
            return
        seen.add(key)
        gaps.append({"kind": kind, "severity": severity, "label": label, "section": section, "evidence": _short(line)})

    sections = split_sections(description)
    for section, line in sections:
        if section == "other":
            continue
        low = line.lower()
        if len(low) < 12:
            continue
        in_req = section == "required"
        equiv = bool(_EQUIV.search(line))
        degree_line = False

        # 1. degrees
        if section in ("required", "preferred") and not candidate.get("has_technical_degree"):
            fields = _fields(line)
            field = fields[0] if fields else None
            if field and not _BUSINESS_OK.search(line) and not _NEGATED.search(line):
                # named hard disciplines stay hard behind "or a related field"; CS / generic engineering do not
                generic = bool(set(fields) & _GENERIC_FIELDS) or bool(_GENERIC_MARKERS.search(line))
                equiv = equiv or (generic and bool(_RELATED.search(line)))
                degree_line = True
                adv = bool(_ADV.search(line)) and not re.search(r"bachelor|\bb\.?s\b|\bba\b", low)
                what = ("an MS/PhD in " if adv else "a degree in ") + field
                if in_req and not equiv and not _SOFT_WORDS.search(line):
                    add("degree", "hard", f"Requires {what}", section, line)
                elif section == "preferred":
                    add("degree", "soft", f"Prefers {what}", section, line)
                else:
                    add("degree", "soft", f"Asks for {what} (or equivalent)", section, line)
            elif section in ("required", "preferred") and candidate.get("has_mba") and re.search(r"\bmba\b|master'?s (?:degree )?(?:in|of) business", low):
                aligned.append({"label": "MBA valued", "evidence": _short(line)})

        # 2. clearance
        if not candidate.get("holds_clearance"):
            gated = section in ("required", "preferred") or re.search(r"requir|\bmust\b|minimum", low)
            held_part = re.sub(r"(?:with )?(?:the )?(?:ability|able|eligib\w*|willing\w*) to (?:obtain|acquire|be granted)(?: and maintain)?[^\n;]{0,80}(?:clearance|ts/sci|polygraph)(?:,? with (?:an? |full[- ]scope |ci )?(?:polygraph|poly)\b)?", " ", low)
            if gated and _CLEAR_HELD.search(held_part):
                add("clearance", "hard" if section != "preferred" else "soft", "Needs an active security clearance", section, line)
            elif gated and _CLEAR_OBTAIN.search(line):
                add("clearance", "info", "Clearance needed (obtainable as a U.S. citizen)", section, line)

        # 3. deep technical domains, only when phrased as experience
        if section in ("required", "preferred") and not degree_line and _EXPERIENCE_WORDS.search(line):
            for name, pat in _DOMAINS:
                if re.search(pat, low):
                    if name in candidate.get("adjacent_domains", set()):
                        if not any(a["label"].startswith("Adjacent") for a in aligned):
                            aligned.append({"label": "Adjacent: your wireless / mmWave work", "evidence": _short(line)})
                        continue
                    # "in a high-tech, semiconductor or electronics manufacturing environment" lists industries: one of several.
                    # If one of the options is ground the candidate already covers, it is no gap at all.
                    industry_list = bool(re.search(r"high-tech|\bor (?:other |similar(?:ly)? |adjacent )?(?:[\w-]+ ){0,4}(?:environment|industr|setting|compan|field)", low))
                    if industry_list and _CANDIDATE_GROUND.search(low):
                        continue
                    # "production, shipbuilding, or defense programs": production / manufacturing is one accepted path
                    if re.search(r",[^,\n]{1,80},? (?:and/)?or ", low) and re.search(r"\bproduction\b|manufacturing", low):
                        industry_list = True
                    strong = (bool(_REQ_STRENGTH.search(line)) and not _SOFT_WORDS.search(line) and not _NEGATED.search(line)
                              and not industry_list)
                    domain_escape = bool(_EQUIV.search(re.sub(r"or related roles?|or (?:\w+ ){0,2}experience in", " ", low)))
                    sev = "hard" if (in_req and strong and not domain_escape and name != "Government contracting") else "soft"
                    verb = "Needs" if sev == "hard" else "Prefers" if section == "preferred" else "Asks for"
                    add("domain", sev, f"{verb} {name.lower()} experience", section, line)

        # 4. licenses and certifications
        for name, pat in _LICENSES:
            if section in ("required", "preferred") and re.search(pat, low) and not _NEGATED.search(line):
                alternatives = bool(re.search(r"\bor\b|/|including", low))
                sev = "hard" if in_req and not equiv and not alternatives and not _SOFT_WORDS.search(line) else "soft"
                add("license", sev, f"{'Requires' if sev == 'hard' else 'Prefers'} {name}", section, line)
        if section in ("required", "preferred") and _PM_CERT.search(line):
            add("certification", "soft", "PMP listed (you have the knowledge, not the certificate)", section, line)
        if re.search(r"six sigma|black belt|green belt", low):
            if not any(a["label"].startswith("Lean Six Sigma") for a in aligned):
                aligned.append({"label": "Lean Six Sigma Black Belt matches", "evidence": _short(line)})
        if re.search(r"\bcsm\b|scrum master|certified scrum", low):
            if not any(a["label"].startswith("CSM") for a in aligned):
                aligned.append({"label": "CSM matches", "evidence": _short(line)})

        # 5. total years well beyond the candidate's
        if in_req:
            for m in _YEARS.finditer(line):
                n = int(m.group(1))
                if candidate["years_experience"] + 3 <= n <= 30:
                    add("years", "soft", f"Asks for {n}+ years (you have {candidate['years_experience']})", section, line)
                    break

    return {"gaps": gaps, "aligned": aligned[:4]}


# ---------------------------------------------------------------- scoring

_SOFT_WEIGHT = {"degree": 6, "domain": 5, "license": 6, "certification": 3, "years": 4, "clearance": 5}
HARD_CAP = 64       # a hard gap keeps the job below every high-fit threshold (80+) used by the queues
HARD_PENALTY = 18
MAX_HARD_PENALTY = 36
MAX_SOFT_PENALTY = 12
MBA_BONUS = 4


def adjust_score(base: int, result: Dict) -> int:
    hard = [g for g in result["gaps"] if g["severity"] == "hard"]
    soft = [g for g in result["gaps"] if g["severity"] == "soft"]
    pen = min(MAX_HARD_PENALTY, HARD_PENALTY * len(hard)) + min(MAX_SOFT_PENALTY, sum(_SOFT_WEIGHT.get(g["kind"], 4) for g in soft))
    bonus = MBA_BONUS if any(a["label"] == "MBA valued" for a in result["aligned"]) else 0
    score = base - pen + bonus
    if hard:
        score = min(score, HARD_CAP)
    return max(20, min(100, score))
