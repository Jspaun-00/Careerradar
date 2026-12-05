"""Single access point for the candidate's personal data.

Nothing personal is hard-coded in tracked source files:
- contact details, EEO answers, work history and education come from applicant_profile.json;
- free-text answers, prompt templates and resume-specific matching hints come from
  persona_private.json.
Both files are git-ignored. persona_private.example.json documents every key.
"""
import json
import os
from typing import Any, Dict, List

_DIR = os.path.dirname(os.path.abspath(__file__))
PROFILE_PATH = os.path.join(_DIR, "applicant_profile.json")
PRIVATE_PATH = os.path.join(_DIR, "persona_private.json")

_cache: Dict[str, Any] = {}


def _load(path: str) -> Dict[str, Any]:
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return {}
    hit = _cache.get(path)
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        data = {}
    _cache[path] = (mtime, data)
    return data


def profile() -> Dict[str, Any]:
    return _load(PROFILE_PATH)


def private(key: str, default: Any = None) -> Any:
    val = _load(PRIVATE_PATH).get(key)
    return default if val is None else val


def text(key: str, default: str = "", **fmt: Any) -> str:
    """A free-text template from persona_private.json, formatted with fmt when given."""
    val = private(key, default)
    if not isinstance(val, str):
        return default
    return val.format(**fmt) if fmt else val


def canned_answer(key: str) -> str:
    return (private("canned_answers", {}) or {}).get(key, "")


def full_name() -> str:
    return (profile().get("identity") or {}).get("full_name") or "Candidate"


def contact(key: str, default: str = "") -> str:
    return str((profile().get("contact") or {}).get(key) or default)


def linkedin_url() -> str:
    return str((profile().get("links") or {}).get("linkedin") or "")


def school_name() -> str:
    """School name as typed into ATS search boxes (persona_private override, else first profile school)."""
    edu = profile().get("education") or [{}]
    return private("school_search_name") or str(edu[0].get("school") or "")


def resume_file_prefix() -> str:
    return f"Resume_{full_name()}_"


def prior_employers() -> List[str]:
    """Lower-case names of companies the candidate has worked for (for 'previously employed here?' questions)."""
    names = private("prior_employer_names")
    if names:
        return [str(n).lower() for n in names]
    return [str(r.get("company") or "").lower() for r in (profile().get("chronological_history") or []) if r.get("company")]


def has_disability() -> bool:
    ds = str((profile().get("eeo_demographics") or {}).get("disability_status") or "").lower()
    return ("have a disability" in ds or "previously had" in ds or ds.startswith("yes")) and "do not" not in ds and "don't" not in ds


def portal_email(prof: Dict[str, Any] = None) -> str:
    """Email to type into ATS portals, honoring contact.portal_email_mode (main / junk / careers)."""
    c = ((prof if prof is not None else profile()).get("contact") or {})
    mode = (c.get("portal_email_mode") or "").lower()
    if mode == "careers":
        return c.get("careers_email", "")
    if mode == "junk" or c.get("use_junk_for_portals"):
        return c.get("portal_email", "")
    return c.get("email", "")
