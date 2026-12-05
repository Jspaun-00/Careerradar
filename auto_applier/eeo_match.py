"""Option matching for EEO self-identification questions (veteran, disability, gender, race).

Symmetric by design: every answer value is handled the same way, so nothing in this file implies
which answers the candidate gives. Those live only in applicant_profile.json (eeo_demographics).

Each matcher takes the target answer (lower-cased) and a list of (handle, lower-cased option) pairs,
and returns the handle of the best option, or None to let the caller's generic matching continue.
"""
from typing import Any, List, Optional, Tuple

try:
    import persona
except ImportError:
    from auto_applier import persona

Opts = List[Tuple[Any, str]]

_MIXED = ("mixed", "two or more", "multiple")
_RACE_WORDS = ("white", "black", "asian", "american indian", "alaska native", "native hawaiian", "pacific islander")


def _is_veteran_claim(opt_low: str) -> bool:
    return (
        opt_low.startswith("i identify as a veteran")
        or opt_low.startswith("i identify as a protected veteran")
        or opt_low.startswith("i identify as one or more")
        or opt_low.startswith("i am a veteran")
        or opt_low.startswith("i am a protected veteran")
        or "just not a protected veteran" in opt_low
        or "but not a protected veteran" in opt_low
        or opt_low.startswith("yes")
    )


def match_veteran(target_low: str, opts: Opts) -> Optional[Any]:
    if "not a protected veteran" in target_low or "not a veteran" in target_low:
        # Tier 1: explicit non-veteran options ("I am not a veteran", "No, I am not a veteran", "Never served", "No")
        for h, low in opts:
            if (
                (
                    "not a veteran" in low
                    or "not a military veteran" in low
                    or "do not identify as a veteran" in low
                    or "no, i am not" in low
                    or "never served" in low
                    or "not served" in low
                    or "did not serve" in low
                    or low == "no"
                    or low.startswith("no,")
                    or low.startswith("no ")
                )
                and not _is_veteran_claim(low)
            ):
                return h
        # Tier 2: VEVRAA form ("I am not a protected veteran") when a plain non-veteran option is absent
        for h, low in opts:
            if (
                (
                    "not a protected veteran" in low
                    or "do not identify as a protected veteran" in low
                    or "no, i do not" in low
                )
                and not _is_veteran_claim(low)
            ):
                return h
        return None
    if "veteran" in target_low and not any(n in target_low for n in ("not", "decline", "don't wish", "prefer")):
        # Veteran claims: prefer the protected-veteran classification, never a "just not protected" option
        for h, low in opts:
            if (
                _is_veteran_claim(low)
                and ("veteran" in low or low == "yes")
                and "just not" not in low
                and "but not" not in low
            ):
                return h
    return None


def match_disability(target_low: str, opts: Opts) -> Optional[Any]:
    if ("have a disability" in target_low or "previously had a disability" in target_low or "disabled" in target_low) and "do not" not in target_low and "don't" not in target_low and "don’t" not in target_low:
        for h, low in opts:
            if (
                ("yes, i have a disability" in low or "i have a disability" in low or "i do have a disability" in low or "previously had a disability" in low or low == "yes")
                and "do not" not in low
                and "don't" not in low
                and "don’t" not in low
                and not low.startswith("no")
            ):
                return h
    if "do not have a disability" in target_low or "don't have a disability" in target_low:
        for h, low in opts:
            if "do not have a disability" in low or "no, i don't" in low or "no, i don’t" in low or "no, i do not" in low:
                return h
    return None


# target spellings -> (exact options, cisgender/pronoun variants, substrings, substrings that disqualify)
_GENDER_TABLE = (
    (
        ("male", "man", "cis-man", "cis man", "cisgender male"),
        ("male", "man"),
        ("cis-man", "cis man", "cisgender male", "cisgender man", "male (he/him)", "man (he/him)"),
        ("male", "man"),
        ("female", "woman", "trans", "non-binary", "nonbinary"),
    ),
    (
        ("female", "woman", "cis-woman", "cis woman", "cisgender female"),
        ("female", "woman"),
        ("cis-woman", "cis woman", "cisgender female", "cisgender woman", "female (she/her)", "woman (she/her)"),
        ("female", "woman"),
        ("trans", "non-binary", "nonbinary"),
    ),
)


def match_gender(target_low: str, opts: Opts) -> Optional[Any]:
    for targets, exact, variants, contains, excluded in _GENDER_TABLE:
        if target_low in targets:
            for h, low in opts:
                if low in exact:
                    return h
            for h, low in opts:
                if low in variants:
                    return h
            for h, low in opts:
                if any(c in low for c in contains) and not any(x in low for x in excluded):
                    return h
            return None
    return None


def _race_word(text_low: str) -> Optional[str]:
    """Race word an EEO race answer starts with ("white", "black or african american", ...)."""
    t = text_low.strip()
    return next((w for w in _RACE_WORDS if t.startswith(w)), None)


def match_race(target_low: str, opts: Opts) -> Optional[Any]:
    """Prefer the exact single-race option over mixed/multiple options, then 'Not Hispanic or Latino'."""
    rw = _race_word(target_low)
    if rw is None and "not hispanic" in target_low:
        # A bare "Not Hispanic or Latino" target falls back to the profile's race for combined option lists.
        rw = _race_word(str((persona.profile().get("eeo_demographics") or {}).get("race") or "").lower())
    if rw is None and "not hispanic" not in target_low:
        return None
    if rw:
        for h, low in opts:
            if low == rw or (low.startswith(rw) and not any(m in low for m in _MIXED)):
                return h
        others = tuple(w for w in _RACE_WORDS if w != rw)
        for h, low in opts:
            if rw in low and not any(m in low for m in _MIXED + others):
                return h
    for h, low in opts:
        if "not hispanic" in low or "non-hispanic" in low or "not latino" in low or "non-latino" in low:
            return h
    if rw:
        for h, low in opts:
            if rw in low:
                return h
    return None
