import email
import imaplib
from contextlib import contextmanager
import os
import re
import subprocess
import time
from email.header import decode_header
from email.utils import parsedate_to_datetime
from typing import Optional
import httpx

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = os.path.abspath(os.path.join(BASE_DIR, "..", ".env"))
LAST_CODE_FILE = os.path.join(BASE_DIR, "logs", "last_used_security_code.txt")
GMAIL_CLI_BIN = os.path.expanduser("~/.gemini/antigravity/bin/gmail")


def _get_last_used_code() -> str:
    if os.path.exists(LAST_CODE_FILE):
        try:
            with open(LAST_CODE_FILE, "r", encoding="utf-8") as f:
                return f.read().strip()
        except Exception:
            pass
    return ""


def mark_code_used(code: str) -> None:
    try:
        os.makedirs(os.path.dirname(LAST_CODE_FILE), exist_ok=True)
        with open(LAST_CODE_FILE, "w", encoding="utf-8") as f:
            f.write(code.strip())
    except Exception:
        pass


def _load_env_vars() -> dict:
    env_map = dict(os.environ)
    if os.path.exists(ENV_PATH):
        try:
            with open(ENV_PATH, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    env_map[k.strip()] = v.strip().strip("'").strip('"')
        except Exception:
            pass
    return env_map


def _imap_open(host: str, user: str, app_pw: str) -> imaplib.IMAP4_SSL:
    conn = imaplib.IMAP4_SSL(host, timeout=15)
    try:
        if getattr(conn, "sock", None) is not None:
            conn.sock.settimeout(15)
        conn.login(user, app_pw)
        return conn
    except Exception:
        _imap_close(conn)
        raise


def _imap_close(conn) -> None:
    if conn is None:
        return
    try:
        conn.logout()
    except Exception:
        pass


@contextmanager
def _imap_session(host: str, user: str, app_pw: str):
    """Logged-in IMAP connection that is always logged out, even when the caller raises or returns early."""
    conn = _imap_open(host, user, app_pw)
    try:
        yield conn
    finally:
        _imap_close(conn)


def extract_8char_code_from_text(body_text: str) -> Optional[str]:
    """
    Extracts Greenhouse's 8-character alphanumeric security code from the email body.
    Typical Greenhouse email format:
      "<p>Copy and paste this code into the security code field on your application:</p><h1>10955827</h1>"
      or a standalone 8-character code line.
    """
    if not body_text:
        return None

    # 0. Exact Greenhouse HTML <h1>CODE</h1> tag
    m0 = re.search(r"<h1>\s*([A-Za-z0-9]{8})\s*</h1>", body_text, flags=re.IGNORECASE)
    if m0:
        return m0.group(1).strip()

    # 1. Look right after 'paste this code' / 'security code' / 'verification code'
    m1 = re.search(
        r"(?:paste this code[^:]*:|security code[^:]*:|verification code[^:]*:|enter the code[^:]*:)\s*(?:<[^>]+>\s*)*([A-Za-z0-9]{8})\b",
        body_text,
        flags=re.IGNORECASE
    )
    if m1:
        return m1.group(1).strip()

    # 2. Look for a standalone line containing exactly 8 alphanumeric characters
    for line in body_text.splitlines():
        clean_line = re.sub(r"<[^>]+>", "", line).strip()
        if re.fullmatch(r"[A-Za-z0-9]{8}", clean_line) and any(c.isdigit() for c in clean_line):
            return clean_line

    # 3. Look for 8-digit code anywhere in short Greenhouse verification body
    m3 = re.search(r"\b(\d{8})\b", body_text)
    if m3:
        return m3.group(1)

    return None


def fetch_greenhouse_code_via_gmail_cli(max_age_sec: int = 300) -> Optional[str]:
    """
    Primary (Passwordless): Uses the installed Antigravity Gmail Plugin CLI (gmail readonly read)
    to read the newest Greenhouse security code email from no-reply@us.greenhouse-mail.io
    across JUNK_GMAIL_USER (if connected), GMAIL_USER and the CLI's default account (.env).
    """
    env_vars = _load_env_vars()
    accounts = [a for a in (env_vars.get("JUNK_GMAIL_USER", "").strip(), env_vars.get("GMAIL_USER", "").strip()) if a] + [""]
    for acct in accounts:
        for cli in ("gmail", GMAIL_CLI_BIN):
            try:
                env = dict(os.environ)
                if acct:
                    env["AGY_ACCOUNT"] = acct
                proc = subprocess.run(
                    [cli, "readonly", "read", "greenhouse security code", "--max", "2"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    env=env
                )
                if proc.returncode == 0 and proc.stdout:
                    # Message 1 is always newest first
                    first_msg = proc.stdout.split("--- Message 2 ---")[0]
                    m_date = re.search(r"^Date:\s*(.+)$", first_msg, flags=re.MULTILINE)
                    if m_date and max_age_sec > 0:
                        try:
                            msg_dt = parsedate_to_datetime(m_date.group(1).strip())
                            if time.time() - msg_dt.timestamp() > max_age_sec:
                                continue
                        except Exception:
                            pass
                    code = extract_8char_code_from_text(first_msg)
                    if code and code != _get_last_used_code():
                        mark_code_used(code)
                        return code
            except Exception:
                continue
    return None


def fetch_greenhouse_code_via_imap(max_age_sec: int = 300) -> Optional[str]:
    """
    Fallback 2 (Local IMAP Backup): Polls Gmail / Google Workspace via IMAP4_SSL
    checking both JUNK_GMAIL_USER / JUNK_GMAIL_APP_PASSWORD and GMAIL_USER / GMAIL_APP_PASSWORD
    configured in career-radar-v3/.env.
    """
    env = _load_env_vars()
    imap_host = env.get("IMAP_HOST", "imap.gmail.com").strip()
    accounts = [
        (env.get("JUNK_GMAIL_USER", "").strip(), env.get("JUNK_GMAIL_APP_PASSWORD", "").strip().replace(" ", "")),
        (env.get("GMAIL_USER", "").strip(), env.get("GMAIL_APP_PASSWORD", "").strip().replace(" ", "")),
    ]

    for user, app_pw in accounts:
        if not user or not app_pw:
            continue
        try:
            with _imap_session(imap_host, user, app_pw) as mail:
                # Select [Gmail]/All Mail if available so codes filed into 'Careers/ATS Automated' are still read
                sel_status, _ = mail.select('"[Gmail]/All Mail"')
                if sel_status != "OK":
                    mail.select("INBOX")

                # Search recent emails from greenhouse or with 'verification code' / 'security code'
                status, data = mail.search(None, '(OR FROM "greenhouse" SUBJECT "code")')
                if status != "OK" or not data or not data[0]:
                    continue

                msg_ids = data[0].split()
                # Check last 5 matching messages newest-first
                for mid in reversed(msg_ids[-5:]):
                    res, msg_data = mail.fetch(mid, "(RFC822)")
                    if res != "OK" or not msg_data:
                        continue
                    for part in msg_data:
                        if isinstance(part, tuple):
                            msg = email.message_from_bytes(part[1])
                            subj_raw = msg.get("Subject", "")
                            subj_parts = decode_header(subj_raw)
                            subj = "".join(
                                (p.decode(enc or "utf-8", errors="ignore") if isinstance(p, bytes) else str(p))
                                for p, enc in subj_parts
                            )
                            from_hdr = str(msg.get("From", "")).lower()
                            if "greenhouse" not in from_hdr and "code" not in subj.lower() and "application" not in subj.lower():
                                continue

                            # Ignore emails older than max_age_sec so we never reuse a stale code
                            date_hdr = msg.get("Date")
                            if date_hdr and max_age_sec > 0:
                                try:
                                    msg_dt = parsedate_to_datetime(date_hdr)
                                    age_sec = time.time() - msg_dt.timestamp()
                                    if age_sec > max_age_sec:
                                        continue
                                except Exception:
                                    pass

                            body = ""
                            if msg.is_multipart():
                                for sub in msg.walk():
                                    ctype = sub.get_content_type()
                                    if ctype in ("text/plain", "text/html"):
                                        payload = sub.get_payload(decode=True)
                                        if payload:
                                            text_chunk = payload.decode(errors="ignore")
                                            if ctype == "text/html":
                                                text_chunk = re.sub(r"<[^>]+>", " ", text_chunk)
                                            body += "\n" + text_chunk
                            else:
                                payload = msg.get_payload(decode=True)
                                if payload:
                                    body = payload.decode(errors="ignore")
                                    body = re.sub(r"<[^>]+>", " ", body)

                            code = extract_8char_code_from_text(body)
                            if code and code != _get_last_used_code():
                                mark_code_used(code)
                                return code

        except Exception as e:
            print(f"[IMAP Code Fetcher] Error ({user}): {e}")

    return None


def fetch_greenhouse_code_via_apps_script() -> Optional[str]:
    """
    Fallback 1 (Passwordless Webhook): Polls the user's Google Apps Script Webhook
    (if extended with action='get_greenhouse_code').
    """
    env = _load_env_vars()
    webhook_url = env.get("APPS_SCRIPT_WEBHOOK_URL", "").strip()
    if not webhook_url or "YOUR_APPS_SCRIPT" in webhook_url:
        return None
    try:
        with httpx.Client(follow_redirects=True, timeout=10.0) as client:
            resp = client.get(f"{webhook_url}?action=get_greenhouse_code")
            if resp.status_code == 200:
                data = resp.json()
                code = (data.get("code") or "").strip()
                if len(code) == 8 and code != _get_last_used_code():
                    mark_code_used(code)
                    return code
    except Exception:
        pass
    return None


def poll_for_security_code(max_wait_seconds: int = 35) -> Optional[str]:
    """
    Polls in priority cascade every 4 seconds for up to max_wait_seconds:
      1. Official Gmail Plugin CLI (OAuth2, no password)
      2. Google Apps Script Webhook (no password)
      3. Gmail IMAP with App Password (hardened local fallback)
    """
    start = time.time()
    # Wait 5s initially so the email has time to arrive in Gmail
    time.sleep(5)
    while time.time() - start < max_wait_seconds:
        code = (
            fetch_greenhouse_code_via_gmail_cli()
            or fetch_greenhouse_code_via_apps_script()
            or fetch_greenhouse_code_via_imap()
        )
        if code:
            return code
        time.sleep(4)
    return None


_JOB_SENDER_RE = re.compile(
    r"workday\.com|myworkday|greenhouse|lever\.co|ashbyhq|smartrecruiters|icims|taleo|phenom|eightfold|jobvite|"
    r"successfactors|oraclecloud|avature|workable|bamboohr|jazzhr|recruitee|rippling|paylocity|ultipro|ukg\.|"
    r"hirevue|brassring|applytojob|breezy|jobalerts|jobgether|dayforce|ceridian|teamtailor|pinpointhq|gem\.com|modernloop|"
    r"goodtime\.io|calendly|paradox\.ai|hireright|sterlingcheck|checkr")
_RECEIPT_RE = re.compile(
    r"thank(?:s| you) for (?:applying|your application|your interest|submitting)|application (?:received|submitted|confirmation|acknowledg)|"
    r"received your application|we(?:'ve| have) received|verify your (?:candidate )?(?:account|email)|security code|verification code|"
    r"one[- ]time (?:pass)?code|account (?:created|activation|confirmation)|feedback on your (?:recent )?application|"
    r"unfortunately|not (?:be )?moving forward|other candidates|position has been filled|no longer under consideration|"
    r"update (?:on|regarding) your application|regarding your application|application status|job alert|jobs? (?:you may|for you)|recommended jobs")
_ACTION_RE = re.compile(
    r"interview|schedul|availability|phone screen|screening|assessment|take[- ]home|next steps|invit|secure your spot|"
    r"\boffer\b|speak with|chat with|meet with|calendly|goodtime|questionnaire|action required|complete (?:your|an|the)|follow[- ]?up|"
    r"\bscreen\b|\bcall\b|\bnda\b|please review|please sign|background check|reference check|portal access")
_JOB_CONTEXT_RE = re.compile(
    r"application|applying|applied|candidate|interview|position|\brole\b|career|recruit|\bjob\b|hiring|opportunit|assessment|"
    r"screening|questionnaire|offer|manager|director|program|operations|product|analyst|engineer")
_JOB_LOCAL_RE = re.compile(r"careers?|jobs?|recruit|talent|^hr|hr$|hiring|candidate|applicant|workday|staffing|people")
_AUTOMATED_LOCAL_RE = re.compile(
    r"no-?reply|do-?not-?reply|donotreply|careers?|jobs?|talent|recruit|^hr|hr$|notif|team|hello|info|scheduling|shortlist|otp|"
    r"workday|applicant|candidate|hiring|staffing|people|alerts?|mailer|news|support|feedback|system|admin|bounce|marketing")


def _organizer_known_companies() -> tuple:
    """(muted company names, applied company names), normalized; both best-effort."""
    import json as _json
    def norm(x):
        return re.sub(r"[^a-z0-9]", "", (x or "").lower())
    muted, applied = set(), set()
    root = os.path.dirname(BASE_DIR)
    try:
        with open(os.path.join(root, "company_mutes.json"), "r", encoding="utf-8") as f:
            for k, v in (_json.load(f) or {}).items():
                muted.add(norm((v or {}).get("name") or k))
    except Exception:
        pass
    try:
        with open(os.path.join(BASE_DIR, "applied_jobs_ledger.json"), "r", encoding="utf-8") as f:
            for v in ((_json.load(f) or {}).get("by_norm_key") or {}).values():
                if v.get("company"):
                    applied.add(norm(v["company"]))
    except Exception:
        pass
    return {m for m in muted if len(m) >= 3}, {a for a in applied if len(a) >= 3}


_ASSESSMENT_RE = re.compile(
    r"assessment|predictive index|personality|aptitude|skills? test|coding (?:test|challenge)|hirevue|codesignal|"
    r"hackerrank|codility|take[- ]home|\btest\b")
_INVITE_RE = re.compile(
    r"invit|secure your spot|schedule (?:your|an|a|time)|would like to (?:chat|speak|meet|talk|schedule|connect)|"
    r"book (?:a|your)|select (?:a |your )?time|(?:share|provide|send) your availability|new interview times|\boffer\b")
_INVITE_DONE_RE = re.compile(
    r"confirm|reminder|countdown|get ready|was submitted|cancel|rescheduled|recap|thank you for (?:interview|meeting|your time)")
_APPLICATION_WORDS_RE = re.compile(
    r"application|applying|applied|candidate|your interest in|position|\brole\b|requisition|\bjob\b|hiring|recruit|career")


def classify_job_email(from_hdr: str, subject: str, muted=frozenset(), applied=frozenset()) -> Optional[str]:
    """Where a job email goes (user rule, Dec 19: the inbox holds only what a person must answer):
    'keep' = stays in the inbox, starred (+ Careers/Action Needed label): a real person writing about a job,
             an assessment, or an invitation to interview / schedule / an offer.
    'task' = moves to Careers/Action Needed: other job mail that asks for something or is about an interview
             already set (action required, questionnaires, NDAs, confirmations, reminders, "next steps").
    'file' = moves to Careers/ATS Automated: receipts, verify-account, codes, surveys, status updates,
             rejections, muted companies.
    None   = not job mail: left alone."""
    from email.utils import parseaddr
    name, addr = parseaddr(from_hdr or "")
    addr = (addr or "").lower()
    local, _, domain = addr.partition("@")
    subj = (subject or "").lower()
    name_low = (name or "").lower()
    flat = re.sub(r"[^a-z0-9]", "", f"{name_low} {domain}")
    job_sender = bool(_JOB_SENDER_RE.search(domain))
    is_receipt = bool(_RECEIPT_RE.search(subj))
    is_action = bool(_ACTION_RE.search(subj)) or "meeting" in subj
    # Job mail: job wording, a hiring system, or a careers/recruiting mailbox. (Not "a company you applied to"
    # alone: Google's payment receipts must stay put.)
    job_ctx = bool(_JOB_CONTEXT_RE.search(subj)) or job_sender or bool(_JOB_LOCAL_RE.search(local))
    words = {w for w in re.findall(r"[a-z0-9]{4,}", f"{name_low} {subj} {domain.replace('.', ' ')}")}
    applied_hit = any(w == a or (len(w) >= 6 and a.startswith(w)) or (len(a) >= 5 and w.startswith(a)) for a in applied for w in words)
    if muted and any(m in flat for m in muted) and (job_ctx or is_action):
        return "file"
    automated = bool(_AUTOMATED_LOCAL_RE.search(local)) or job_sender or any(
        w in name_low for w in ("team", "careers", "recruiting", "talent", "notification", "hr ", " hr", "jobs", "workday",
                                "interviews", "do not reply", "assessment"))
    person_like = bool(name) and len(re.findall(r"[a-z]{2,}", name_low)) >= 2
    if not automated and person_like:
        # A real person: never filed away. Kept and starred when it's about a job.
        if job_ctx or (is_action and applied_hit):
            return "keep"
        return None
    is_job = job_ctx or (is_action and applied_hit)
    if not is_job:
        return None
    if _ASSESSMENT_RE.search(subj) or ("assessment" in name_low):
        return "keep"
    if _INVITE_RE.search(subj) and not _INVITE_DONE_RE.search(subj) and not is_receipt:
        return "keep"
    if is_action and not is_receipt:
        return "task"
    if is_receipt or job_sender or _JOB_LOCAL_RE.search(local):
        return "file"
    if automated and _APPLICATION_WORDS_RE.search(subj):
        return "file"  # "Your application for … at Palo Alto" from Workday@company.com, "Your Okta Application"
    return None


def organize_ats_inbox(label_name: str = "Careers/ATS Automated", days: int = 120, dry_run: bool = False) -> dict:
    """
    Keeps the inbox clean of application mail (see classify_job_email):
    - 'keep' (a person about a job, assessments, interview invitations) stays in the inbox, starred, and gets
      the 'Careers/Action Needed' label.
    - 'task' moves out of the inbox into 'Careers/Action Needed'.
    - 'file' moves out of the inbox into 'Careers/ATS Automated'.
    - Everything else is left alone. Looks at the last `days` days of the inbox.
    """
    env = _load_env_vars()
    imap_host = env.get("IMAP_HOST", "imap.gmail.com").strip()
    user = env.get("GMAIL_USER", "").strip()
    app_pw = env.get("GMAIL_APP_PASSWORD", "").strip().replace(" ", "")
    if not user or not app_pw:
        return {"ok": False, "moved": 0, "starred": 0, "error": "Missing GMAIL_USER or GMAIL_APP_PASSWORD in .env"}
    muted, applied = _organizer_known_companies()

    def _dec(raw):
        try:
            return "".join((p.decode(enc or "utf-8", errors="ignore") if isinstance(p, bytes) else str(p))
                           for p, enc in decode_header(raw or ""))
        except Exception:
            return str(raw or "")

    moved_count = 0
    starred_count = 0
    plan = []
    try:
        with _imap_session(imap_host, user, app_pw) as conn:
            if not dry_run:
                for lbl in (label_name, "Careers/Action Needed"):
                    try:
                        conn.create(f'"{lbl}"')
                    except Exception:
                        pass
            conn.select("INBOX", readonly=dry_run) if dry_run else conn.select("INBOX")
            since = time.strftime("%d-%b-%Y", time.localtime(time.time() - days * 86400))
            typ, data = conn.uid("SEARCH", None, f"(SINCE {since})")
            uids = data[0].split() if typ == "OK" and data and data[0] else []
            for uid in uids:
                try:
                    htyp, hdata = conn.uid("FETCH", uid, "(FLAGS BODY.PEEK[HEADER.FIELDS (SUBJECT FROM)])")
                    if htyp != "OK" or not hdata or not isinstance(hdata[0], tuple):
                        continue
                    flags = (hdata[0][0] or b"").decode(errors="ignore")
                    msg = email.message_from_bytes(hdata[0][1])
                    frm, subj = _dec(msg.get("From", "")), _dec(msg.get("Subject", ""))
                except Exception:
                    continue
                kind = classify_job_email(frm, subj, muted, applied)
                if not kind:
                    continue
                plan.append({"kind": kind, "from": frm[:80], "subject": subj[:100]})
                if dry_run:
                    continue
                if kind == "keep":
                    if "\\Flagged" not in flags:
                        conn.uid("STORE", uid, "+FLAGS", "(\\Flagged)")
                        conn.uid("COPY", uid, '"Careers/Action Needed"')
                        starred_count += 1
                else:
                    dest = "Careers/Action Needed" if kind == "task" else label_name
                    cp_res = conn.uid("COPY", uid, f'"{dest}"')
                    if cp_res and cp_res[0] == "OK":
                        conn.uid("STORE", uid, "+FLAGS", "(\\Deleted)")
                        moved_count += 1
            if not dry_run:
                conn.expunge()
        return {"ok": True, "moved": moved_count, "starred": starred_count, "label": label_name, "account": user,
                **({"plan": plan} if dry_run else {})}
    except Exception as e:
        return {"ok": False, "moved": moved_count, "starred": starred_count, "error": str(e)}


def organize_ats_inbox_soon(delays=(0, 180, 600)) -> None:
    """Run the organizer now and again a few minutes later, so the receipt for the application that was just
    submitted (which arrives after the fact) is filed too. Call it from a background thread."""
    last = 0
    for d in delays:
        time.sleep(max(0, d - last))
        last = d
        try:
            organize_ats_inbox()
        except Exception:
            pass


def fetch_workday_verification_link_or_code(max_wait_seconds: int = 55, tenant_host: str = "") -> Optional[dict]:
    """
    Polls Gmail (via Gmail CLI OAuth first, then IMAP [Gmail]/All Mail + INBOX) for Workday's
    'Verify your candidate account' activation link or security code.
    Filters links by tenant_host (or tenant slug) when provided so it never clicks a stale link
    from a different company's Workday tenant.
    """
    env = _load_env_vars()
    imap_host = env.get("IMAP_HOST", "imap.gmail.com").strip()
    user = env.get("GMAIL_USER", "").strip()
    app_pw = env.get("GMAIL_APP_PASSWORD", "").strip().replace(" ", "")
    host_low = (tenant_host or "").strip().lower()
    tenant_slug = host_low.split(".")[0] if host_low else ""

    used_urls_path = os.path.join(BASE_DIR, "logs", "used_workday_activation_urls.txt")
    used_urls = set()
    if os.path.exists(used_urls_path):
        try:
            with open(used_urls_path, "r", encoding="utf-8") as uf:
                used_urls = {line.strip() for line in uf if line.strip()}
        except Exception:
            used_urls = set()

    def _record_used_url(u_val: str) -> None:
        try:
            os.makedirs(os.path.dirname(used_urls_path), exist_ok=True)
            with open(used_urls_path, "a", encoding="utf-8") as uf:
                uf.write(u_val.strip() + "\n")
        except Exception:
            pass

    def _url_matches_tenant(u_val: str) -> bool:
        ul = u_val.lower()
        if u_val.strip() in used_urls:
            return False
        if not host_low:
            return True
        if host_low in ul:
            return True
        if tenant_slug and f"://{tenant_slug}." in ul:
            return True
        return False

    def _scan_imap(conn) -> Optional[dict]:
        for mbox in ('"[Gmail]/All Mail"', "INBOX"):
            sel_st, _ = conn.select(mbox)
            if sel_st != "OK":
                continue
            typ, data = conn.search(None, '(OR FROM "workday" SUBJECT "Verify")')
            if typ == "OK" and data and data[0]:
                uids = data[0].split()
                for uid in reversed(uids[-15:]):
                    ftyp, fdata = conn.fetch(uid, '(BODY.PEEK[])')
                    if ftyp != "OK" or not fdata or not isinstance(fdata[0], tuple):
                        continue
                    msg = email.message_from_bytes(fdata[0][1])
                    sender = (msg.get("From") or "").lower()
                    subj = (msg.get("Subject") or "").lower()

                    # Skip emails older than 24 hours
                    date_hdr = msg.get("Date")
                    if date_hdr:
                        try:
                            msg_dt = parsedate_to_datetime(date_hdr)
                            if time.time() - msg_dt.timestamp() > 86400:
                                continue
                        except Exception:
                            pass

                    if any(w in sender for w in ("workday", "myworkday", "myworkdayjobs")) or any(w in subj for w in ("verify", "workday", "activate", "confirm")):
                        body = ""
                        if msg.is_multipart():
                            for part in msg.walk():
                                ctype = part.get_content_type()
                                if ctype in ("text/plain", "text/html"):
                                    payload = part.get_payload(decode=True)
                                    if payload:
                                        body += "\n" + payload.decode(errors="ignore")
                        else:
                            payload = msg.get_payload(decode=True)
                            if payload:
                                body = payload.decode(errors="ignore")

                        urls = re.findall(r'https?://[a-zA-Z0-9.-]*myworkday[a-zA-Z0-9.-]*/[^\s"\'<>]+', body)
                        for u in urls:
                            u_clean = u.rstrip('.,)>]"\'')
                            if any(k in u_clean.lower() for k in ("verify", "activate", "confirm", "token", "auth")) and _url_matches_tenant(u_clean):
                                _record_used_url(u_clean)
                                return {"type": "url", "value": u_clean}

                        if not host_low or tenant_slug in sender or tenant_slug in body.lower():
                            m_code = re.search(r'\b(\d{6,8})\b', body)
                            if m_code:
                                return {"type": "code", "value": m_code.group(1)}
        return None

    conn = None  # one IMAP login for the whole wait instead of a fresh login every 3 s
    start_time = time.time()
    try:
        while time.time() - start_time < max_wait_seconds:
            # 1. Try Official Gmail Plugin CLI (OAuth2, reads across All Mail)
            for cli in ("gmail", GMAIL_CLI_BIN):
                try:
                    q_str = f"Verify your candidate account {tenant_slug}".strip() if tenant_slug else "Verify your candidate account"
                    proc = subprocess.run(
                        [cli, "readonly", "read", q_str, "--max", "4"],
                        capture_output=True,
                        text=True,
                        timeout=10,
                    )
                    if proc.returncode == 0 and proc.stdout:
                        urls = re.findall(r'https?://[a-zA-Z0-9.-]*myworkday[a-zA-Z0-9.-]*/[^\s"\'<>]+', proc.stdout)
                        for u in urls:
                            u_clean = u.rstrip('.,)>]"\'')
                            if any(k in u_clean.lower() for k in ("verify", "activate", "confirm", "token", "auth")) and _url_matches_tenant(u_clean):
                                _record_used_url(u_clean)
                                return {"type": "url", "value": u_clean}
                except Exception:
                    pass

            # 2. Poll Gmail IMAP ([Gmail]/All Mail and INBOX so organized emails are never missed)
            if user and app_pw:
                try:
                    if conn is None:
                        conn = _imap_open(imap_host, user, app_pw)
                    found = _scan_imap(conn)
                    if found:
                        return found
                except Exception:
                    _imap_close(conn)  # reconnect on the next poll
                    conn = None
            time.sleep(3)
    finally:
        _imap_close(conn)
    return None




def fetch_portal_code(sender_hints, since_epoch: float, max_wait_seconds: int = 90, digits: str = r"\d{6}") -> Optional[str]:
    """
    Verification code a careers portal just emailed (Eightfold, Amazon and others). Read-only: BODY.PEEK leaves the
    message unread, nothing is moved or deleted. Only messages that arrived after `since_epoch` and come from one of
    `sender_hints` (substring of the From header) count, so an older code is never reused.
    """
    import email as _email
    from email.utils import parsedate_to_datetime
    env = _load_env_vars()
    host = env.get("IMAP_HOST", "imap.gmail.com").strip()
    accounts = [(env.get("GMAIL_USER", "").strip(), env.get("GMAIL_APP_PASSWORD", "").strip().replace(" ", "")),
                (env.get("JUNK_GMAIL_USER", "").strip(), env.get("JUNK_GMAIL_APP_PASSWORD", "").strip().replace(" ", ""))]
    seen_users, deadline = set(), time.time() + max_wait_seconds
    hints = [h.lower() for h in sender_hints]
    while time.time() < deadline:
        for user, app_pw in accounts:
            if not user or not app_pw or (user, app_pw) in seen_users and len(accounts) == 1:
                continue
            try:
                with _imap_session(host, user, app_pw) as mail:
                    mail.select("INBOX", readonly=True)
                    since = time.strftime("%d-%b-%Y", time.localtime(since_epoch - 86400))
                    status, data = mail.search(None, f'(SINCE "{since}")')
                    ids = (data[0].split() if status == "OK" and data and data[0] else [])[-25:]
                    for mid in reversed(ids):
                        st, msg_data = mail.fetch(mid, "(BODY.PEEK[])")
                        if st != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                            continue
                        msg = _email.message_from_bytes(msg_data[0][1])
                        sender = (msg.get("From") or "").lower()
                        if not any(h in sender for h in hints):
                            continue
                        try:
                            if parsedate_to_datetime(msg.get("Date")).timestamp() < since_epoch - 30:
                                continue
                        except Exception:
                            continue
                        parts = [msg] if not msg.is_multipart() else [p for p in msg.walk() if p.get_content_type() in ("text/plain", "text/html")]
                        for part in parts:
                            try:
                                body = part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "ignore")
                            except Exception:
                                continue
                            import html as _html
                            body = re.sub(r"(?is)<(style|script)[^>]*>.*?</\1>", " ", body)
                            text = re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", body)))
                            m = re.search(r"(?:code|passcode|verification|one-time)[^0-9]{0,120}?\b(" + digits + r")\b", text, re.I)
                            if m:
                                return m.group(1)
            except Exception as e:
                print(f"[IMAP Code Fetcher] portal code check failed ({type(e).__name__})")
        time.sleep(6)
    return None
