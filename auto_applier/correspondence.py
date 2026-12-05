"""Read-only scan of the candidate's mailboxes for replies to applications: receipts, rejections,
interviews, assessments, offers.

Never changes the mailbox: folders are opened with EXAMINE (read-only) and messages fetched with
BODY.PEEK, so nothing is moved, flagged or marked read. Message bodies are read only to classify them and
are not stored; logs/correspondence.json keeps date, sender domain, subject, the matched application, the
category and the phrase that decided it (so every classification can be checked by eye).

    .venv/bin/python3 auto_applier/correspondence.py [--days 45]
"""
import email
import email.message
import html as html_mod
import imaplib
import json
import os
import re
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from email.header import decode_header
from email.utils import parseaddr, parsedate_to_datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)
from json_store import atomic_write_json, load_json  # noqa: E402

STORE_PATH = os.path.join(BASE_DIR, "logs", "correspondence.json")
LEDGER_PATH = os.path.join(BASE_DIR, "applied_jobs_ledger.json")
_LOCK = threading.Lock()

# Gmail search that narrows All Mail to hiring-related messages before anything is downloaded.
_GMAIL_QUERY = ('-in:sent -in:chats -in:drafts (application OR applying OR applied OR interview OR candidacy OR candidate '
                'OR position OR opportunity OR recruiting OR recruiter OR offer OR assessment OR unfortunately)')

# Ordered: the first category whose cues match wins. Each cue is a phrase that, in a reply about an application,
# means that category; "account" (codes, verification) is kept out of the funnel.
CATEGORIES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("account", ("security code", "verification code", "verify your email", "confirm your email", "activate your account",
                 "reset your password", "one-time passcode", "one time passcode", "your account has been created",
                 "candidate account", "complete your account", "otp", "email verification", "verify your login")),
    ("offer", ("pleased to offer", "extend an offer", "extend you an offer", "offer of employment", "offer letter",
               "verbal offer", "formal offer")),
    ("rejected", ("unfortunately", "not to move forward", "not moving forward", "will not be moving forward",
                  "won't be moving forward", "decided to move forward with other", "move forward with other candidates",
                  "pursue other candidates", "other candidates whose", "no longer being considered", "no longer under consideration",
                  "not been selected", "were not selected", "position has been filled", "regret to inform", "not be proceeding",
                  "decided not to proceed", "not proceed with your application", "not a match at this time",
                  "decided to pursue other", "will not be advancing", "not be advancing", "more closely match", "more closely align",
                  "closely aligns with", "proceed with other candidates", "move forward with a candidate", "position is now closed",
                  "we have filled", "role has been filled", "going in a different direction", "a direction that better fits",
                  "better fit the needs", "not be moving you forward", "not selected to move forward")),
    ("interview", ("schedule an interview", "schedule your interview", "schedule a time", "schedule a call", "invite you to interview",
                   "invite you to an interview", "invitation to interview", "interview invitation", "phone screen", "recruiter screen",
                   "your availability", "share your availability", "calendly.com/", "goodtime.io", "would love to chat",
                   "set up a time", "next round", "move you forward to", "moving you forward", "interview confirmation",
                   "interview with", "interview confirmed", "interview scheduled", "call confirmation", "recruiter call",
                   "confirmed for your", "meet with our team")),
    ("assessment", ("hackerrank", "codesignal", "coding challenge", "take-home", "take home assignment", "online assessment",
                    "complete the assessment", "complete an assessment", "skills assessment", "criteria corp", "hirevue")),
    ("action", ("action required", "a task awaits", "request for personal information", "eeo survey", "complete your application",
                "additional information needed", "please complete the following", "documents requested")),
    ("received", ("thank you for applying", "thanks for applying", "received your application", "application has been received",
                  "application was received", "application was submitted", "application has been submitted", "we've received",
                  "we have received", "thank you for your application", "thanks for your application", "thank you for your interest",
                  "application received", "application confirmation", "successfully applied", "successfully submitted",
                  "is in transit", "on its way", "we review every application", "will reach out if", "is complete!")),
)
# Interview cues inside conditional receipt boilerplate ("if your background matches, we'll reach out to schedule an
# interview") are not interviews. Only counted when the subject says so, or no receipt cue is present.
FUNNEL_ORDER = ("offer", "interview", "assessment", "rejected", "received")
# A message is about an application only if its subject or sender says so (drops "Apply now for 5,000 points" ads).
_HIRING_RX = re.compile(r"\b(?:applications?|applying|applied|apply(?:ing)? to|candidate\w*|candidacy|interview\w*|position|roles?|opportunit\w*|"
                        r"recruit\w*|talent|careers?|hiring|jobs?|next steps?|offer|assessment|security code|verif\w*|otp|thank you for your interest|"
                        r"update (?:on|from)|following up|considering|task awaits|personal information|eeo|(?:thanks|thank you) for your interest|your interest in)\b", re.I)

_SUFFIXES = re.compile(r"\b(?:inc|llc|ltd|corp|corporation|company|co|technologies|technology|labs|group|holdings|plc|usa|us|the)\b\.?", re.I)
_FREEMAIL = {"gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "icloud.com", "aol.com", "proton.me", "protonmail.com"}
_ATS_DOMAINS = ("greenhouse", "ashbyhq", "lever.co", "myworkday", "workday", "smartrecruiters", "icims", "taleo", "jobvite",
                "successfactors", "oraclecloud", "avature", "eightfold", "dayforce", "adp.com", "paylocity", "bamboohr",
                "workablemail", "workable", "breezy", "rippling", "pinpointhq", "gem.com", "goodtime", "indeed", "linkedin")


def norm_company(name: str) -> str:
    s = _SUFFIXES.sub(" ", (name or "").lower())
    s = re.sub(r"[^a-z0-9& ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _decode(raw: Any) -> str:
    out = []
    for part, enc in decode_header(raw or ""):
        out.append(part.decode(enc or "utf-8", errors="ignore") if isinstance(part, bytes) else str(part))
    return "".join(out)


def _body_text(msg: email.message.Message, limit: int = 12000) -> str:
    plain, htm = [], []
    for part in msg.walk() if msg.is_multipart() else [msg]:
        ctype = part.get_content_type()
        if part.get_content_maintype() == "multipart" or part.get("Content-Disposition", "").lower().startswith("attachment"):
            continue
        try:
            payload = part.get_payload(decode=True) or b""
            text = payload.decode(part.get_content_charset() or "utf-8", errors="ignore")
        except Exception:
            continue
        (plain if ctype == "text/plain" else htm if ctype == "text/html" else []).append(text)
    text = " ".join(plain) if plain else re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(script|style).*?</\1>", " ", " ".join(htm)))
    return re.sub(r"\s+", " ", html_mod.unescape(text))[:limit]


def classify(subject: str, body: str) -> Tuple[str, str]:
    """(category, deciding phrase). Category 'other' when nothing matches."""
    subj = (subject or "").lower()
    text = f"{subj} {(body or '').lower()}"
    if re.search(r"\b(?:love your feedback|survey about|candidate experience survey|application experience)\b", subj) and "eeo" not in subj:
        return "other", ""  # satisfaction surveys are not replies about the application
    received_cue = next((c for c in dict(CATEGORIES)["received"] if c in text), None)
    for cat, cues in CATEGORIES:
        if cat == "action":  # requests always say so in the subject; receipts mention "complete your application" in passing
            cue = next((c for c in cues if c in subj), None)
        elif cat == "account":  # subject only, whole words ("otp" is not "footprint")
            cue = next((c for c in cues if re.search(r"\b" + re.escape(c) + r"\b", subj)), None)
        else:
            cue = next((c for c in cues if c in text), None)
        if not cue:
            continue
        if cat == "interview" and received_cue and not any(w in subj for w in ("interview", "schedule", "invitation", "next step", "availability", "call")):
            continue  # "we'll reach out to schedule an interview if..." inside a receipt
        if cat == "assessment" and received_cue and not any(w in subj for w in ("assessment", "challenge", "assignment", "test", "hackerrank", "codesignal", "hirevue")):
            continue  # a receipt that describes the hiring process ("...then a take home assignment...")
        if cat == "rejected" and cue == "unfortunately" and not re.search(
                r"unfortunately[^.]{0,160}\b(?:not|won't|will not|unable|other candidates|decided|move forward|filled|another candidate|direction|better fit|closely)", text):
            continue  # "unfortunately" about something else (an outage, a delay)
        return cat, cue
    return "other", ""


def applied_companies(ledger_path: str = LEDGER_PATH) -> List[Dict[str, str]]:
    led = load_json(ledger_path, {}) or {}
    seen, out = set(), []
    for e in (led.get("by_norm_key") or {}).values():
        if str(e.get("status") or "APPLIED").upper() != "APPLIED":
            continue
        company = e.get("company") or ""
        # "RTX (Raytheon)" / "Salesforce (Tableau)": the whole name and each part identify the employer
        names = [company] + [x for x in re.split(r"[()]", company) if x.strip() and x.strip() != company]
        for nm in names:
            n = norm_company(nm)
            if len(n) < 2 or (n, e.get("title")) in seen:
                continue
            out.append({"company": company, "title": e.get("title") or "", "norm": n})
            seen.add((n, e.get("title")))
    return out


# Words ATS platforms put in sender names ("Workday Notification – Action May Be Required", "RS.Workday medtronic"):
# they name the platform, not the employer, so they never identify a company.
_PLATFORM_WORDS = re.compile(r"\b(?:workday|greenhouse|lever|ashby|icims|smartrecruiters|taleo|jobvite|successfactors|eightfold|"
                             r"notifications?|notify|action|may|be|required|no reply|noreply|do not reply|rs)\b", re.I)


def match_application(from_name: str, from_domain: str, subject: str, apps: List[Dict[str, str]],
                      from_local: str = "") -> Optional[Dict[str, Any]]:
    """The application a message is about, scored by evidence:
    3 = the employer's own domain, or the employer prefix of an ATS address (q2ebanking@myworkday.com);
    2 = the employer named in the sender name (platform words removed);
    1 = the employer named in the subject.
    Several roles at one company: +2 for the one whose title appears in the subject."""
    dom = (from_domain or "").lower()
    dom_root = dom.split(".")[-2] if dom.count(".") >= 1 else dom
    on_ats = any(x in dom for x in _ATS_DOMAINS)
    local = re.sub(r"[^a-z0-9]", "", (from_local or "").lower())
    hay_from = norm_company(_PLATFORM_WORDS.sub(" ", from_name or ""))
    from_tokens = set(hay_from.split())
    hay_subj = norm_company(subject)
    best: Optional[Dict[str, Any]] = None
    best_score = 0
    for a in apps:
        n = a["norm"]
        rx = r"\b" + re.escape(n) + r"\b"
        squeezed = n.replace(" ", "")
        score = 0
        if dom not in _FREEMAIL and not on_ats and len(squeezed) >= 3 and (squeezed == dom_root or dom_root.startswith(squeezed)):
            score = 3
        elif on_ats and len(squeezed) >= 2 and local and local not in ("noreply", "donotreply", "notifications", "no") and (
                local == squeezed or (local.startswith(squeezed) and (len(squeezed) >= 4 or not local[len(squeezed):len(squeezed) + 1].isdigit()))):
            score = 3
        elif hay_from and (re.search(rx, hay_from) or (len(squeezed) >= 4 and squeezed in from_tokens)):
            score = 2
        elif len(n) >= 4 and re.search(rx, hay_subj):
            score = 1
        if not score:
            continue
        named = bool(a["title"] and norm_company(a["title"]) and norm_company(a["title"]) in hay_subj)
        if named:
            score += 2
        if score > best_score:
            best, best_score = dict(a, score=score, title_named=named), score
    return best


def _accounts(env: Dict[str, str]) -> List[Tuple[str, str]]:
    out = []
    for u, p in (("GMAIL_USER", "GMAIL_APP_PASSWORD"), ("JUNK_GMAIL_USER", "JUNK_GMAIL_APP_PASSWORD")):
        user, pw = (env.get(u) or "").strip(), (env.get(p) or "").strip().replace(" ", "")
        if user and pw and user not in [a for a, _ in out]:
            out.append((user, pw))
    return out


def scan(days: int = 45, max_per_account: int = 1500, store_path: str = STORE_PATH) -> Dict[str, Any]:
    """Fetch new hiring-related messages since the last scan (or `days` back), classify, save. Returns a summary."""
    if not _LOCK.acquire(blocking=False):
        return {"ok": False, "error": "scan already running"}
    try:
        from email_code_fetcher import _load_env_vars, _imap_session
        env = _load_env_vars()
        store = load_json(store_path, {}) or {}
        msgs: Dict[str, Any] = store.get("messages") or {}
        last = store.get("last_scan")
        since = datetime.now(timezone.utc) - timedelta(days=days)
        if last:
            try:
                since = max(since, datetime.fromisoformat(last) - timedelta(days=2))
            except Exception:
                pass
        apps = applied_companies()
        host = (env.get("IMAP_HOST") or "imap.gmail.com").strip()
        added, errors, accounts = 0, [], _accounts(env)
        for user, pw in accounts:
            try:
                with _imap_session(host, user, pw) as conn:
                    typ, _ = conn.select('"[Gmail]/All Mail"', readonly=True)
                    if typ != "OK":
                        conn.select("INBOX", readonly=True)
                    q = f'after:{since.strftime("%Y/%m/%d")} {_GMAIL_QUERY}'
                    typ, data = conn.uid("SEARCH", "X-GM-RAW", f'"{q}"')
                    if typ != "OK":
                        typ, data = conn.uid("SEARCH", None, f'(SINCE {since.strftime("%d-%b-%Y")})')
                    uids = (data[0].split() if typ == "OK" and data and data[0] else [])[-max_per_account:]
                    for i in range(0, len(uids), 100):
                        chunk = b",".join(uids[i:i + 100])
                        typ, hd = conn.uid("FETCH", chunk, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)])")
                        if typ != "OK":
                            continue
                        for item in hd:
                            if not isinstance(item, tuple):
                                continue
                            uid_m = re.search(rb"UID (\d+)", item[0])
                            h = email.message_from_bytes(item[1])
                            mid = (h.get("Message-ID") or "").strip() or f"{user}:{uid_m.group(1).decode() if uid_m else ''}"
                            if mid in msgs:
                                continue
                            name, addr = parseaddr(_decode(h.get("From")))
                            dom = addr.split("@")[-1].lower() if "@" in addr else ""
                            subj = _decode(h.get("Subject"))
                            app = match_application(name, dom, subj, apps, from_local=addr.split("@")[0] if "@" in addr else "")
                            # weak matches (company only named in subject/sender) must also look like hiring mail
                            if not app or not uid_m or (app["score"] < 3 and not _HIRING_RX.search(f"{subj} {name}")):
                                continue
                            typ2, full = conn.uid("FETCH", uid_m.group(1), "(BODY.PEEK[])")
                            raw = next((x[1] for x in (full or []) if isinstance(x, tuple)), b"")
                            body = _body_text(email.message_from_bytes(raw)) if raw else ""
                            cat, cue = classify(subj, body)
                            try:
                                when = parsedate_to_datetime(h.get("Date")).astimezone(timezone.utc).isoformat(timespec="seconds")
                            except Exception:
                                when = ""
                            msgs[mid] = {"date": when, "account": "primary" if user == accounts[0][0] else "portal",
                                         "from_domain": dom, "from_name": name[:80], "subject": subj[:200],
                                         "company": app["company"], "title": app["title"] if app.get("title_named") else "",
                                         "category": cat, "cue": cue}
                            added += 1
            except Exception as e:
                errors.append(f"{type(e).__name__}: {str(e)[:120]}")
        store = {"last_scan": datetime.now(timezone.utc).isoformat(timespec="seconds"), "messages": msgs,
                 "errors": errors, "accounts_scanned": len(accounts)}
        atomic_write_json(store_path, store)
        return {"ok": not errors or added > 0, "added": added, "total": len(msgs), "errors": errors}
    finally:
        _LOCK.release()


def scan_if_stale(max_age_hours: float = 6.0) -> None:
    """Background refresh after a job scan or when the metrics page opens; quiet if recent or already running."""
    store = load_json(STORE_PATH, {}) or {}
    try:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(store["last_scan"])).total_seconds() / 3600
    except Exception:
        age = 1e9
    if age >= max_age_hours:
        threading.Thread(target=scan, daemon=True).start()


def summarize(store_path: str = STORE_PATH) -> Dict[str, Any]:
    """One row per application that got mail: the furthest stage reached (offer > interview > assessment > received),
    whether it was rejected after that, the decisive message, plus open action requests."""
    store = load_json(store_path, {}) or {}
    msgs = sorted((m for m in (store.get("messages") or {}).values() if m.get("category") in FUNNEL_ORDER + ("action",)),
                  key=lambda m: m.get("date") or "")
    per_app: Dict[str, Dict[str, Any]] = {}
    closed: List[Dict[str, Any]] = []
    actions: List[Dict[str, Any]] = []
    for m in msgs:
        if m["category"] == "action":
            actions.append({k: m.get(k) for k in ("date", "company", "title", "subject", "cue")})
            continue
        k = f"{norm_company(m['company'])}::{(m.get('title') or '').lower()}"
        cur = per_app.setdefault(k, {"company": m["company"], "title": m.get("title") or "", "stage": None, "rejected": False,
                                     "status": None, "date": "", "subject": "", "cue": "", "messages": 0})
        cur["messages"] += 1
        cat = m["category"]
        if cat == "rejected":
            cur["rejected"] = True
        elif cur["rejected"]:
            # mail after a rejection (a new receipt, an interview) is a new application cycle at this company:
            # the finished cycle stays on record as its own row
            closed.append(dict(cur, messages=cur["messages"] - 1))
            cur.update(stage=cat, rejected=False, messages=1)
        elif cur["stage"] is None or FUNNEL_ORDER.index(cat) < FUNNEL_ORDER.index(cur["stage"]):
            cur["stage"] = cat
        cur["status"] = "rejected" if cur["rejected"] else cur["stage"]
        cur.update(date=m.get("date") or "", subject=m.get("subject") or "", cue=m.get("cue") or "")
    apps = closed + list(per_app.values())
    counts = {c: sum(1 for a in apps if a["status"] == c) for c in FUNNEL_ORDER}
    return {"last_scan": store.get("last_scan"), "errors": store.get("errors") or [],
            "applications": sorted(apps, key=lambda a: a["date"], reverse=True),
            "status_counts": counts,
            "heard_back": sum(1 for a in apps if a["status"] != "received"),
            "ever_interviewed": sum(1 for a in apps if a["stage"] in ("interview", "offer")),
            "actions": actions[-15:][::-1], "messages_considered": len(msgs)}


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=45)
    a = ap.parse_args()
    print(json.dumps(scan(days=a.days), indent=1))
