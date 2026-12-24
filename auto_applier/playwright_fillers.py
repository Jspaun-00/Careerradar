import json
try:
    from json_store import atomic_write_json, load_json
except ImportError:
    from auto_applier.json_store import atomic_write_json, load_json
import os
import random
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
try:
    from patchright.sync_api import Page, sync_playwright
except ImportError:
    from playwright.sync_api import Page, sync_playwright

from email_code_fetcher import (
    fetch_greenhouse_code_via_apps_script,
    fetch_greenhouse_code_via_gmail_cli,
    fetch_greenhouse_code_via_imap,
    mark_code_used,
)
from question_engine import GUESS_SOURCES, QuestionEngine
from resume_bridge import resolve_resume_pdf
from self_healer import SelfHealer
import importlib as _importlib
import form_recovery as _form_recovery
_importlib.reload(_form_recovery)  # app.py reloads the fillers per job but not this module
from form_recovery import SUBMIT_BUTTON_SELECTOR, blocked_field_keys, blocked_fields_state, clear_tags
from universal_filler import UniversalGuestFiller
from workday_filler import WorkdayFiller

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SCREENSHOTS_DIR = os.path.join(BASE_DIR, "staged_screenshots")
LOGS_DIR = os.path.join(BASE_DIR, "logs")
PROFILE_DIR_PRIMARY = os.path.join(BASE_DIR, "chrome_profile")
PROFILE_DIR_SLOT2 = os.path.join(BASE_DIR, "chrome_profile_slot2")


def detect_ats_type(url: str, ats_label: str = "") -> str:
    u = (url or "").lower()
    a = (ats_label or "").lower()
    import amazon_filler
    if amazon_filler.is_amazon_url(url):
        return "amazon"  # supervised only (amazon_filler)
    if "greenhouse.io" in u or "gh_jid=" in u or "grnh.se" in u or "greenhouse" in a:
        return "greenhouse"
    if "lever.co" in u or "lever" in a:
        return "lever"
    if "ashbyhq.com" in u or "ashby" in a:
        return "ashby"
    if "smartrecruiters.com" in u or "smartrecruiters" in a:
        return "smartrecruiters"
    if "myworkdayjobs.com" in u or "myworkdaysite.com" in u or "workday" in a:
        return "workday"
    import eightfold_filler
    if eightfold_filler.is_eightfold_url(url) or "eightfold" in a:
        return "eightfold"
    import oracle_filler
    if oracle_filler.is_oracle_url(url) or "oracle hcm" in a:
        return "oracle"
    if "workable.com" in u:
        return "workable"
    if "bamboohr.com" in u:
        return "bamboohr"
    if "pinpointhq.com" in u or "pinpoint" in a:
        return "pinpoint"
    if "breezy.hr" in u or "breezy" in a:
        return "breezy"
    if "applytojob.com" in u or "jazz.co" in u or "jazzhr" in a:
        return "jazzhr"
    if "paylocity.com" in u or "paylocity" in a:
        return "paylocity"
    if "dover.com" in u or "dover" in a:
        return "dover"
    if "recruitee.com" in u or "recruitee" in a:
        return "recruitee"
    if "personio.de" in u or "personio.com" in u or "personio" in a:
        return "personio"
    if "rippling.com" in u or "rippling" in a:
        return "rippling"
    if "jobvite.com" in u:
        return "jobvite"
    if "icims.com" in u:
        return "icims"
    if "ultipro.com" in u or "ukg.net" in u:
        return "ukg"
    if "dayforcehcm.com" in u:
        return "dayforce"
    if "adp.com" in u:
        return "adp"
    return "generic"


def parse_greenhouse_slug_and_id(url: str, company: str = "") -> Tuple[Optional[str], Optional[str]]:
    """
    Extracts (board_slug, job_id) from Greenhouse URLs, including:
    - https://boards.greenhouse.io/andurilindustries/jobs/5241160007?gh_jid=5241160007
    - https://job-boards.greenhouse.io/anthropic/jobs/5398328008
    - https://stripe.com/jobs/search?gh_jid=8081754
    - https://grnh.se/6l0r4c4s7us (follows redirect to resolve slug & gh_jid)
    """
    target_url = url or ""
    seen_urls = [target_url]
    if "grnh.se/" in target_url.lower():
        try:
            class _Record(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, req, fp, code, msg, headers, newurl):
                    seen_urls.append(newurl)
                    return super().redirect_request(req, fp, code, msg, headers, newurl)
            req = urllib.request.Request(target_url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.build_opener(_Record).open(req, timeout=8) as resp:
                target_url = resp.url or target_url
        except Exception:
            pass

    m1 = re.search(r"greenhouse\.io/([^/\?]+)/jobs/(\d+)", target_url)
    if m1:
        return m1.group(1), m1.group(2)
    m2 = re.search(r"for=([^&]+).*?token=(\d+)", target_url)
    if m2:
        return m2.group(1), m2.group(2)

    # Check corporate URL with ?gh_jid=123456
    m_jid = re.search(r"[?&]gh_jid=(\d+)", target_url)
    if m_jid:
        jid = m_jid.group(1)
        m_board = re.search(r"[?&]board=([^&]+)", target_url)
        if m_board:
            return m_board.group(1), jid
        # Derive slug from company or domain
        comp_clean = re.sub(r"(?i)\s+(Industries|LLC|Inc\.?|Corp\.?|Corporation|Technologies|Systems|Works|AI)", "", company or "").strip()
        slug_guess = re.sub(r"[^a-z0-9]", "", comp_clean.lower())
        domain_map = {
            "anduril": "andurilindustries",
            "waymo": "waymo",
            "datadog": "datadog",
            "pinterest": "pinterest",
            "abnormal": "abnormalsecurity",
            "navan": "tripactions",
            "wiz": "wizinc",
            "orcasecurity": "orcasecurity",
            "orca": "orcasecurity",
            "disco": "disco",
            "revolutionmedicines": "revolutionmedicines",
            "catonetworks": "catonetworks",
            "cockroachlabs": "cockroachlabs",
        }
        if slug_guess in domain_map:
            return domain_map[slug_guess], jid
        found = _probe_greenhouse_board(_greenhouse_slug_candidates(slug_guess, seen_urls + [target_url]), jid)
        return found or slug_guess or None, jid

    return None, None


_HOST_NOISE = {"www", "careers", "career", "jobs", "job", "apply", "com", "io", "co", "ai", "net", "org", "us", "inc", "hq"}


def _greenhouse_slug_candidates(slug_guess: str, urls) -> List[str]:
    """Board-name guesses for a corporate ?gh_jid= page: company name, then every host the link passed through
    (fiber.google.com -> googlefiber / fibergoogle)."""
    cands: List[str] = []
    def add(c):
        c = re.sub(r"[^a-z0-9]", "", (c or "").lower())
        if c and c not in cands:
            cands.append(c)
    add(slug_guess)
    for u in urls:
        host = urllib.parse.urlparse(u or "").netloc.lower().split(":")[0]
        parts = [p for p in host.split(".") if p and p not in _HOST_NOISE]
        if parts:
            add("".join(reversed(parts)))
            add("".join(parts))
            for p in parts:
                add(p)
    if slug_guess:
        add(slug_guess + "inc")
    return cands[:8]


def _probe_greenhouse_board(candidates: List[str], job_id: str) -> Optional[str]:
    """First board slug whose public Job Board API knows this job id (a few quick GETs, only when the guess is unknown)."""
    for slug in candidates:
        try:
            req = urllib.request.Request(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{job_id}", headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                if resp.status == 200:
                    return slug
        except Exception:
            continue
    return None


def fetch_greenhouse_api_schema(board_slug: str, job_id: str) -> Tuple[bool, Dict[str, Dict[str, Any]], str]:
    """
    Queries Greenhouse's public Job Board API (?questions=true) to:
    1. Verify the job is still live (returns False if 404).
    2. Build a deterministic map of field_name -> {label, required, type, options}.
    """
    api_url = f"https://boards-api.greenhouse.io/v1/boards/{board_slug}/jobs/{job_id}?questions=true"
    try:
        req = urllib.request.Request(api_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return False, {}, f"HTTP {e.code} on Greenhouse API"
    except Exception as e:
        return True, {}, f"API schema fetch skipped: {e}"

    field_map: Dict[str, Dict[str, Any]] = {}
    for q_list_key in ("questions", "location_questions", "demographic_questions"):
        q_block = data.get(q_list_key)
        if isinstance(q_block, dict):
            q_items = q_block.get("questions", [])
        elif isinstance(q_block, list):
            q_items = q_block
        else:
            q_items = []

        for q in q_items:
            label = q.get("label") or ""
            required = bool(q.get("required"))
            desc = q.get("description") or ""
            fields_arr = q.get("fields", [])
            if fields_arr:
                for f in fields_arr:
                    fname = f.get("name") or ""
                    ftype = f.get("type") or ""
                    opts = [str(v.get("label", "")).strip() for v in f.get("values", []) if v.get("label") is not None]
                    if fname:
                        field_map[fname] = {
                            "label": label,
                            "description": desc,
                            "required": required,
                            "type": ftype,
                            "options": opts
                        }
            elif q.get("id") is not None and isinstance(q.get("answer_options"), list):
                qid = str(q.get("id"))
                ftype = q.get("type") or "multi_value_single_select"
                opts = [str(v.get("label", "")).strip() for v in q.get("answer_options", []) if v.get("label") is not None]
                for key_alias in (qid, f"demographic_answers[{qid}]", f"question_{qid}"):
                    field_map[key_alias] = {
                        "label": label,
                        "description": desc,
                        "required": required,
                        "type": ftype,
                        "options": opts
                    }

    return True, field_map, data.get("title", "")


# Chrome build the applier drives. Set CAREER_RADAR_BROWSER_CHANNEL=chrome-beta in .env (with Chrome Beta installed)
# to give the applier its own app in the Dock, which macOS can pin to one desktop (Dock icon > Options > Assign To).
_HUMAN_REASONS = {
    "staged_captcha_gate": "CAPTCHA challenge",
    "validation_blocked": "required field(s) not filled",
    "needs_email_code": "email verification code",
    "needs_sign_in": "sign in to the portal",
}


def _notify_needs_human(report, max_wait_sec: int) -> None:
    """macOS banner when the applier is waiting on a person (CAPTCHA, blocked field, email code). Never raises."""
    reason = _HUMAN_REASONS.get(report.get("status") or "")
    if not reason or os.environ.get("CAREER_RADAR_NO_NOTIFY"):
        return
    try:
        import subprocess
        company = re.sub(r'["\\]', "", str(report.get("company") or "an application"))[:60]
        msg = f"{company}: {reason}. Waiting up to {max_wait_sec // 60 or 1} min in the applier window."
        subprocess.Popen(
            ["osascript", "-e", f'display notification "{msg}" with title "Career Radar needs you" sound name "Glass"'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass


_SOURCE_NAMES = {
    "deterministic": "rule", "memory": "memory", "ollama_fallback": "ollama", "fallback_guess": "guess",
    "needs_human": "needs_human", "essay": "essay", "human": "human",
}


def _sr_radio_checked(page, r_key: str) -> Optional[bool]:
    """Whether the SmartRecruiters radio tagged r_key is selected: True/False, or None when the state can't be read
    (then the click is trusted, as before)."""
    try:
        return page.evaluate("""(rKey) => {
            const all = (root) => { let f = []; try { f = Array.from(root.querySelectorAll('*')); } catch(e) {}
                for (const n of [...f]) if (n.shadowRoot) f.push(...all(n.shadowRoot)); return f; };
            const rEl = all(document).find(n => n.getAttribute && n.getAttribute('data-agy-sr-rkey') === rKey);
            if (!rEl) return null;
            const probes = [rEl];
            if (rEl.shadowRoot) probes.push(...all(rEl.shadowRoot).filter(n => n.matches && n.matches('input[type="radio"], [role="radio"]')));
            let known = false;
            for (const p of probes) {
                if (p.type === 'radio') { known = true; if (p.checked) return true; }
                const ac = p.getAttribute && p.getAttribute('aria-checked');
                if (ac !== null && ac !== undefined) { known = true; if (ac === 'true') return true; }
                if (p.hasAttribute && (p.hasAttribute('checked') || p.hasAttribute('selected'))) return true;
                if ('checked' in p && typeof p.checked === 'boolean') { known = true; if (p.checked) return true; }
            }
            return known ? false : null;
        }""", r_key)
    except Exception:
        return None


def _norm_label(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[*✱]", "", str(text or ""))).strip().lower()


def annotate_answer_sources(report: Dict[str, Any], answer_log: List[Dict[str, Any]]) -> None:
    """Adds 'source' (rule / memory / ollama / guess / essay / vision / human / profile) and the full, untruncated
    'question' to every filled field, so a run can be audited without guessing where an answer came from."""
    logs = [(_norm_label(e.get("label")), e) for e in (answer_log or []) if e.get("label")]
    human = {_norm_label(h.get("label"))[:60] for h in report.get("human_edits") or []}
    for f in report.get("fields_filled") or []:
        raw = str(f.get("label") or "")
        vision = raw.startswith("[Ollama Vision Healed]")
        key = _norm_label(raw.replace("[Ollama Vision Healed]", ""))
        hit = None
        if len(key) >= 3:
            for lbl, e in reversed(logs):
                if lbl == key or lbl.startswith(key):
                    hit = e
                    break
        if hit and len(hit["label"]) > len(raw):
            f["question"] = hit["label"]
        if key[:60] in human:
            f["source"] = "human"
        elif vision:
            f["source"] = "vision"
        elif hit:
            f["source"] = _SOURCE_NAMES.get(hit.get("source") or "", hit.get("source") or "rule")
        else:
            f["source"] = "profile"


def _browser_channel() -> str:
    try:
        from email_code_fetcher import _load_env_vars
        return (_load_env_vars().get("CAREER_RADAR_BROWSER_CHANNEL") or "chrome").strip() or "chrome"
    except Exception:
        return os.environ.get("CAREER_RADAR_BROWSER_CHANNEL", "chrome").strip() or "chrome"


BROWSER_CHANNEL = _browser_channel()


class AutoApplierEngine:
    """
    Multi-ATS Playwright Autofill & Safe Staging Engine.
    Supports Greenhouse, Lever, and Ashby.
    """

    def __init__(self, headless: bool = False, dry_run: bool = True, supervised: bool = False):
        self.headless = headless
        self.dry_run = dry_run
        # supervised=False (auto-apply): never wait on a person. A job that gets stuck is left in Staged
        # (with its screenshot) and the run moves on. supervised=True (the Staged page's "run with me
        # watching"): the old behaviour, waiting up to 10 minutes for you to finish a stuck form.
        self.supervised = supervised
        self.qe = QuestionEngine()
        self.healer = SelfHealer()
        self.workday = WorkdayFiller(self.qe, self.healer)
        self.workday.supervised = supervised
        self.universal = UniversalGuestFiller(self.qe, self.healer)
        self.universal.supervised = supervised
        os.makedirs(SCREENSHOTS_DIR, exist_ok=True)
        os.makedirs(LOGS_DIR, exist_ok=True)

    def apply_to_job(
        self,
        url: str,
        company: str,
        job_title: str,
        custom_resume_path: Optional[str] = None
    ) -> Dict[str, Any]:
        start_ts = time.time()
        ats = detect_ats_type(url)
        resume_path, resume_source = (
            (custom_resume_path, "explicit")
            if custom_resume_path and os.path.exists(custom_resume_path)
            else resolve_resume_pdf(company, job_title)
        )
        # Drafts only (fill, never submit): with no company-tailored resume yet, attach the general base resume.
        # The user chose this on 5 Dec 2026; a real submission still requires the tailored one.
        # Amazon: only the role's own tailored resume (owner 2026-12-22), never the base resume or a loose
        # company+title-word match (200 Amazon roles: that could attach another Amazon role's resume).
        if ats == "amazon" and resume_source != "explicit":
            import amazon_filler
            resume_path = amazon_filler.role_resume(url)
            resume_source = "amazon_role_folder" if resume_path else "missing_tailored_resume (this Amazon role)"
        if not resume_path and self.dry_run and ats != "amazon":
            base_resume = os.path.join(BASE_DIR, "base_resumes", "Jeremy Spaunhurst Resume.pdf")
            if os.path.exists(base_resume):
                resume_path, resume_source = base_resume, "base_resume (draft only)"

        report: Dict[str, Any] = {
            "timestamp": datetime.now().isoformat(),
            "company": company,
            "job_title": job_title,
            "original_url": url,
            "final_url": url,
            "ats": ats,
            "mode": "DRY_RUN_STAGED" if self.dry_run else "LIVE_SUBMIT",
            "status": "pending",
            "resume_pdf": resume_path,
            "resume_source": resume_source,
            "fields_filled": [],
            "fields_skipped": [],
            "errors": [],
            "captcha_detected": False,
            "screenshot_path": "",
            "duration_sec": 0.0
        }

        if not resume_path or not os.path.exists(resume_path):
            report["status"] = "error"
            report["errors"].append("No tailored resume for this Amazon role: build it on the Jobs page first." if ats == "amazon"
                                    else "No compiled resume PDF found.")
            return report

        # Guard: Never re-submit a job that has already been submitted (Req-ID-aware single source of truth)
        if not self.dry_run and self._is_already_submitted_in_db_or_logs(url, company, job_title):
            report["status"] = "already_applied"
            report.setdefault("warnings", []).append("Skipped: Job was already submitted previously.")
            return report

        # Pre-flight check for Greenhouse via API before launching browser
        gh_schema: Dict[str, Dict[str, Any]] = {}
        gh_slug, gh_id = None, None
        if ats == "greenhouse":
            gh_slug, gh_id = parse_greenhouse_slug_and_id(url, company)
            if gh_slug and gh_id:
                is_live, gh_schema, api_msg = fetch_greenhouse_api_schema(gh_slug, gh_id)
                # Only treat 404 as closed if the URL itself is a direct greenhouse.io URL (not a guessed corporate slug)
                if not is_live and "greenhouse.io" in (url or "").lower():
                    report["status"] = "closed_or_expired"
                    report["errors"].append(f"Greenhouse job {gh_slug}/{gh_id} is closed ({api_msg}).")
                    report["duration_sec"] = round(time.time() - start_ts, 2)
                    return report

        # Workday & SmartRecruiters enforce checks against headless browsers, so always run headed unless forced
        use_headless = False if ats in ("workday", "smartrecruiters") else self.headless

        with sync_playwright() as p:
            os.makedirs(PROFILE_DIR_PRIMARY, exist_ok=True)
            os.makedirs(PROFILE_DIR_SLOT2, exist_ok=True)
            context = None
            fallback_browser = None
            for prof_dir in (PROFILE_DIR_PRIMARY, PROFILE_DIR_SLOT2):
                try:
                    context = p.chromium.launch_persistent_context(
                        user_data_dir=prof_dir,
                        channel=BROWSER_CHANNEL,
                        headless=use_headless,
                        chromium_sandbox=True,
                        args=["--test-type"],
                        viewport={"width": 1280, "height": 1000},
                        ignore_default_args=["--enable-automation", "--no-sandbox"]
                    )
                    break
                except Exception:
                    continue
            if context is None:
                fallback_browser = p.chromium.launch(
                    channel=BROWSER_CHANNEL,
                    headless=use_headless,
                    chromium_sandbox=True,
                    args=["--test-type"],
                    ignore_default_args=["--enable-automation", "--no-sandbox"]
                )
                context = fallback_browser.new_context(viewport={"width": 1280, "height": 1000})

            page = context.pages[0] if context.pages else context.new_page()
            if not use_headless:
                try:
                    page.bring_to_front()
                except Exception:
                    pass

            try:
                # Umbrella 1: Locked Native ATS Fillers (Zero changes to working handlers)
                if ats == "greenhouse":
                    self._fill_greenhouse(page, url, gh_slug, gh_id, gh_schema, company, job_title, resume_path, report)
                elif ats == "lever":
                    self._fill_lever(page, url, company, job_title, resume_path, report)
                elif ats == "ashby":
                    self._fill_ashby(page, url, company, job_title, resume_path, report)
                elif ats == "workday":
                    self.workday.fill_workday(page, url, company, job_title, resume_path, report, dry_run=self.dry_run)
                elif ats == "smartrecruiters":
                    self._fill_smartrecruiters(page, url, company, job_title, resume_path, report)
                elif ats == "eightfold":
                    import eightfold_filler
                    eightfold_filler.fill_eightfold(page, url, company, job_title, resume_path, report, self.qe)
                elif ats == "amazon":
                    import amazon_filler
                    amazon_filler.fill_amazon(page, url, company, job_title, resume_path, report, self.universal,
                                              supervised=bool(getattr(self, "supervised", False)), notify=_notify_needs_human)
                elif ats == "oracle":
                    import oracle_filler
                    oracle_filler.fill_oracle(page, url, company, job_title, resume_path, report, self.qe, self.universal)
                elif ats in ("workable", "bamboohr"):
                    self._fill_generic_ats(page, url, ats, company, job_title, resume_path, report)
                # Umbrella 2: Sandboxed Universal Guest-Form Filler (Pinpoint, BreezyHR, JazzHR, Paylocity, Dover, Recruitee, Rippling, Guest Forms)
                elif ats in ("pinpoint", "breezy", "jazzhr", "paylocity", "dover", "recruitee", "personio", "rippling", "generic"):
                    self.universal.fill_universal(page, url, ats, company, job_title, resume_path, report, dry_run=self.dry_run)
                else:
                    self._fill_generic_ats(page, url, ats, company, job_title, resume_path, report)

                # Layer 3 Vision Self-Healer is strictly error-driven (invoked ONLY after a real validation error in _attempt_live_submit / Workday retry, never pre-submit on optional fields!)

                # Live submit attempt if applicable
                if report["status"] in ("staged_ready", "pending") and ats in ("greenhouse", "lever", "ashby") and not self.dry_run:
                    self._review_answers_before_submit(page, ats, company, job_title, report)
                if report["status"] in ("staged_ready", "submitted", "pending", "skipped_cover_letter_required"):
                    if not self.dry_run and ats not in ("workday", "amazon") and report["status"] != "skipped_cover_letter_required":  # Amazon: you press Submit
                        if ats == "eightfold":
                            import eightfold_filler
                            # only the form's own "Submit application" button, never another submit-type control
                            self._attempt_live_submit(page, report, submit_locator=eightfold_filler.submit_button(page))
                        elif ats == "oracle":
                            import oracle_filler
                            self._attempt_live_submit(page, report, submit_locator=oracle_filler.submit_button(page))
                        else:
                            self._attempt_live_submit(page, report)

                # Visual verification highlight & full-page screenshot (ALWAYS captured, even on validation errors)
                if not page.is_closed():
                    safe_comp = re.sub(r"[^a-zA-Z0-9]", "_", company or "company")[:25]
                    safe_title = re.sub(r"[^a-zA-Z0-9]", "_", job_title or "role")[:30]
                    shot_name = f"{ats}_{safe_comp}_{safe_title}_{int(time.time())}.png"
                    shot_path = os.path.join(SCREENSHOTS_DIR, shot_name)

                    if report.get("status") in ("submitted", "already_applied"):
                        report["errors"] = []

                    # If errors were detected or status is validation blocked, diagnose with local vision
                    if (report.get("errors") or report.get("status") in ("validation_blocked", "error")) and report.get("status") not in ("submitted", "already_applied", "closed_or_expired", "custom_auth_wall", "application_limit_reached"):
                        try:
                            from ollama_helper import diagnose_blocking_error_with_vision
                            diagnose_blocking_error_with_vision(page, company, job_title, ats, report, screenshot_path=shot_path)
                        except Exception:
                            pass

                    # Ensure screenshot is saved and recorded in report (bounded timeout so teardown never stalls)
                    if not report.get("screenshot_path") or not os.path.exists(report.get("screenshot_path", "")):
                        try:
                            self._highlight_filled_elements(page)
                            page.screenshot(path=shot_path, full_page=True, timeout=10000)
                            report["screenshot_path"] = shot_path
                        except Exception:
                            try:
                                page.screenshot(path=shot_path, full_page=False, timeout=5000)
                                report["screenshot_path"] = shot_path
                            except Exception:
                                pass

                    if report["status"] == "pending":
                        report["status"] = "staged_ready"

                    # Safety guarantee: if running in a visible Chrome window in live submit mode and not yet confirmed submitted,
                    # NEVER close the window automatically—keep it open so the user can see/complete it! (Except when skipping a required cover letter, closed/404 job, already_applied, rate_limited, lost_link_redirect, or custom_auth_wall)
                    if not self.headless and not self.dry_run and report.get("status") not in ("submitted", "already_applied", "rate_limited", "skipped_cover_letter_required", "closed_or_expired", "lost_link_redirect", "custom_auth_wall") and not page.is_closed():
                        _wait_left = int(report.pop("_human_wait_left", 600))
                        if _wait_left > 0:
                            self._wait_for_human_or_confirmation(page, report, max_wait_sec=_wait_left)

            except Exception as e:
                report["status"] = "error"
                report["errors"].append(str(e))
                if not page.is_closed():
                    try:
                        safe_comp = re.sub(r"[^a-zA-Z0-9]", "_", company or "company")[:25]
                        safe_title = re.sub(r"[^a-zA-Z0-9]", "_", job_title or "role")[:30]
                        err_shot_name = f"{ats}_{safe_comp}_{safe_title}_{int(time.time())}_err.png"
                        err_shot_path = os.path.join(SCREENSHOTS_DIR, err_shot_name)
                        from ollama_helper import diagnose_blocking_error_with_vision
                        diagnose_blocking_error_with_vision(page, company, job_title, ats, report, screenshot_path=err_shot_path)
                        if not report.get("screenshot_path"):
                            page.screenshot(path=err_shot_path, full_page=True)
                            report["screenshot_path"] = err_shot_path
                    except Exception:
                        pass
                if not self.headless and not page.is_closed():
                    self._wait_for_human_or_confirmation(page, report, max_wait_sec=600)
            finally:
                # Deterministic native Playwright teardown: dismiss/bypass beforeunload dialogs and close all tabs, context, and fallback browser cleanly.
                if context is not None:
                    for pg in list(getattr(context, "pages", []) or []):
                        try:
                            if not pg.is_closed():
                                pg.close(run_before_unload=False)
                        except Exception:
                            pass
                    try:
                        context.close()
                    except Exception:
                        pass
                if fallback_browser is not None:
                    try:
                        fallback_browser.close()
                    except Exception:
                        pass

        report["duration_sec"] = round(time.time() - start_ts, 2)
        try:
            annotate_answer_sources(report, getattr(self.qe, "answer_log", []))
        except Exception:
            pass
        self._append_run_history(report)
        if report.get("status") == "submitted":
            try:
                import threading
                from email_code_fetcher import organize_ats_inbox_soon
                threading.Thread(target=organize_ats_inbox_soon, daemon=True).start()
            except Exception:
                pass
        return report

    @staticmethod
    def _simulate_human_reading(page: Page) -> None:
        """
        Generates authentic human mouse trajectories (multi-step curved mousemove events)
        and natural wheel scrolling so invisible reCAPTCHA v3 / behavioral telemetry
        scores the session as a high-trust human reader.
        """
        try:
            for _ in range(3):
                tx = random.randint(240, 880)
                ty = random.randint(180, 680)
                page.mouse.move(tx, ty, steps=random.randint(16, 28))
                page.wait_for_timeout(random.randint(180, 360))
            page.mouse.wheel(0, random.randint(260, 460))
            page.wait_for_timeout(random.randint(600, 1100))
            page.mouse.move(random.randint(320, 740), random.randint(240, 560), steps=random.randint(14, 24))
            page.mouse.wheel(0, -random.randint(180, 320))
            page.wait_for_timeout(random.randint(400, 700))
        except Exception:
            pass

    @staticmethod
    def _human_type(page: Page, loc: Any, text: str) -> None:
        """
        Moves the mouse smoothly over 12-22 steps to the target input, clicks, and types
        short fields keystroke-by-keystroke with natural executive human cadence (45-95ms per key, ~90 WPM).
        """
        try:
            box = loc.bounding_box(timeout=1500)
            if box:
                mx = box["x"] + box["width"] * random.uniform(0.25, 0.65)
                my = box["y"] + box["height"] * random.uniform(0.3, 0.7)
                page.mouse.move(mx, my, steps=random.randint(12, 20))
        except Exception:
            pass
        loc.click(timeout=3000)
        loc.fill("", timeout=2000)
        if len(text) <= 85:
            loc.press_sequentially(text, delay=random.randint(45, 95))
        else:
            page.wait_for_timeout(random.randint(450, 850))
            try:
                page.keyboard.insert_text(text)
            except Exception:
                loc.fill(text, timeout=3000)
        page.wait_for_timeout(random.randint(260, 520))

    @staticmethod
    def _human_upload_file(page: Page, file_input_loc: Any, file_path: str) -> None:
        """
        Simulates a natural macOS Finder file-picker interaction before attaching a file:
        1. Moves mouse over the visible upload zone / button near the file input.
        2. Dispatches window blur (simulating native OS file dialog opening).
        3. Pauses 850-1450ms (human selecting file in Finder).
        4. Attaches file via set_input_files and restores window focus.
        """
        try:
            attach_btn = page.locator("button:has-text('Attach'), label[for='resume'], [data-testid*='upload'], .resume-upload, input[type='file']").first
            if attach_btn.count() > 0:
                box = attach_btn.bounding_box(timeout=1000)
                if box:
                    page.mouse.move(
                        box["x"] + box["width"] * random.uniform(0.3, 0.7),
                        box["y"] + box["height"] * random.uniform(0.3, 0.7),
                        steps=random.randint(10, 18)
                    )
                    page.wait_for_timeout(random.randint(120, 240))
            page.evaluate("() => { window.dispatchEvent(new Event('blur')); document.dispatchEvent(new Event('visibilitychange')); }")
            page.wait_for_timeout(random.randint(850, 1450))
        except Exception:
            pass
        file_input_loc.set_input_files(file_path)
        try:
            page.evaluate("() => { window.dispatchEvent(new Event('focus')); }")
        except Exception:
            pass
        page.wait_for_timeout(random.randint(650, 950))

    @staticmethod
    def _is_already_submitted_in_db_or_logs(url: str, company: str, job_title: str) -> bool:
        """
        Delegates to database.is_already_applied() (Req-ID-aware across ledger + SQLite, which
        includes run_history.json via the ledger sync) so we never re-submit an already-applied role
        OR falsely block a distinct requisition with the same title.
        """
        import sys
        parent_dir = os.path.dirname(BASE_DIR)
        if parent_dir not in sys.path:
            sys.path.insert(0, parent_dir)
        try:
            import database as _db_mod
            res = _db_mod.is_already_applied(company=company, title=job_title, url=url)
            if res.get("applied"):
                return True
            # run_history.json is already folded into the ledger by sync_persistent_applied_ledger()
            # (startup, every scan, every mark-applied), so is_already_applied() covers it.
        except Exception:
            pass
        return False

    @staticmethod
    def _is_dead_or_closed_page(page: Page, http_status: int = 200) -> bool:
        """
        Detects 404 Not Found, 502/503/504 Bad Gateway, or closed/expired job postings.
        """
        if http_status in (404, 410, 500, 502, 503, 504):
            return True
        try:
            has_form = page.locator(
                "input#first_name, input[name='first_name'], input[name='name'], "
                "input#_systemfield_name, .ashby-application-form-field-entry, "
                "input#first-name-input, input[type='file'], [data-automation-id='applyManually']"
            ).count() > 0
            if has_form:
                return False
            title_low = (page.title() or "").lower()
            body_low = (page.locator("body").inner_text() or "").lower()[:2800]
            dead_phrases = (
                "404 not found",
                "page not found",
                "bad gateway",
                "502 bad gateway",
                "503 service temporarily unavailable",
                "504 gateway time-out",
                "nothing can be found",
                "the page you are looking for doesn't exist",
                "the page you were looking for doesn't exist",
                "job you are looking for is no longer open",
                "this job is no longer available",
                "this position has been filled",
                "no longer accepting applications",
                "posting is closed",
                "job not found",
                "sorry, we couldn't find that page",
                "requested url was not found",
            )
            if any(p in title_low or p in body_low for p in dead_phrases):
                return True
        except Exception:
            pass
        return False

    def _goto_with_dead_page_retry(self, page: Page, url: str, wait_ms: int = 2500) -> bool:
        """
        Navigates to `url`, checks if the page is 404 / Bad Gateway / closed, retries ONCE after 2.5s if so,
        and returns True if the page is still dead/closed after the retry.
        """
        for attempt in range(2):
            http_status = 200
            try:
                resp = page.goto(url, wait_until="domcontentloaded", timeout=25000)
                if resp:
                    http_status = resp.status
            except Exception:
                if attempt == 0:
                    page.wait_for_timeout(2500)
                    continue
                return True
            page.wait_for_timeout(wait_ms)
            if not self._is_dead_or_closed_page(page, http_status):
                return False
            if attempt == 0:
                page.wait_for_timeout(2500)
        return True

    def _fill_greenhouse(
        self,
        page: Page,
        url: str,
        gh_slug: Optional[str],
        gh_id: Optional[str],
        gh_schema: Dict[str, Dict[str, Any]],
        company: str,
        job_title: str,
        resume_path: str,
        report: Dict[str, Any]
    ) -> None:
        is_dead = self._goto_with_dead_page_retry(page, url, wait_ms=2200)
        self._simulate_human_reading(page)

        # If corporate portal redirected away from greenhouse.io and lost #first_name, check embedded iframe or universal embed URL
        has_first_name = page.locator("input#first_name, input[name='first_name']").count() > 0
        if not has_first_name:
            gh_iframe = page.locator("iframe#grnhse_iframe, iframe[src*='greenhouse.io/embed/job_app']").first
            if gh_iframe.count() > 0:
                iframe_src = gh_iframe.get_attribute("src") or ""
                if iframe_src.startswith("http"):
                    is_dead = self._goto_with_dead_page_retry(page, iframe_src, wait_ms=2500)
                    has_first_name = page.locator("input#first_name, input[name='first_name']").count() > 0
        if not has_first_name and gh_slug and gh_id:
            embed_url = f"https://job-boards.greenhouse.io/embed/job_app?for={gh_slug}&token={gh_id}"
            is_dead = self._goto_with_dead_page_retry(page, embed_url, wait_ms=2500)
            has_first_name = page.locator("input#first_name, input[name='first_name']").count() > 0

        report["final_url"] = page.url
        if is_dead and not has_first_name:
            report["status"] = "closed_or_expired"
            report["errors"].append("Greenhouse job posting returned 404/Bad Gateway or is closed (retried once).")
            return

        # 1. Upload Resume PDF first (with realistic OS file-picker blur/focus & mouse travel)
        resume_input = page.locator("input#resume[type='file'], input[type='file']").first
        if resume_input.count() > 0:
            self._human_upload_file(page, resume_input, resume_path)
            report["fields_filled"].append({
                "field": "resume",
                "label": "Resume/CV",
                "value": os.path.basename(resume_path),
                "type": "file"
            })

        # Check if Greenhouse schema requires a Cover Letter file upload
        if (gh_schema.get("cover_letter") or {}).get("required"):
            report["status"] = "skipped_cover_letter_required"
            report.setdefault("warnings", []).append("Skipped: Required Cover Letter file on Greenhouse")
            return

        # 2. Extract all visible inputs, textareas, selects, comboboxes
        dom_fields = page.evaluate("""() => {
            const els = Array.from(document.querySelectorAll('input, textarea, select'));
            return els.map(el => {
                if (el.type === 'hidden' || el.type === 'file' || el.type === 'submit') return null;
                if (el.id === 'iti-0__search-input' || el.name === 'g-recaptcha-response' || el.id.startsWith('g-recaptcha')) return null;
                if (!el.id && !el.name && el.getAttribute('role') !== 'combobox') return null;

                let label = el.getAttribute('aria-label') || '';
                if (!label && el.id) {
                    const lbl = Array.from(document.querySelectorAll('label')).find(l => l.getAttribute('for') === el.id);
                    if (lbl) label = lbl.innerText.trim();
                }
                if (!label) {
                    const container = el.closest('.field, .select__control, [class*="field"], [class*="input-wrapper"]');
                    if (container) {
                        const lbl = container.querySelector('label, .label, [class*="label"]');
                        if (lbl) label = lbl.innerText.trim();
                    }
                }
                let sectionContext = '';
                const empAnc = el.closest('#employment_section, [id*="employment" i], [class*="employment" i], [id*="work-experience" i], [class*="work-experience" i], [data-section*="employment" i]');
                const eduAnc = el.closest('#education_section, [id*="education" i], [class*="education" i], [data-section*="education" i]');
                if (empAnc) sectionContext = 'employment';
                else if (eduAnc) sectionContext = 'education';
                else {
                    const sec = el.closest('fieldset, section, [class*="section" i], [class*="group" i]');
                    if (sec) {
                        const h = sec.querySelector('h1, h2, h3, h4, legend, [class*="heading" i], [class*="title" i]');
                        const hTxt = (h ? h.innerText : '').toLowerCase();
                        if (hTxt.includes('employment') || hTxt.includes('work experience') || hTxt.includes('professional experience')) sectionContext = 'employment';
                        else if (hTxt.includes('education') || hTxt.includes('academic')) sectionContext = 'education';
                    }
                }
                return {
                    tag: el.tagName.toLowerCase(),
                    type: el.getAttribute('type') || '',
                    id: el.id || '',
                    name: el.getAttribute('name') || '',
                    role: el.getAttribute('role') || '',
                    required: el.required || el.getAttribute('aria-required') === 'true' || label.includes('*'),
                    label: label.replace(/\\s+/g, ' ').trim(),
                    sectionContext: sectionContext
                };
            }).filter(Boolean);
        }""")

        active_gh_section = ("", 0)
        for f in dom_fields:
            fid = f["id"]
            fname = f["name"] or fid
            if not fid and not fname:
                continue
            schema_info = gh_schema.get(fid) or gh_schema.get(fname) or {}
            raw_label = schema_info.get("label") or f["label"] or fid
            desc_clean = re.sub(r"<[^>]+>", " ", schema_info.get("description") or "").strip()
            required = bool(schema_info.get("required") or f["required"])
            options = schema_info.get("options") or []
            is_combobox = f["tag"] != "select" and (
                f["role"] == "combobox"
                or "select" in (f["id"] or "").lower()
                or "select" in (f.get("className") or "").lower()
                or (
                    schema_info.get("type") in ("multi_value_single_select", "multi_value_multi_select") and f["type"] != "checkbox"
                )
            )

            # Scope Greenhouse Employment vs. Education repeaters by DOM container + repeater index
            f_low_id = (fid or fname or "").lower()
            raw_low = raw_label.strip().lower()
            idx_m = re.search(r"(?:--|[-_\[\]])(\d+)\b", f_low_id)
            f_rep_idx = int(idx_m.group(1)) if idx_m else None
            sec_ctx = f.get("sectionContext") or ""
            if f_low_id.startswith(("company-name", "company_name", "employer", "title-", "current-role", "start-date-", "end-date-")) or raw_low in ("company name", "company name*", "employer", "employer*"):
                sec_ctx = "employment"
                active_gh_section = ("employment", f_rep_idx if f_rep_idx is not None else 0)
            elif f_low_id.startswith(("school", "degree", "discipline", "start-month--", "end-month--", "start-year--", "end-year--")) or raw_low in ("school", "school*", "degree", "degree*", "discipline", "discipline*"):
                sec_ctx = "education"
                active_gh_section = ("education", f_rep_idx if f_rep_idx is not None else 0)
            elif not sec_ctx and raw_low in ("start date month", "start date month*", "start date year", "start date year*", "end date month", "end date month*", "end date year", "end date year*"):
                sec_ctx = active_gh_section[0]
                if f_rep_idx is None:
                    f_rep_idx = active_gh_section[1]

            prev_filled = report["fields_filled"][-1] if report["fields_filled"] else None
            scoped_fname = fname
            if raw_low in ("title", "title*") and sec_ctx != "employment" and active_gh_section[0] != "employment" and not f_low_id.startswith("title"):
                if is_combobox or f["tag"] == "select" or (prev_filled and prev_filled.get("field") in ("first_name", "last_name")):
                    scoped_fname = f"name_prefix__{fname}"
            elif sec_ctx in ("employment", "education"):
                use_idx = f_rep_idx if f_rep_idx is not None else active_gh_section[1]
                scoped_fname = f"{sec_ctx}__{use_idx}__{fname}"

            # Propagate parent question context for "If yes, please explain..." follow-ups
            is_followup = raw_low.startswith(("if yes", "if so", "please explain", "please describe", "please elaborate"))
            effective_label = raw_label
            if is_followup and prev_filled:
                prev_lbl_low = str(prev_filled.get("label") or "").strip().lower()
                prev_val = str(prev_filled.get("value") or "").strip().lower()
                is_basic_contact_prev = prev_lbl_low in (
                    "first name", "last name", "full name", "email", "phone", "resume/cv",
                    "linkedin profile", "website", "personal website", "github", "portfolio",
                )
                if prev_val.startswith("no") and raw_low.startswith(("if yes", "if so")):
                    if not required:
                        report["fields_skipped"].append({"field": fid or fname, "label": raw_label, "required": required})
                        continue
                    effective_label = f"{raw_label} (Not applicable)"
                elif not is_basic_contact_prev:
                    effective_label = f"{prev_filled.get('label', '')} — {raw_label}"

            answer = self.qe.answer_question(
                label=effective_label,
                field_type="select" if is_combobox else (f["type"] or f["tag"]),
                options=options,
                company=company,
                job_title=job_title,
                required=required,
                field_name=scoped_fname,
                description=desc_clean
            )

            if answer == "__SKIP_REQUIRED_COVER_LETTER__":
                report["status"] = "skipped_cover_letter_required"
                report.setdefault("warnings", []).append(f"Skipped: Required Cover Letter ({raw_label})")
                return

            if answer is None or answer == "":
                report["fields_skipped"].append({"field": fid or fname, "label": raw_label, "required": required})
                continue

            selector = f"[id=\"{fid}\"]" if fid else f"[name=\"{fname}\"]"

            if is_combobox:
                answer_is_guess = getattr(self.qe, "_last_answer_source", "") in GUESS_SOURCES
                ok, chosen, seen_opts = self.healer.fill_react_combobox(
                    page=page,
                    selector=selector,
                    target_text=answer,
                    ats="greenhouse",
                    company=company,
                    field_label=raw_label,
                    target_is_guess=answer_is_guess,
                )
                if ok:
                    report["fields_filled"].append({
                        "field": fid or fname,
                        "label": raw_label,
                        "value": chosen,
                        "type": "combobox"
                    })
                    self.qe.record_learned_answer(
                        raw_label, chosen, company, "combobox",
                        is_fallback=(answer_is_guess or getattr(self.healer, "last_pick_was_guess", False)),
                        job_title=job_title,
                    )

                    # Dynamic Greenhouse EEO cascade: selecting Hispanic/Latino = 'No' dynamically mounts #race!
                    if fid == "hispanic_ethnicity" or "hispanic" in raw_label.lower():
                        page.wait_for_timeout(450)
                        if page.locator("[id=\"race\"]").count() > 0:
                            r_ok, r_chosen, _ = self.healer.fill_react_combobox(
                                page=page,
                                selector="[id=\"race\"]",
                                target_text=self.qe.profile["eeo_demographics"]["race"],
                                ats="greenhouse",
                                company=company,
                                field_label="Please identify your race"
                            )
                            if r_ok:
                                report["fields_filled"].append({
                                    "field": "race",
                                    "label": "Please identify your race",
                                    "value": r_chosen,
                                    "type": "combobox"
                                })
                else:
                    report["errors"].append(f"Combobox failed for '{raw_label}': {chosen}")
            elif f["tag"] == "select":
                try:
                    sel_loc = page.locator(selector).first
                    dom_opts = page.evaluate("""(sel) => {
                        const el = document.querySelector(sel);
                        if (!el || !el.options) return [];
                        return Array.from(el.options)
                            .map(o => (o.text || '').trim())
                            .filter(t => t && !['select', 'select...', 'select one', 'select an option', '--', 'choose one'].includes(t.toLowerCase()));
                    }""", selector)
                    target_opt = answer
                    if dom_opts:
                        re_ans = self.qe.answer_question(
                            label=effective_label,
                            field_type="select",
                            options=dom_opts,
                            company=company,
                            job_title=job_title,
                            required=required,
                            field_name=fname,
                            description=desc_clean,
                        )
                        cand_ans = re_ans or answer
                        matched_s = cand_ans if cand_ans in dom_opts else self.qe.match_option(cand_ans, dom_opts)
                        if not matched_s or matched_s not in dom_opts:
                            b_idx = self.healer._pick_best_option_index(dom_opts, cand_ans)
                            if b_idx is not None and 0 <= b_idx < len(dom_opts):
                                matched_s = dom_opts[b_idx]
                        if matched_s and matched_s in dom_opts:
                            target_opt = matched_s
                    sel_loc.select_option(label=target_opt, timeout=3000)
                    report["fields_filled"].append({"field": fid or fname, "label": raw_label, "value": target_opt, "type": "select"})
                    self.qe.record_learned_answer(raw_label, target_opt, company, "select", is_fallback=(getattr(self.qe, "_last_answer_source", "") == "ollama_fallback"), job_title=job_title)
                except Exception as e:
                    report["errors"].append(f"Select failed for '{raw_label}': {e}")
            elif f["type"] == "checkbox":
                cb_opt_txt = (f["label"] or "").strip().lower()
                ans_low = str(answer).strip().lower()
                if len(ans_low) <= 4:
                    cb_match = (cb_opt_txt == ans_low) or bool(re.search(rf"\b{re.escape(ans_low)}\b", cb_opt_txt))
                else:
                    cb_match = (cb_opt_txt == ans_low) or (ans_low in cb_opt_txt)
                should_check = (
                    (not options and ans_low in ("yes", "true", "checked", "i agree", "1"))
                    or (bool(cb_opt_txt) and cb_match)
                )
                if should_check:
                    try:
                        lbl_loc = page.locator(f"label[for=\"{fid}\"]").first if fid else None
                        if lbl_loc and lbl_loc.count() > 0:
                            lbl_loc.scroll_into_view_if_needed(timeout=2000)
                            lbl_loc.click(timeout=2000)
                        else:
                            cb_loc = page.locator(selector).first
                            cb_loc.scroll_into_view_if_needed(timeout=2000)
                            cb_loc.check(force=True, timeout=2000)
                        report["fields_filled"].append({"field": fid or fname, "label": raw_label, "value": f["label"] or "Checked", "type": "checkbox"})
                    except Exception as e:
                        report["errors"].append(f"Checkbox failed for '{raw_label}': {e}")
            else:
                try:
                    loc = page.locator(selector).first
                    loc.scroll_into_view_if_needed(timeout=3000)
                    self._human_type(page, loc, answer)
                    report["fields_filled"].append({"field": fid or fname, "label": raw_label, "value": answer[:120], "type": f["tag"]})
                    self.qe.record_learned_answer(raw_label, answer, company, f["tag"], is_fallback=(getattr(self.qe, "_last_answer_source", "") == "ollama_fallback"), job_title=job_title)
                except Exception:
                    ok = self.healer.force_react_input_value(page, selector, answer, "greenhouse", company, raw_label)
                    if ok:
                        report["fields_filled"].append({"field": fid or fname, "label": raw_label, "value": answer[:120], "type": "forced_input"})
                    else:
                        report["errors"].append(f"Failed to fill input '{raw_label}' ({selector})")

        # Check if invisible or visible recaptcha is present
        if page.locator("[name='g-recaptcha-response'], iframe[src*='recaptcha'], iframe[src*='hcaptcha']").count() > 0:
            report["captcha_detected"] = True

        report["status"] = "staged_ready"

    def _fill_lever(
        self,
        page: Page,
        url: str,
        company: str,
        job_title: str,
        resume_path: str,
        report: Dict[str, Any]
    ) -> None:
        parts = urllib.parse.urlsplit(url)
        clean_path = parts.path.rstrip("/")
        if not clean_path.endswith("/apply"):
            clean_path = clean_path + "/apply"
        apply_url = urllib.parse.urlunsplit((parts.scheme, parts.netloc, clean_path, parts.query, ""))

        if self._goto_with_dead_page_retry(page, apply_url, wait_ms=2500):
            report["final_url"] = page.url
            report["status"] = "closed_or_expired"
            report["errors"].append("Lever job posting returned 404/Bad Gateway or is closed (retried once).")
            return
        self._simulate_human_reading(page)

        # Fallback if page is still on the Lever job overview screen
        if page.locator("input[name='name'], input#resume-upload-input").count() == 0:
            apply_link = page.locator("a.postings-btn[href*='/apply'], a:has-text('Apply for this job')").first
            if apply_link.count() > 0:
                apply_link.click()
                page.wait_for_timeout(2500)

        report["final_url"] = page.url
        if page.locator("input[name='name'], input#resume-upload-input, input[type='file']").count() == 0:
            report["status"] = "closed_or_expired"
            report["errors"].append("Lever job posting is closed or no longer accepting applications.")
            return

        # 1. Upload Resume PDF first (Lever parses resume automatically on upload; wait for 'Analyzing resume...' to finish so it never overwrites our fields!)
        res_input = page.locator("input#resume-upload-input, input[name='resume'][type='file']").first
        if res_input.count() > 0:
            self._human_upload_file(page, res_input, resume_path)
            page.wait_for_timeout(3800)
            report["fields_filled"].append({
                "field": "resume",
                "label": "Resume/CV",
                "value": os.path.basename(resume_path),
                "type": "file"
            })

        # 2. Fill Standard Lever Profile Fields
        portal_email = self.qe.portal_email()
        standard_lever = [
            ("input[name='name']", "Full name", self.qe.profile["identity"]["full_name"]),
            ("input[name='email']", "Email", portal_email),
            ("input[name='phone']", "Phone", self.qe.profile["contact"]["phone"]),
            ("input[name='org']", "Current company", self.qe.profile["current_employment"]["company"]),
            ("input[name='urls[LinkedIn]']", "LinkedIn URL", self.qe.profile["links"]["linkedin"]),
            ("input[name='urls[GitHub]']", "GitHub URL", self.qe.profile["links"]["github"]),
            ("input[name='urls[Portfolio]']", "Portfolio URL", self.qe.profile["links"]["portfolio"]),
        ]
        for sel, lbl, val in standard_lever:
            loc = page.locator(sel).first
            if loc.count() > 0 and loc.is_visible():
                self._human_type(page, loc, val)
                report["fields_filled"].append({"field": sel, "label": lbl, "value": val, "type": "text"})

        # Location input on Lever has autocomplete dropdown
        loc_input = page.locator("input#location-input, input[name='location']").first
        if loc_input.count() > 0 and loc_input.is_visible():
            loc_val = self.qe.profile["contact"]["location_string"]
            self._human_type(page, loc_input, loc_val)
            page.wait_for_timeout(700)
            dropdown_opt = page.locator(".dropdown-results div, .location-results div").first
            if dropdown_opt.count() > 0 and dropdown_opt.is_visible():
                dropdown_opt.click()
            report["fields_filled"].append({"field": "location", "label": "Current location", "value": loc_val, "type": "location"})

        # 3. Custom Question Cards & Demographic Survey (2 passes so selecting 'What is your location?' -> 'United States' unhides US survey cards!)
        filled_lever_names = set()
        for _lever_pass in range(2):
            cards = page.evaluate("""() => {
                return Array.from(document.querySelectorAll('.application-question, .demographic-surveys')).filter(q => q.offsetParent !== null).map((q, idx) => {
                    const qText = (q.querySelector('.text, label')?.innerText || '').replace(/\\s+/g, ' ').trim();
                    const radios = Array.from(q.querySelectorAll('input[type="radio"]')).filter(r => (r.closest('.application-question') || q).offsetParent !== null).map(r => ({
                        name: r.name,
                        value: r.value,
                        label: (r.closest('label')?.innerText || r.value || '').trim()
                    }));
                    const checkboxes = Array.from(q.querySelectorAll('input[type="checkbox"]')).filter(c => (c.closest('.application-question') || q).offsetParent !== null).map(c => ({
                        name: c.name,
                        value: c.value,
                        label: (c.closest('label')?.innerText || c.value || '').trim()
                    }));
                    const selects = Array.from(q.querySelectorAll('select')).filter(s => s.offsetParent !== null).map(s => {
                        const sLbl = (s.closest('.application-question')?.querySelector('.text')?.innerText || s.closest('label')?.innerText || qText || s.name || '').replace(/\\s+/g, ' ').trim();
                        return {
                            name: s.name,
                            selectLabel: sLbl,
                            options: Array.from(s.options).map(o => o.text.trim()).filter(t => t && !t.toLowerCase().startsWith('select'))
                        };
                    });
                    const texts = Array.from(q.querySelectorAll('input[type="text"], textarea')).filter(t => t.offsetParent !== null).map(t => ({
                        name: t.name,
                        tag: t.tagName.toLowerCase()
                    }));
                    return { idx, qText, radios, checkboxes, selects, texts };
                });
            }""")

            newly_selected_dropdown = False
            for c in cards:
                q_text = c["qText"]
                # Handle selects FIRST (so Demographic Survey 'What is your location?' reveals the country-specific radio questions)
                for s in c["selects"]:
                    s_name = s["name"]
                    if not s_name or s_name in filled_lever_names:
                        continue
                    s_opts = s["options"]
                    s_lbl = s.get("selectLabel") or q_text or s_name
                    ans = self.qe.answer_question(s_lbl, "select", s_opts, company, job_title, required=False, field_name=s_name)
                    if ans and s_opts:
                        matched_opt = ans if ans in s_opts else self.qe.match_option(ans, s_opts)
                        if not matched_opt or matched_opt not in s_opts:
                            b_idx = self.healer._pick_best_option_index(s_opts, ans)
                            if b_idx is not None and 0 <= b_idx < len(s_opts):
                                matched_opt = s_opts[b_idx]
                            else:
                                try:
                                    from ollama_helper import ask_ollama_question_fallback
                                    ol_c = ask_ollama_question_fallback(s_lbl, "select", s_opts, company, job_title)
                                    if ol_c and ol_c in s_opts:
                                        matched_opt = ol_c
                                except Exception:
                                    pass
                        if not matched_opt or matched_opt not in s_opts:
                            report.setdefault("fields_skipped", []).append({"field": s_name, "label": s_lbl, "required": True, "reason": "no confident option"})
                            continue
                        try:
                            page.locator(f"select[name='{s_name}']").first.select_option(label=matched_opt, timeout=2000)
                            filled_lever_names.add(s_name)
                            newly_selected_dropdown = True
                            report["fields_filled"].append({"field": s_name, "label": s_lbl[:80], "value": matched_opt, "type": "select"})
                            page.wait_for_timeout(450)
                        except Exception as e:
                            report["errors"].append(f"Lever select {s_name} error: {e}")

                # Handle radio groups inside visible card
                if c["radios"]:
                    r_name = c["radios"][0]["name"]
                    if r_name and r_name not in filled_lever_names:
                        opts = [r["label"] or r["value"] for r in c["radios"]]
                        ans = self.qe.answer_question(q_text, "radio", opts, company, job_title, required=True, field_name=r_name)
                        if ans:
                            matched_r = self.qe.match_option(ans, opts) or ans
                            clicked = page.evaluate("""({rName, target}) => {
                                const radios = Array.from(document.querySelectorAll(`input[type="radio"][name="${CSS.escape(rName)}"]`)).filter(r => (r.closest('.application-question') || r).offsetParent !== null);
                                const tLow = (target || '').trim().toLowerCase();
                                const match = radios.find(r => r.value.toLowerCase() === tLow || (r.closest('label')?.innerText || '').trim().toLowerCase() === tLow || (tLow.length >= 3 && (r.closest('label')?.innerText || '').trim().toLowerCase().includes(tLow)));
                                if (match) {
                                    match.click();
                                    return true;
                                }
                                return false;
                            }""", {"rName": r_name, "target": matched_r})
                            if clicked:
                                filled_lever_names.add(r_name)
                                report["fields_filled"].append({"field": r_name, "label": q_text[:80], "value": matched_r, "type": "radio"})

                # Handle checkboxes inside visible card (supports both single consent checkboxes and multi-option groups like Pronouns)
                if c["checkboxes"]:
                    cb_name = c["checkboxes"][0]["name"]
                    if cb_name and cb_name not in filled_lever_names:
                        if len(c["checkboxes"]) > 1:
                            opts = [cb["label"] or cb["value"] for cb in c["checkboxes"]]
                            ans = self.qe.answer_question(q_text or cb_name, "checkbox", opts, company, job_title, required=False, field_name=cb_name)
                            if ans:
                                clicked = page.evaluate("""({cName, target}) => {
                                    const cbs = Array.from(document.querySelectorAll(`input[type="checkbox"][name="${CSS.escape(cName)}"]`));
                                    const match = cbs.find(el => (el.closest('label')?.innerText || el.value || '').trim().toLowerCase() === target.toLowerCase());
                                    if (match && !match.checked) {
                                        match.click();
                                        return true;
                                    }
                                    return false;
                                }""", {"cName": cb_name, "target": ans})
                                if clicked:
                                    filled_lever_names.add(cb_name)
                                    report["fields_filled"].append({"field": cb_name, "label": (q_text or cb_name)[:80], "value": ans, "type": "checkbox_group"})
                        else:
                            cb = c["checkboxes"][0]
                            cb_lbl = q_text or cb["label"]
                            ans = self.qe.answer_question(cb_lbl, "checkbox", [cb["label"]], company, job_title, required=True, field_name=cb_name)
                            if ans:
                                page.evaluate("""(cName) => {
                                    const el = document.querySelector(`input[type="checkbox"][name="${CSS.escape(cName)}"]`);
                                    if (el && !el.checked) el.click();
                                }""", cb_name)
                                filled_lever_names.add(cb_name)
                                report["fields_filled"].append({"field": cb_name, "label": cb_lbl[:80], "value": "Checked", "type": "checkbox"})

                # Handle custom text/textarea inside custom card (propagating parent question for 'If yes, please explain...' follow-ups!)
                if q_text and c["texts"]:
                    prev_filled = report["fields_filled"][-1] if report["fields_filled"] else None
                    q_low = q_text.strip().lower()
                    is_followup = q_low.startswith(("if yes", "if so", "please explain", "please describe", "please elaborate"))
                    effective_q = q_text
                    if is_followup and prev_filled:
                        prev_val = str(prev_filled.get("value") or "").strip().lower()
                        if prev_val.startswith("no") and q_low.startswith(("if yes", "if so")):
                            continue
                        effective_q = f"{prev_filled.get('label', '')} — {q_text}"
                    for t in c["texts"]:
                        t_name = t["name"]
                        if not t_name or t_name in filled_lever_names or t_name in ("name", "email", "phone", "org", "location") or t_name.startswith("urls["):
                            continue
                        ans = self.qe.answer_question(effective_q, t["tag"], [], company, job_title, required=True, field_name=t_name)
                        if ans:
                            loc = page.locator(f"[name='{t_name}']").first
                            if loc.count() > 0:
                                self._human_type(page, loc, ans)
                                filled_lever_names.add(t_name)
                                report["fields_filled"].append({"field": t_name, "label": effective_q[:80], "value": ans[:100], "type": t["tag"]})

            if not newly_selected_dropdown:
                break

        # 4. Fill Lever 'Additional information' (textarea[name='comments']) with relocation & executive summary
        try:
            comm_loc = page.locator("textarea[name='comments'], textarea#additional-information").first
            if comm_loc.count() > 0 and comm_loc.is_visible():
                comm_ans = self.qe.answer_question("Additional information", "textarea", [], company, job_title, required=False, field_name="comments")
                if comm_ans:
                    self._human_type(page, comm_loc, comm_ans)
                    report["fields_filled"].append({"field": "comments", "label": "Additional information", "value": comm_ans[:100], "type": "textarea"})
        except Exception:
            pass

        # 5. Post-parse verification guard: ensure Lever's async resume parser didn't wipe Location or strip 'https://' from LinkedIn URL
        try:
            li_loc = page.locator("input[name='urls[LinkedIn]']").first
            if li_loc.count() > 0 and li_loc.is_visible():
                cur_li = (li_loc.input_value() or "").strip()
                if not cur_li.startswith("http"):
                    self._human_type(page, li_loc, self.qe.profile["links"]["linkedin"])
            loc_verify = page.locator("input#location-input, input[name='location']").first
            if loc_verify.count() > 0 and loc_verify.is_visible():
                cur_loc_val = (loc_verify.input_value() or "").strip()
                if not cur_loc_val:
                    loc_val = self.qe.profile["contact"]["location_string"]
                    self._human_type(page, loc_verify, loc_val)
                    page.wait_for_timeout(1000)
                    dropdown_opt = page.locator(".dropdown-results div, .location-results div").first
                    if dropdown_opt.count() > 0 and dropdown_opt.is_visible():
                        dropdown_opt.click()
                        page.wait_for_timeout(300)
        except Exception:
            pass

        if page.locator("#hcaptchaSubmitBtn, iframe[src*='hcaptcha'], iframe[src*='recaptcha']").count() > 0:
            report["captcha_detected"] = True

        report["status"] = "staged_ready"

    def _fill_ashby(
        self,
        page: Page,
        url: str,
        company: str,
        job_title: str,
        resume_path: str,
        report: Dict[str, Any]
    ) -> None:
        parts = urllib.parse.urlsplit(url)
        clean_path = parts.path.rstrip("/")
        if not clean_path.endswith("/application"):
            clean_path = clean_path + "/application"
        app_url = urllib.parse.urlunsplit((parts.scheme, parts.netloc, clean_path, parts.query, ""))

        if self._goto_with_dead_page_retry(page, app_url, wait_ms=3000):
            report["final_url"] = page.url
            report["status"] = "closed_or_expired"
            report["errors"].append("Ashby job posting returned 404/Bad Gateway or is closed (retried once).")
            return

        # Fallback if page is still on Ashby Overview tab
        if page.locator("input#_systemfield_name, .ashby-application-form-field-entry").count() == 0:
            app_tab = page.locator("a:has-text('Application'), button:has-text('Application'), a:has-text('Apply')").first
            if app_tab.count() > 0:
                app_tab.click()
                page.wait_for_timeout(2500)

        report["final_url"] = page.url

        if page.locator("input#_systemfield_name, .ashby-application-form-field-entry, input[type='file']").count() == 0:
            report["status"] = "closed_or_expired"
            report["errors"].append("Ashby job posting is closed or no longer accepting applications.")
            return

        # 1. Upload Resume PDF specifically to #_systemfield_resume (NOT the top autofill dropzone)
        res_input = page.locator("input#_systemfield_resume[type='file']").first
        if res_input.count() > 0:
            self._human_upload_file(page, res_input, resume_path)
            page.wait_for_timeout(1000)
            report["fields_filled"].append({
                "field": "_systemfield_resume",
                "label": "Resume",
                "value": os.path.basename(resume_path),
                "type": "file"
            })

        # 2. Iterate through all Ashby field containers (.ashby-application-form-field-entry and fieldsets)
        entries = page.evaluate("""() => {
            const containers = Array.from(document.querySelectorAll('.ashby-application-form-field-entry, fieldset'));
            return containers.map((c, idx) => {
                c.setAttribute('data-agy-entry-idx', String(idx));
                const lblEl = c.querySelector('label, legend');
                const label = (lblEl?.innerText || '').replace(/\\s+/g, ' ').trim();
                const isOpt = label.toLowerCase().includes('(optional)') || label.toLowerCase().startsWith('optional');
                const req = !isOpt && Boolean(
                    lblEl?.className?.includes('required') ||
                    c.innerHTML.includes('required') ||
                    c.querySelector('[required], [aria-required="true"]') ||
                    label.includes('*') ||
                    c.classList.contains('ashby-application-form-field-entry')
                );
                const buttons = Array.from(c.querySelectorAll('button')).map(b => (b.innerText || '').trim()).filter(Boolean);
                const inputs = Array.from(c.querySelectorAll('input, textarea, select')).map(i => ({
                    tag: i.tagName.toLowerCase(),
                    type: i.type || '',
                    id: i.id || '',
                    name: i.name || '',
                    role: i.getAttribute('role') || '',
                    placeholder: i.placeholder || '',
                    radioLabel: (i.closest('label')?.innerText || '').replace(/\\s+/g, ' ').trim()
                }));
                return { idx, label, req, buttons, inputs };
            });
        }""")

        for entry in entries:
            idx = entry["idx"]
            label = entry["label"]
            is_req = bool(entry.get("req", True))
            buttons = entry["buttons"]
            inputs = entry["inputs"]
            container_sel = f"[data-agy-entry-idx='{idx}']"

            if not label and not inputs:
                continue

            # Skip resume upload field (already uploaded)
            if any(i["id"] == "_systemfield_resume" or i["type"] == "file" for i in inputs):
                continue

            # Case A: Ashby Yes/No Button Pair
            if "Yes" in buttons and "No" in buttons:
                ans = self.qe.answer_question(label, "radio", ["Yes", "No"], company, job_title, required=is_req)
                if ans in ("Yes", "No"):
                    btn_loc = page.locator(f"{container_sel} button", has_text=re.compile(f"^{ans}$", re.I)).first
                    if btn_loc.count() > 0:
                        btn_loc.scroll_into_view_if_needed(timeout=2000)
                        btn_loc.click()
                        report["fields_filled"].append({"field": f"ashby_yesno_{idx}", "label": label[:80], "value": ans, "type": "button_pair"})
                continue

            # Case B: Combobox (e.g. Location / State / Country autocomplete)
            combo_inputs = [i for i in inputs if i["role"] == "combobox" or "start typing" in i["placeholder"].lower()]
            if combo_inputs:
                ans = self.qe.answer_question(label, "combobox", [], company, job_title, required=is_req)
                if ans == "__NEEDS_LIVE_OPTIONS__":
                    ans = "Austin, Texas" if any(k in label.lower() for k in ("location", "city", "office", "where")) else "Yes"
                if ans:
                    c_loc = page.locator(f"{container_sel} input").first
                    c_loc.scroll_into_view_if_needed(timeout=2000)
                    c_loc.click()
                    if "austin" in ans.lower() or "tx" in ans.lower() or "texas" in ans.lower():
                        candidates = ["Austin, Texas", "Texas", "United States", "Austin, TX", "Remote"]
                    else:
                        candidates = [ans]
                    picked_combo = False
                    for cand in candidates:
                        c_loc.fill("")
                        c_loc.press_sequentially(cand, delay=random.randint(40, 75))
                        page.wait_for_timeout(850)
                        opt_loc = page.locator("[role='option']:not(.ashby-application-form-input-yesno-option)").first
                        if opt_loc.count() > 0 and opt_loc.is_visible():
                            opt_text = opt_loc.inner_text().strip()
                            opt_loc.click()
                            page.wait_for_timeout(300)
                            report["fields_filled"].append({"field": f"ashby_combo_{idx}", "label": label[:80], "value": opt_text, "type": "combobox"})
                            picked_combo = True
                            break
                    if not picked_combo:
                        c_loc.press("ArrowDown")
                        c_loc.press("Enter")
                        report["fields_filled"].append({"field": f"ashby_combo_{idx}", "label": label[:80], "value": candidates[0], "type": "combobox_key"})
                continue

            # Case C: Standard Text / Email / Tel / Date / Textarea (run BEFORE radios/checkboxes so combined Phone + SMS radio containers fill both!)
            text_inputs = [
                i for i in inputs
                if i["tag"] in ("input", "textarea")
                and i["type"] not in ("file", "checkbox", "radio", "hidden")
                and i["role"] != "combobox"
                and "start typing" not in (i["placeholder"] or "").lower()
            ]
            for ti in text_inputs:
                tid = ti["id"]
                tname = ti["name"] or tid
                prev_filled = report["fields_filled"][-1] if report["fields_filled"] else None
                lbl_low = label.strip().lower()
                is_followup = lbl_low.startswith(("if yes", "if so", "please explain", "please describe", "please elaborate"))
                effective_lbl = label
                if is_followup and prev_filled:
                    prev_val = str(prev_filled.get("value") or "").strip().lower()
                    if prev_val.startswith("no") and lbl_low.startswith(("if yes", "if so")):
                        if not is_req:
                            continue
                        effective_lbl = f"{label} (Not applicable)"
                    else:
                        effective_lbl = f"{prev_filled.get('label', '')} — {label}"
                ans = self.qe.answer_question(effective_lbl, ti["type"] or ti["tag"], [], company, job_title, required=is_req, field_name=tname)
                if ans == "__SKIP_REQUIRED_COVER_LETTER__":
                    report["status"] = "skipped_cover_letter_required"
                    report.setdefault("warnings", []).append(f"Skipped: Required Cover Letter ({label})")
                    return
                if ans:
                    loc = page.locator(f"[id=\"{tid}\"]" if tid else f"{container_sel} {ti['tag']}").first
                    if loc.count() > 0:
                        loc.scroll_into_view_if_needed(timeout=2000)
                        self._human_type(page, loc, ans)
                        if "pick date" in (ti["placeholder"] or "").lower():
                            loc.press("Enter")
                        report["fields_filled"].append({"field": tid or tname, "label": effective_lbl[:80], "value": ans[:100], "type": ti["tag"]})

            # Case D: Radio button group(s) (e.g. Veteran Status, EEO, or SMS/WhatsApp consent under Phone)
            radios = [i for i in inputs if i["type"] == "radio"]
            if radios:
                try:
                    # Extract labels and group by radio name so multi-group containers (smsConsent + whatsAppConsent) fill all groups
                    r_groups = page.evaluate("""(cSel) => {
                        const c = document.querySelector(cSel);
                        if (!c) return {};
                        const rInputs = Array.from(c.querySelectorAll('input[type="radio"]'));
                        const groups = {};
                        rInputs.forEach((r, rIdx) => {
                            const rKey = `${cSel}_r_${rIdx}`;
                            r.setAttribute('data-agy-radio-key', rKey);
                            let lbl = '';
                            if (r.id) {
                                const l = document.querySelector(`label[for="${CSS.escape(r.id)}"]`);
                                if (l) lbl = l.innerText.trim();
                            }
                            if (!lbl && r.closest('label')) lbl = r.closest('label').innerText.trim();
                            if (!lbl && r.parentElement) lbl = r.parentElement.innerText.trim();
                            const gName = r.name || 'default_group';
                            if (!groups[gName]) groups[gName] = [];
                            groups[gName].push({ id: r.id, name: gName, key: rKey, label: lbl });
                        });
                        return groups;
                    }""", container_sel)
                    for g_name, r_opts_map in r_groups.items():
                        opts = [r["label"] for r in r_opts_map if r["label"]]
                        # Only pass g_name/opts as description when label is missing or for SMS/WhatsApp sub-radios under Phone (never pollute Work Auth labels with option text!)
                        is_sub_consent = any(sc in g_name.lower() for sc in ("sms", "whatsapp", "text", "consent"))
                        opts_desc = (f"{g_name} " + " ".join(opts)) if (not label or is_sub_consent) else ""
                        ans = self.qe.answer_question(label, "radio", opts, company, job_title, required=True, field_name=g_name, description=opts_desc)
                        if ans:
                            ans_low = ans.strip().lower()
                            target_radio = next((r for r in r_opts_map if r["label"].strip().lower() == ans_low), None)
                            if not target_radio:
                                matched_opt_str = self.qe.match_option(ans, opts)
                                if matched_opt_str:
                                    target_radio = next((r for r in r_opts_map if r["label"].strip().lower() == matched_opt_str.strip().lower()), None)
                            if not target_radio:
                                b_idx = self.healer._pick_best_option_index(opts, ans)
                                if b_idx is not None and 0 <= b_idx < len(opts):
                                    target_radio = next((r for r in r_opts_map if r["label"].strip() == opts[b_idx].strip()), None)
                            if not target_radio:
                                target_radio = next((r for r in r_opts_map if ans_low in r["label"].lower() or r["label"].lower() in ans_low), None)
                            if not target_radio and opts:
                                try:
                                    from ollama_helper import ask_ollama_question_fallback
                                    ol_r = ask_ollama_question_fallback(label, "radio", opts, company, job_title)
                                    if ol_r:
                                        target_radio = next((r for r in r_opts_map if r["label"].strip().lower() == ol_r.strip().lower()), None)
                                except Exception:
                                    pass
                            if target_radio:
                                clicked = False
                                if target_radio.get("id"):
                                    lbl_click = page.locator(f"label[for=\"{target_radio['id']}\"]").first
                                    if lbl_click.count() > 0 and lbl_click.is_visible():
                                        try:
                                            lbl_click.scroll_into_view_if_needed(timeout=1500)
                                            lbl_click.click(timeout=2500)
                                            clicked = True
                                        except Exception:
                                            clicked = False
                                if not clicked:
                                    r_loc = page.locator(f"input[data-agy-radio-key=\"{target_radio['key']}\"]").first
                                    if r_loc.count() > 0:
                                        try:
                                            r_loc.scroll_into_view_if_needed(timeout=1500)
                                            r_loc.click(force=True, timeout=2500)
                                        except Exception:
                                            pass
                                report["fields_filled"].append({"field": target_radio.get("id") or g_name, "label": f"{label[:50]} ({g_name})", "value": target_radio["label"], "type": "radio"})
                except Exception:
                    pass

            # Case E: Checkbox Group vs. Standalone Consent Checkbox
            checkboxes = [i for i in inputs if i["type"] == "checkbox"]
            if checkboxes:
                try:
                    if len(checkboxes) > 1:
                        # Multi-checkbox group (e.g. "Are you fluent in any of these languages?" or "Where are you open to relocating?")
                        # First uncheck any accidentally checked boxes if this is a language fluency list without English
                        cb_opts = [cb.get("radioLabel") or cb.get("name") or "" for cb in checkboxes if (cb.get("radioLabel") or cb.get("name"))]
                        ans = self.qe.answer_question(label, "checkbox", cb_opts, company, job_title, required=is_req)
                        # Ensure any previously mis-checked boxes in an optional language group are unchecked
                        if not ans:
                            for cb in checkboxes:
                                cb_id = cb.get("id")
                                if cb_id:
                                    cb_el = page.locator(f"[id=\"{cb_id}\"]").first
                                    if cb_el.count() > 0 and cb_el.is_checked():
                                        try:
                                            lbl_u = page.locator(f"label[for=\"{cb_id}\"]").first
                                            if lbl_u.count() > 0 and lbl_u.is_visible():
                                                lbl_u.click(timeout=1500)
                                            else:
                                                cb_el.uncheck(force=True, timeout=1500)
                                        except Exception:
                                            pass
                        else:
                            ans_low = ans.strip().lower()
                            matched_cb_opt = self.qe.match_option(ans, cb_opts) if cb_opts else None
                            if not matched_cb_opt and cb_opts:
                                b_idx = self.healer._pick_best_option_index(cb_opts, ans)
                                if b_idx is not None and 0 <= b_idx < len(cb_opts):
                                    matched_cb_opt = cb_opts[b_idx]
                            if not matched_cb_opt and is_req and cb_opts and any(k in label.lower() for k in ("office", "location", "hub", "relocat", "city")):
                                matched_cb_opt = cb_opts[0]
                            matched_cb_low = (matched_cb_opt or "").strip().lower()
                            for cb in checkboxes:
                                cb_id = cb.get("id")
                                opt_lbl = (cb.get("radioLabel") or cb.get("name") or "").strip()
                                should_be_checked = (
                                    opt_lbl.lower() == ans_low
                                    or ans_low in opt_lbl.lower()
                                    or (matched_cb_low and opt_lbl.lower() == matched_cb_low)
                                )
                                if cb_id:
                                    cb_el = page.locator(f"[id=\"{cb_id}\"]").first
                                    is_chk = cb_el.is_checked() if cb_el.count() > 0 else False
                                    if should_be_checked and not is_chk:
                                        lbl_loc = page.locator(f"label[for=\"{cb_id}\"]").first
                                        if lbl_loc.count() > 0 and lbl_loc.is_visible():
                                            lbl_loc.scroll_into_view_if_needed(timeout=1500)
                                            lbl_loc.click(timeout=2000)
                                        elif cb_el.count() > 0:
                                            cb_el.check(force=True, timeout=2000)
                                        report["fields_filled"].append({"field": cb_id, "label": label[:80], "value": opt_lbl, "type": "checkbox_group"})
                                    elif (not should_be_checked) and is_chk:
                                        lbl_loc = page.locator(f"label[for=\"{cb_id}\"]").first
                                        if lbl_loc.count() > 0 and lbl_loc.is_visible():
                                            lbl_loc.click(timeout=1500)
                                        elif cb_el.count() > 0:
                                            cb_el.uncheck(force=True, timeout=1500)
                    else:
                        cb = checkboxes[0]
                        cb_id = cb["id"]
                        cb_label = label or cb.get("radioLabel") or cb["name"]
                        ans = self.qe.answer_question(cb_label, "checkbox", ["Yes"], company, job_title, required=is_req)
                        if ans == "Yes" and cb_id:
                            cb_el = page.locator(f"[id=\"{cb_id}\"]").first
                            if cb_el.count() > 0 and not cb_el.is_checked():
                                lbl_loc = page.locator(f"label[for=\"{cb_id}\"]").first
                                clicked_cb = False
                                if lbl_loc.count() > 0 and lbl_loc.is_visible():
                                    try:
                                        lbl_loc.scroll_into_view_if_needed(timeout=1500)
                                        lbl_loc.click(timeout=2500)
                                        clicked_cb = True
                                    except Exception:
                                        clicked_cb = False
                                if not clicked_cb:
                                    cb_el.check(force=True, timeout=2500)
                            report["fields_filled"].append({"field": cb_id, "label": cb_label[:80], "value": "Checked", "type": "checkbox"})
                except Exception:
                    pass

        if page.locator("[name='g-recaptcha-response'], iframe[src*='recaptcha'], iframe[src*='hcaptcha']").count() > 0:
            report["captcha_detected"] = True

        report["status"] = "staged_ready"

    # ---- SmartRecruiters: "Experience" / "Education" sections that need at least one entry ----------------------
    _SR_DEEP_JS = r"""
        const deepAll = (root) => { const out = []; const walk = (r) => { for (const n of r.querySelectorAll('*')) { out.push(n); if (n.shadowRoot) walk(n.shadowRoot); } }; if (root.shadowRoot) walk(root.shadowRoot); walk(root); return out; };
        const deepText = (node) => { let t = ''; const walk = (n) => { if (n.nodeType === 3) { t += n.textContent + ' '; return; } if (n.tagName === 'SCRIPT' || n.tagName === 'STYLE' || n.tagName === 'TEMPLATE') return; if (n.shadowRoot) walk(n.shadowRoot); for (const c of n.childNodes || []) walk(c); }; walk(node); return t.replace(/\s+/g, ' ').trim(); };
        const up = (n) => n.parentElement || (n.getRootNode && n.getRootNode().host) || null;
        const vis = (el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
        const btnText = (b) => (deepText(b) || b.getAttribute('aria-label') || b.getAttribute('label') || '').trim();
        const isBtn = (b) => b.tagName === 'BUTTON' || b.getAttribute('role') === 'button' || /^(OC|SPL)-BUTTON$/.test(b.tagName) || b.tagName === 'A';
    """

    def _sr_find_section(self, page, section: str) -> Dict[str, Any]:
        """Finds the Experience/Education section, tags its Add button, and says whether it already holds an entry."""
        return page.evaluate("(args) => {" + self._SR_DEEP_JS + r"""
            const [section, known] = args;
            const headRe = new RegExp('^' + section + 's?\\s*\\*?\\s*$', 'i');
            const heads = deepAll(document).filter(el => {
                if (!vis(el) || ['SCRIPT', 'STYLE', 'OPTION', 'BUTTON'].includes(el.tagName)) return false;
                const own = Array.from(el.childNodes).filter(c => c.nodeType === 3).map(c => c.textContent).join(' ').replace(/\s+/g, ' ').trim();
                const lbl = (el.getAttribute('label') || el.getAttribute('title') || '').trim();
                return headRe.test(own) || headRe.test(lbl);
            });
            for (const h of heads) {
                let box = h;
                for (let d = 0; d < 8 && box; d++) {
                    const adds = deepAll(box).filter(b => isBtn(b) && vis(b) && /^\+?\s*add\b/i.test(btnText(b)) && btnText(b).length < 40);
                    if (adds.length) {
                        const txt = deepText(box).toLowerCase();
                        const add = adds[0];
                        add.setAttribute('data-cr-add', section);
                        const hasEntry = known.some(k => k && txt.includes(k)) || deepAll(box).some(b => isBtn(b) && /^(edit|delete|remove)\b/i.test(btnText(b)));
                        const required = /\*/.test(deepText(h) + (h.getAttribute('label') || '')) || (h.nextSibling && /^\s*\*/.test(h.nextSibling.textContent || '')) || /required/i.test(h.className || '');
                        return { found: true, hasEntry, required: !!required, text: txt.slice(0, 300) };
                    }
                    box = up(box);
                }
            }
            return { found: false };
        }""", [section, [k.lower() for k in self._sr_known_entry_words(section)]])

    def _sr_known_entry_words(self, section: str) -> List[str]:
        prof = self.qe.profile or {}
        if section == "education":
            words = [str(e.get("school") or "") for e in (prof.get("education") or [])]
        else:
            words = [str(j.get("company") or "") for j in (prof.get("chronological_history") or [])]
            words.append(str((prof.get("current_employment") or {}).get("company") or ""))
        return [w for w in words if len(w) >= 4]

    @staticmethod
    def _sr_school_location() -> str:
        try:
            try:
                import persona
            except ImportError:
                from auto_applier import persona
            return str(persona.text("school_location") or "")
        except Exception:
            return ""

    def _sr_entry_values(self, section: str) -> Dict[str, Any]:
        prof = self.qe.profile or {}
        if section == "education":
            e = (prof.get("education") or [{}])[0]
            return {"school": e.get("school") or "", "degree": e.get("degree") or "", "major": e.get("discipline") or "",
                    "location": self._sr_school_location(),
                    "start": ("08", "2020"), "end": ("05", "2022"), "current": False}
        j = (prof.get("chronological_history") or [{}])[0]
        cur = prof.get("current_employment") or {}
        return {"title": j.get("title") or cur.get("title") or "", "company": j.get("company") or cur.get("company") or "",
                "location": j.get("location") or "", "description": (j.get("default_description") or "")[:1800],
                "start": (str(j.get("start_month") or "04").zfill(2), str(j.get("start_year") or "2025")),
                "end": None if j.get("is_current", True) else (str(j.get("end_month") or "01").zfill(2), str(j.get("end_year") or "")),
                "current": bool(j.get("is_current", True))}

    def _sr_ensure_section_entries(self, page, report: Dict[str, Any], force: bool = False) -> int:
        """SmartRecruiters forms can refuse to continue until Experience / Education each have an entry
        ("Please provide at least one education entry"). Open "+ Add", fill the entry from the profile, save it.
        Returns how many entries were added. Never raises, never waits on a person."""
        added = 0
        for section in ("education", "experience"):
            try:
                info = self._sr_find_section(page, section)
                if not info or not info.get("found") or info.get("hasEntry"):
                    continue
                err_txt = page.evaluate("() => {" + self._SR_DEEP_JS + "return deepText(document.body).toLowerCase(); }")
                needed = info.get("required") or force or (f"{section} entry" in err_txt) or (section == "education" and "education" in err_txt and "at least one" in err_txt)
                if not needed:
                    continue
                if self._sr_add_one_entry(page, section, report):
                    added += 1
            except Exception as exc:
                report.setdefault("warnings", []).append(f"SmartRecruiters: could not add {section} entry ({type(exc).__name__}: {str(exc)[:120]}).")
        return added

    def _sr_add_one_entry(self, page, section: str, report: Dict[str, Any]) -> bool:
        vals = self._sr_entry_values(section)
        # Mark everything already on the page, so the entry form's fields are the unmarked ones after "+ Add".
        page.evaluate("() => {" + self._SR_DEEP_JS + "deepAll(document).forEach(e => e.setAttribute('data-cr-pre', '1')); }")
        add = page.locator(f"[data-cr-add='{section}']").first
        add.scroll_into_view_if_needed(timeout=3000)
        try:
            add.click(timeout=4000)
        except Exception:
            page.evaluate("(s) => {" + self._SR_DEEP_JS + "const b = deepAll(document).find(e => e.getAttribute('data-cr-add') === s); if (b) ((b.shadowRoot && b.shadowRoot.querySelector('button')) || b).click(); }", section)
        page.wait_for_timeout(1800)
        fields = page.evaluate("() => {" + self._SR_DEEP_JS + r"""
            const out = [];
            deepAll(document).forEach(el => {
                if (el.hasAttribute('data-cr-pre')) return;
                const tag = el.tagName;
                if (!['INPUT', 'TEXTAREA', 'SELECT'].includes(tag) || !vis(el) && el.type !== 'checkbox') return;
                if (['hidden', 'file', 'submit', 'button', 'radio'].includes(el.type)) return;
                let lbl = el.getAttribute('aria-label') || '';
                if (!lbl && el.id) { const l = el.getRootNode().querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) lbl = deepText(l); }
                let n = el;
                for (let d = 0; d < 6 && !lbl && n; d++) {
                    n = up(n);
                    if (!n) break;
                    lbl = n.getAttribute && (n.getAttribute('label') || n.getAttribute('aria-label')) || '';
                    if (!lbl && n.querySelector) { const l = n.querySelector('label, legend'); if (l) lbl = deepText(l); }
                }
                const i = out.length;
                el.setAttribute('data-cr-new', String(i));
                out.push({ i, tag, type: el.type || '', label: (lbl || '').replace(/\s+/g, ' ').trim().slice(0, 80),
                           ph: el.getAttribute('placeholder') || '', name: (el.name || el.id || '').slice(0, 60),
                           combo: el.getAttribute('role') === 'combobox' || !!el.getAttribute('aria-autocomplete'),
                           opts: tag === 'SELECT' ? Array.from(el.options).map(o => o.text.trim()) : [] });
            });
            return out;
        }""")
        if not fields:
            report.setdefault("warnings", []).append(f"SmartRecruiters: '+ Add' under {section.title()} opened no fields.")
            return False
        months = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
        date_seen = 0
        filled = []
        for f in fields:
            key = f"{f['label']} {f['ph']} {f['name']}".lower()
            loc = page.locator(f"[data-cr-new='{f['i']}']").first
            val = None
            if f["type"] == "checkbox":
                if vals.get("current") and re.search(r"current|present|still", key):
                    try:
                        loc.check(timeout=2000)
                        filled.append(("I currently work here", "checked"))
                    except Exception:
                        pass
                continue
            is_date = bool(re.search(r"\bfrom\b|\bto\b|start|\bend|date|month|year|\bmm\b|yyyy", key)) and not re.search(r"descr|summary|comment|attend", key)
            if is_date:
                which = "end" if re.search(r"\bto\b|end", key) else ("start" if re.search(r"from|start", key) else ("start" if date_seen == 0 else "end"))
                pair = vals.get(which)
                date_seen += 1
                if not pair:
                    continue
                mm, yy = pair
                if f["tag"] == "SELECT":
                    want = yy if re.search(r"year", key) or any(o.strip() == yy for o in f["opts"]) else months[int(mm) - 1]
                    opt = next((o for o in f["opts"] if o.strip().lower() == want.lower() or o.strip().lower().startswith(want.lower()[:3])), None)
                    if opt:
                        loc.select_option(label=opt)
                        filled.append((f["label"] or which, opt))
                    continue
                ph = f["ph"].lower()
                if "year" in key and "month" not in key and "/" not in ph:
                    val = yy
                elif "month" in key and "year" not in key:
                    val = mm
                elif "yyyy-mm" in ph:
                    val = f"{yy}-{mm}"
                elif f["type"] == "month":
                    val = f"{yy}-{mm}"
                else:
                    val = f"{mm}/{yy}"
            elif section == "education":
                if re.search(r"school|institution|university|college", key):
                    val = vals["school"]
                elif re.search(r"degree|qualification", key):
                    val = vals["degree"]
                elif re.search(r"major|field|study|discipline|subject", key):
                    val = vals["major"]
                elif re.search(r"location|city", key):
                    val = vals.get("location") or ""
            else:
                if re.search(r"title|position|role", key):
                    val = vals["title"]
                elif re.search(r"company|employer|organi", key):
                    val = vals["company"]
                elif re.search(r"location|city|office", key):
                    val = vals["location"]
                elif re.search(r"descr|summary|responsib", key):
                    val = vals["description"]
            if not val:
                continue
            if f["tag"] == "SELECT":
                opt = next((o for o in f["opts"] if o.strip().lower() == str(val).lower()), None) or next((o for o in f["opts"] if str(val).lower()[:6] in o.lower()), None)
                if opt:
                    loc.select_option(label=opt)
                    filled.append((f["label"], opt))
                continue
            self._human_type(page, loc, str(val))
            if f["combo"] or re.search(r"school|institution|company|location|city", key):
                page.wait_for_timeout(1300)
                picked = page.evaluate("(v) => {" + self._SR_DEEP_JS + r"""
                    const want = v.toLowerCase();
                    const opts = deepAll(document).filter(o => (o.getAttribute('role') === 'option' || /autocomplete-option|dropdown-item/.test(o.className || '')) && vis(o));
                    const hit = opts.find(o => deepText(o).toLowerCase() === want) || opts.find(o => deepText(o).toLowerCase().startsWith(want)) || opts.find(o => deepText(o).toLowerCase().includes(want));
                    if (hit) { hit.setAttribute('data-cr-opt', '1'); return deepText(hit); }
                    return null;
                }""", str(val))
                if picked:
                    try:
                        page.locator("[data-cr-opt='1']").first.click(timeout=2500)
                    except Exception:
                        pass
                    page.evaluate("() => {" + self._SR_DEEP_JS + "deepAll(document).forEach(e => e.removeAttribute('data-cr-opt')); }")
                else:
                    try:
                        loc.press("Escape")
                    except Exception:
                        pass
            filled.append((f["label"] or f["ph"], str(val)[:60]))
        # Save the entry: the new (unmarked) Save/Done button.
        saved = page.evaluate("() => {" + self._SR_DEEP_JS + r"""
            const b = deepAll(document).find(e => !e.hasAttribute('data-cr-pre') && isBtn(e) && vis(e) && /^(save|done|add|confirm|apply|ok)$/i.test(btnText(e)));
            if (!b) return false;
            b.setAttribute('data-cr-save', '1');
            return true;
        }""")
        if saved:
            try:
                page.locator("[data-cr-save='1']").first.click(timeout=4000)
            except Exception:
                page.evaluate("() => {" + self._SR_DEEP_JS + "const b = deepAll(document).find(e => e.getAttribute('data-cr-save') === '1'); if (b) ((b.shadowRoot && b.shadowRoot.querySelector('button')) || b).click(); }")
            page.wait_for_timeout(1500)
        page.evaluate("() => {" + self._SR_DEEP_JS + "deepAll(document).forEach(e => { e.removeAttribute('data-cr-pre'); e.removeAttribute('data-cr-new'); e.removeAttribute('data-cr-save'); }); }")
        after = self._sr_find_section(page, section)
        ok = bool(after.get("hasEntry")) or (after.get("found") and not saved and bool(filled))
        for lbl, v in filled:
            report["fields_filled"].append({"field": f"sr_{section}", "label": f"[{section.title()}] {lbl}", "value": v, "type": "input"})
        report.setdefault("warnings", []).append(
            f"SmartRecruiters: added {section} entry ({len(filled)} fields{', saved' if saved else ', no Save button found'}; {'confirmed' if after.get('hasEntry') else 'not confirmed on page'}).")
        return ok

    def _fill_smartrecruiters(
        self,
        page: Page,
        url: str,
        company: str,
        job_title: str,
        resume_path: str,
        report: Dict[str, Any]
    ) -> None:
        if self._goto_with_dead_page_retry(page, url, wait_ms=3000):
            report["final_url"] = page.url
            report["status"] = "closed_or_expired"
            report["errors"].append("SmartRecruiters job posting returned 404/Bad Gateway or is closed (retried once).")
            return
        self._simulate_human_reading(page)

        # Navigate from job posting page to OneClick application form if needed
        if "/oneclick-ui/" not in (page.url or "").lower():
            apply_btn = page.locator("a#st-apply, a[href*='/oneclick-ui/'], a:has-text(\"I'm interested\")").first
            if apply_btn.count() > 0:
                href = apply_btn.get_attribute("href") or ""
                if href.startswith("http"):
                    page.goto(href, wait_until="domcontentloaded", timeout=25000)
                else:
                    apply_btn.click()
                page.wait_for_timeout(4500)

        report["final_url"] = page.url
        # Hide SmartRecruiters floating Winston/Joveo chatbot widget so it never intercepts clicks on footer Submit/Next buttons
        try:
            page.evaluate("""() => {
                const w = document.getElementById('joveo-web-widget-container') || document.getElementById('joveo-web-widget');
                if (w) w.style.display = 'none';
            }""")
        except Exception:
            pass
        ident = self.qe.profile["identity"]
        contact = self.qe.profile["contact"]
        links = self.qe.profile["links"]

        # 1a. "Easy Apply" autofill box at the top: SmartRecruiters reads the resume dropped there and fills in
        #     Experience and Education (forms like Turner & Townsend's refuse to continue without an Education entry,
        #     and this filler has no Add-experience / Add-education steps of its own).
        try:
            file_inputs = page.locator("input[type='file']:not([accept^='image'])")  # never the profile-photo input
            if file_inputs.count() >= 2:
                self._human_upload_file(page, file_inputs.first, resume_path)
                page.wait_for_timeout(8000)  # parsing takes a few seconds; the sections fill in when it's done
                report.setdefault("warnings", []).append("SmartRecruiters: resume sent to Easy Apply autofill (fills Experience/Education).")
        except Exception:
            pass

        # 1. Upload Resume PDF to dropzone (spl-dropzone-file-input-1)
        res_inp = page.locator("input#spl-dropzone-file-input-1, input[type='file']").last
        if res_inp.count() > 0:
            self._human_upload_file(page, res_inp, resume_path)
            page.wait_for_timeout(2000)
            report["fields_filled"].append({
                "field": "resume",
                "label": "Resume",
                "value": os.path.basename(resume_path),
                "type": "file"
            })

        # 2. Fill Personal Information Shadow-DOM Inputs
        portal_email = self.qe.portal_email()
        sr_fields = [
            ("input#first-name-input", "First name", ident["first_name"]),
            ("input#last-name-input", "Last name", ident["last_name"]),
            ("input#email-input", "Email", portal_email),
            ("input#confirm-email-input", "Confirm email", portal_email),
            ("input[type='tel']", "Phone number", contact["phone"]),
            ("input#linkedin-input", "LinkedIn", links["linkedin"]),
            ("input#website-input", "Website", links["portfolio"]),
        ]
        for sel, lbl, val in sr_fields:
            loc = page.locator(sel).first
            if loc.count() > 0 and loc.is_visible():
                self._human_type(page, loc, val)
                report["fields_filled"].append({"field": sel, "label": lbl, "value": val, "type": "input"})

        # Clear any stale or accidentally populated Facebook / X (Twitter) inputs inside Light or Shadow DOM
        try:
            page.evaluate("""() => {
                const collectAll = (root, sel) => {
                    let found = [];
                    try { found = Array.from(root.querySelectorAll(sel)); } catch(e) {}
                    const allNodes = Array.from(root.querySelectorAll('*'));
                    for (const n of allNodes) {
                        if (n.shadowRoot) found.push(...collectAll(n.shadowRoot, sel));
                    }
                    return found;
                };
                const inps = collectAll(document, 'input');
                for (const inp of inps) {
                    const host = (inp.getRootNode && inp.getRootNode().host) ? inp.getRootNode().host : null;
                    const wrap = inp.closest('oc-question, spl-input, .field, label') || host || inp.parentElement;
                    const meta = ((inp.id || '') + ' ' + (inp.name || '') + ' ' + (inp.getAttribute('aria-label') || '') + ' ' + (wrap ? (wrap.innerText || wrap.getAttribute?.('label') || '') : '')).toLowerCase();
                    if (meta.includes('facebook') || meta.includes('twitter')) {
                        if (inp.value && !inp.value.trim().startsWith('http')) {
                            const proto = window.HTMLInputElement.prototype;
                            const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
                            if (setter) setter.call(inp, '');
                            else inp.value = '';
                            inp.dispatchEvent(new Event('input', { bubbles: true, composed: true }));
                            inp.dispatchEvent(new Event('change', { bubbles: true, composed: true }));
                            inp.dispatchEvent(new Event('blur', { bubbles: true, composed: true }));
                        }
                    }
                }
            }""")
        except Exception:
            pass

        # 3. Location Autocomplete (data-test="location-autocomplete")
        loc_auto = page.locator("[data-test='location-autocomplete'] input, input#spl-form-element_10").first
        if loc_auto.count() > 0 and loc_auto.is_visible():
            for loc_cand in ("Austin, TX", "Austin, Texas, United States", "Austin"):
                self._human_type(page, loc_auto, loc_cand)
                page.wait_for_timeout(1100)
                opt = page.locator("[role='option'], .spl-autocomplete-option").first
                if opt.count() > 0 and opt.is_visible():
                    opt.click()
                    break
            else:
                loc_auto.press("ArrowDown")
                loc_auto.press("Enter")
            report["fields_filled"].append({"field": "location", "label": "City", "value": "Austin, TX", "type": "combobox"})

        # 3b. Required Experience / Education entries (Easy Apply autofill may already have filled them).
        self._sr_ensure_section_entries(page, report)

        # 4. If we are currently on Step 1 (Personal Info page with a 'Next' button), remove Joveo chatbot overlay and advance to Step 2 ('Preliminary questions') FIRST!
        try:
            advanced_step1 = page.evaluate("""() => {
                document.querySelectorAll('#joveo-web-widget-container, #joveo-web-widget, iframe[title="Chatbot"], [class*="joveo-widget"]').forEach(e => e.remove());
                const b = document.querySelector('[data-test="footer-next"], oc-button[data-test="footer-next"]');
                if (!b) return false;
                const r = b.getBoundingClientRect();
                if (r.width <= 0 && r.height <= 0) return false;
                b.scrollIntoView({ block: 'center' });
                const sb = (b.shadowRoot && b.shadowRoot.querySelector('button')) || b;
                sb.click();
                return true;
            }""")
            if advanced_step1:
                page.wait_for_timeout(4200)
        except Exception:
            pass

        # 5. Scan SmartRecruiters Light-DOM & Shadow-DOM fields on Preliminary Questions / Form page
        for _sr_step in range(1):
          try:
            page.evaluate("""() => {
                document.querySelectorAll('#joveo-web-widget-container, #joveo-web-widget, iframe[title="Chatbot"], [class*="joveo-widget"]').forEach(e => e.remove());
            }""")
            sr_scan = page.evaluate("""() => {
                const collectAll = (root, sel) => {
                    let found = [];
                    try { found = Array.from(root.querySelectorAll(sel)); } catch(e) {}
                    const allNodes = Array.from(root.querySelectorAll('*'));
                    for (const n of allNodes) {
                        if (n.shadowRoot) found.push(...collectAll(n.shadowRoot, sel));
                    }
                    return found;
                };
                const isVis = (el) => {
                    if (!el) return false;
                    if (el.type === 'radio' || el.type === 'checkbox' || (el.getAttribute && el.getAttribute('role') === 'radio') || (el.tagName && el.tagName === 'SPL-RADIO')) return true;
                    const r = el.getBoundingClientRect();
                    if (r.width <= 0 && r.height <= 0) return false;
                    return true;
                };
                const findQuestionContext = (el) => {
                    let cur = el;
                    let bestQuestion = '';
                    let required = false;
                    const isOptionWord = (s) => {
                        const clean = (s || '').replace(/[\\*\\?\\s]+/g, ' ').trim().toLowerCase();
                        return ['yes', 'no', 'yes no', 'no yes', 'yes no prefer not to answer', 'prefer not to answer', 'i decline to self-identify', 'this field is required.', 'value is required'].includes(clean);
                    };
                    for (let depth = 0; depth < 14 && cur; depth++) {
                        if (cur.tagName && cur.tagName === 'SR-SCREENING-QUESTIONS-FORM') break;
                        if (cur.tagName && ['OC-QUESTION', 'SR-QUESTION-FIELD-RADIO', 'SR-QUESTION-FIELD-SELECT', 'SR-QUESTION-FIELD-MULTISELECT', 'SR-QUESTION-FIELD-TEXT', 'SPL-RADIO-GROUP', 'SPL-SELECT', 'SPL-AUTOCOMPLETE', 'SPL-INPUT', 'SPL-CHECKBOX', 'FIELDSET'].includes(cur.tagName)) {
                            const attrLbl = cur.getAttribute('label') || cur.getAttribute('aria-label') || '';
                            if (attrLbl && attrLbl.trim().length > 3 && !isOptionWord(attrLbl)) {
                                bestQuestion = attrLbl.trim();
                                if (bestQuestion.includes('*') || cur.hasAttribute('required') || cur.getAttribute('aria-required') === 'true') required = true;
                                break;
                            }
                            if (cur.shadowRoot) {
                                const shCands = Array.from(cur.shadowRoot.querySelectorAll('legend, [class*="question"], [class*="label"], label, p, span'));
                                for (const sLbl of shCands) {
                                    const stxt = (sLbl.innerText || sLbl.textContent || '').replace(/\\s+/g, ' ').trim();
                                    if (stxt.length > 5 && !isOptionWord(stxt)) {
                                        bestQuestion = stxt;
                                        if (stxt.includes('*')) required = true;
                                        break;
                                    }
                                }
                                if (bestQuestion) break;
                            }
                        }
                        if (cur.querySelector) {
                            const qCands = Array.from(cur.querySelectorAll('legend, [class*="question"], [class*="label"], label, p, span'));
                            for (const qLbl of qCands) {
                                if (qLbl === el || qLbl.contains(el)) continue;
                                if (qLbl.closest && qLbl.closest('spl-radio, [role="radio"]')) continue;
                                const txt = (qLbl.innerText || qLbl.textContent || '').replace(/\\s+/g, ' ').trim();
                                if (txt.length > 4 && !isOptionWord(txt)) {
                                    bestQuestion = txt;
                                    if (txt.includes('*')) required = true;
                                    break;
                                }
                            }
                            if (bestQuestion) break;
                        }
                        const rawTxt = (cur.innerText || '').trim();
                        if (rawTxt && (rawTxt.includes('?') || rawTxt.includes('*'))) {
                            const lines = rawTxt.split('\\n').map(s => s.trim()).filter(s => s && !isOptionWord(s));
                            if (lines.length > 0 && lines[0].length > 4) {
                                bestQuestion = lines[0];
                                if (rawTxt.includes('*')) required = true;
                                break;
                            }
                        }
                        cur = cur.parentElement || (cur.getRootNode && cur.getRootNode().host) || null;
                    }
                    return { label: bestQuestion.replace(/\\s+/g, ' ').trim(), required };
                };

                const results = [];
                const radioGroups = {};

                // 1. Collect all <spl-radio-group> elements directly (SmartRecruiters Preliminary Questions)
                const splGroups = collectAll(document, 'spl-radio-group');
                splGroups.forEach((rg, gIdx) => {
                    const gKey = rg.id || rg.getAttribute('name') || `spl_rg_${gIdx}`;
                    const qWrap = rg.closest && rg.closest('sr-question-field-radio');
                    const qText = ((rg.innerText || rg.textContent || rg.getAttribute('label') || (qWrap && qWrap.innerText) || '')).replace(/\\s+/g, ' ').trim();
                    const isReq = Boolean(rg.hasAttribute('required') || rg.getAttribute('aria-required') === 'true' || qText.includes('*') || (qWrap && (qWrap.innerHTML || '').includes('*')));
                    const childRadios = Array.from(rg.querySelectorAll('spl-radio'));
                    if (childRadios.length === 0) return;
                    const opts = [];
                    let anyChk = false;
                    childRadios.forEach((r, rIdx) => {
                        const rKey = `sr_spl_radio_${gIdx}_${rIdx}`;
                        r.setAttribute('data-agy-sr-rkey', rKey);
                        const oLbl = (r.getAttribute('label') || r.innerText || r.textContent || '').replace(/\\s+/g, ' ').trim() || (rIdx === 0 ? 'Yes' : 'No');
                        if (r.checked || r.hasAttribute('checked') || r.getAttribute('aria-checked') === 'true') anyChk = true;
                        opts.push({ rKey, optLabel: oLbl });
                    });
                    radioGroups[gKey] = {
                        groupName: gKey,
                        label: qText || gKey,
                        required: isReq,
                        anyChecked: anyChk,
                        options: opts
                    };
                });

                const els = collectAll(document, 'input, select, textarea, [role="combobox"]');
                els.forEach((el, idx) => {
                    if (el.type === 'hidden' || el.type === 'file' || el.type === 'submit' || el.type === 'button') return;
                    if (!isVis(el)) return;
                    const id = el.id || '';
                    if (['first-name-input', 'last-name-input', 'email-input', 'confirm-email-input', 'linkedin-input', 'website-input', 'spl-form-element_10'].includes(id)) return;
                    if (el.type === 'tel') return;

                    if (el.type === 'radio') {
                        if (Object.keys(radioGroups).length > 0) return;
                        const rKey = `sr_radio_${idx}`;
                        el.setAttribute('data-agy-sr-rkey', rKey);
                        const host = (el.getRootNode && el.getRootNode().host) ? el.getRootNode().host : null;
                        let optLabel = '';
                        const lblEl = (el.id && el.getRootNode() ? el.getRootNode().querySelector(`label[for="${CSS.escape(el.id)}"]`) : null) || el.closest('label') || el.parentElement;
                        if (lblEl) optLabel = (lblEl.innerText || lblEl.textContent || lblEl.getAttribute?.('label') || '').replace(/\\s+/g, ' ').trim();
                        const qInfo = findQuestionContext(el);
                        const rawName = el.name || '';
                        const gName = (rawName && !rawName.startsWith('spl-form-element')) ? rawName : (qInfo.label || rawName || `sr_rgroup_${idx}`);
                        if (!radioGroups[gName]) {
                            radioGroups[gName] = {
                                groupName: gName,
                                label: qInfo.label || gName,
                                required: qInfo.required || Boolean(el.required),
                                anyChecked: false,
                                options: []
                            };
                        }
                        if (!optLabel || optLabel === 'on') {
                            const curLen = radioGroups[gName].options.length;
                            optLabel = curLen === 0 ? 'Yes' : (curLen === 1 ? 'No' : 'Prefer not to answer');
                        }
                        radioGroups[gName].options.push({ rKey, optLabel });
                        return;
                    }

                    const val = (el.value || '').trim();
                    const isSelect = el.tagName === 'SELECT';
                    const selText = isSelect ? (el.selectedOptions?.[0]?.text || '').trim().toLowerCase() : '';
                    if (el.type === 'checkbox' && el.checked) return;
                    if (val && !isSelect && el.type !== 'checkbox' && val.toLowerCase() !== 'select') return;
                    if (isSelect && val && !selText.startsWith('select') && !selText.startsWith('choose') && selText !== '--') return;

                    const host = (el.getRootNode && el.getRootNode().host) ? el.getRootNode().host : null;
                    const startNode = (host && host.tagName !== 'SR-SCREENING-QUESTIONS-FORM') ? host : el;
                    const qInfo = findQuestionContext(startNode);
                    let label = (
                        qInfo.label ||
                        el.getAttribute('aria-label') ||
                        (host && host.tagName !== 'SR-SCREENING-QUESTIONS-FORM' && (host.getAttribute('label') || host.getAttribute('placeholder'))) ||
                        el.getAttribute('placeholder') ||
                        el.name ||
                        id
                    ).replace(/\\s+/g, ' ').trim();
                    if (!label) return;

                    const key = `sr_extra_${idx}`;
                    el.setAttribute('data-agy-sr-key', key);
                    const opts = isSelect
                        ? Array.from(el.options).map(o => o.text.trim()).filter(t => t && !t.toLowerCase().startsWith('select'))
                        : [];
                    results.push({
                        key,
                        tag: el.tagName.toLowerCase(),
                        type: el.type || 'text',
                        role: el.getAttribute('role') || '',
                        name: el.name || id || key,
                        label,
                        required: qInfo.required || el.required || label.includes('*'),
                        options: opts
                    });
                });
                return { fields: results, radioGroups: Object.values(radioGroups) };
            }""")

            # 4A. Fill all SmartRecruiters Radio Button Groups first (so conditional text inputs know whether Yes/No was chosen)
            last_sr_radio_answer = None
            answered_us_citizen_yes = False
            for rg in sr_scan.get("radioGroups", []):
                if rg.get("anyChecked"):
                    continue
                r_opts = [o["optLabel"] for o in rg.get("options", []) if o.get("optLabel")]
                if not r_opts:
                    continue
                q_lbl = rg.get("label", "")
                q_low = q_lbl.lower()
                # Skip optional export-control follow-ups when U.S. Citizen was already answered Yes or previous answer was No
                if ("cuba, iran" in q_low or "cuba, iran, north korea" in q_low) and answered_us_citizen_yes and not rg.get("required"):
                    last_sr_radio_answer = "No"
                    continue
                if (
                    'if "yes"' in q_low
                    or "if \u201cyes\u201d" in q_low
                    or "if 'yes'" in q_low
                    or "if yes to the previous" in q_low
                    or "to the previous question" in q_low
                    or 'answered "no" to both' in q_low
                ) and last_sr_radio_answer == "No":
                    continue
                ans = self.qe.answer_question(
                    label=q_lbl,
                    field_type="radio",
                    options=r_opts,
                    company=company,
                    job_title=job_title,
                    required=True,
                    field_name=rg.get("groupName", ""),
                )
                if not ans:
                    continue
                last_sr_radio_answer = ans
                if ("citizen of the u.s." in q_low or "citizen of the country" in q_low) and ans == "Yes":
                    answered_us_citizen_yes = True
                matched_opt = self.qe.match_option(ans, r_opts) or ans
                target_item = next((o for o in rg["options"] if o["optLabel"].strip().lower() == matched_opt.strip().lower()), None)
                if not target_item:
                    bi = self.healer._pick_best_option_index(r_opts, ans)
                    if bi is not None and 0 <= bi < len(rg["options"]):
                        target_item = rg["options"][bi]
                if not target_item:
                    target_item = next((o for o in rg["options"] if ans.lower() in o["optLabel"].lower()), None)  # no match: leave for a human
                if target_item:
                    r_key = target_item["rKey"]
                    click_res = page.evaluate("""(rKey) => {
                        const collectAll = (root, sel) => {
                            let found = [];
                            try { found = Array.from(root.querySelectorAll(sel)); } catch(e) {}
                            const allNodes = Array.from(root.querySelectorAll('*'));
                            for (const n of allNodes) {
                                if (n.shadowRoot) found.push(...collectAll(n.shadowRoot, sel));
                            }
                            return found;
                        };
                        const rEl = collectAll(document, `[data-agy-sr-rkey="${rKey}"]`)[0];
                        if (!rEl) return null;
                        const scrollTarget = (rEl.parentElement && rEl.parentElement.tagName === 'SPL-RADIO-GROUP') ? rEl.parentElement : rEl;
                        scrollTarget.scrollIntoView({ block: 'center' });
                        let clickTarget = rEl;
                        if (rEl.tagName === 'SPL-RADIO' && rEl.shadowRoot) {
                            const inner = rEl.shadowRoot.querySelector('input[type="radio"], label, [role="radio"], spl-internal-form-field');
                            if (inner) {
                                if (inner.tagName === 'SPL-INTERNAL-FORM-FIELD' && inner.shadowRoot) {
                                    const deep = inner.shadowRoot.querySelector('input[type="radio"], label, [role="radio"]');
                                    if (deep) clickTarget = deep;
                                    else clickTarget = inner;
                                } else {
                                    clickTarget = inner;
                                }
                            }
                            const allSh = Array.from(rEl.shadowRoot.querySelectorAll('input, label, spl-internal-form-field'));
                            for (const sNode of allSh) {
                                try { sNode.click(); } catch(e) {}
                                if (sNode.shadowRoot) {
                                    Array.from(sNode.shadowRoot.querySelectorAll('input, label, div')).forEach(d => { try { d.click(); } catch(e) {} });
                                }
                            }
                        }
                        try { clickTarget.click(); } catch(e) {}
                        try { rEl.click(); } catch(e) {}
                        const rect = clickTarget.getBoundingClientRect();
                        return { ok: true, x: rect.x + rect.width * 0.5, y: rect.y + rect.height * 0.5, w: rect.width, h: rect.height };
                    }""", r_key)
                    if click_res and click_res.get("ok"):
                        if click_res.get("w", 0) > 0 and click_res.get("h", 0) > 0:
                            try:
                                page.mouse.click(float(click_res["x"]), float(click_res["y"]))
                            except Exception:
                                pass
                        page.wait_for_timeout(160)
                        state = _sr_radio_checked(page, r_key)
                        if state is False:
                            # Custom spl-radio components sometimes ignore synthetic clicks: select by keyboard once.
                            try:
                                page.evaluate("""(rKey) => {
                                    const all = (root) => { let f = []; try { f = Array.from(root.querySelectorAll('*')); } catch(e) {}
                                        for (const n of [...f]) if (n.shadowRoot) f.push(...all(n.shadowRoot)); return f; };
                                    const rEl = all(document).find(n => n.getAttribute && n.getAttribute('data-agy-sr-rkey') === rKey);
                                    if (!rEl) return;
                                    const inner = (rEl.shadowRoot && rEl.shadowRoot.querySelector('input[type="radio"], [role="radio"]')) || rEl;
                                    inner.focus();
                                }""", r_key)
                                page.keyboard.press("Space")
                                page.wait_for_timeout(200)
                            except Exception:
                                pass
                            state = _sr_radio_checked(page, r_key)
                        if state is False:
                            report["fields_skipped"].append({"field": rg.get("groupName", "radio"), "label": q_lbl[:200],
                                                             "required": True, "reason": "radio click did not register"})
                            continue
                        report["fields_filled"].append({
                            "field": rg.get("groupName", "radio"),
                            "label": q_lbl[:80],
                            "value": target_item["optLabel"],
                            "type": "radio",
                        })

            # 4B. Fill remaining SmartRecruiters Comboboxes, Selects, Checkboxes, and Text Inputs
            for sf in sr_scan.get("fields", []):
                lbl_s = re.sub(r"^(?:select|choose)\s+", "", (sf["label"] or "").strip(), flags=re.I)
                lbl_low = lbl_s.lower()
                is_req = bool(sf.get("required", False))
                # Skip optional "If yes..." text follow-up boxes when the preceding radio question was answered No
                if not is_req and lbl_low.startswith(("if yes", "if so")) and sf["role"] != "combobox" and sf["tag"] != "select":
                    continue
                ans = self.qe.answer_question(
                    label=lbl_s,
                    field_type="select" if (sf["tag"] == "select" or sf["role"] == "combobox") else sf["type"],
                    options=sf["options"],
                    company=company,
                    job_title=job_title,
                    required=True,
                    field_name=sf["name"],
                )
                if not ans and sf["role"] != "combobox":
                    continue
                sel = f"[data-agy-sr-key='{sf['key']}']"
                if sf["tag"] == "select":
                    loc = page.locator(sel).first
                    if loc.count() == 0:
                        continue
                    matched_opt = self.qe.match_option(ans, sf["options"]) or ans
                    if sf["options"] and matched_opt not in sf["options"]:
                        bi = self.healer._pick_best_option_index(sf["options"], ans)
                        matched_opt = sf["options"][bi] if (bi is not None and 0 <= bi < len(sf["options"])) else None
                    if not matched_opt:
                        report.setdefault("fields_skipped", []).append({"field": sf["name"], "label": lbl_s, "required": True, "reason": "no confident option"})
                        continue
                    loc.select_option(label=matched_opt, timeout=2000)
                    report["fields_filled"].append({"field": sf["name"], "label": lbl_s[:80], "value": matched_opt, "type": "select"})
                elif sf["role"] == "combobox":
                    ok, chosen, _ = self.healer.fill_react_combobox(
                        page, sel, ans or "", "smartrecruiters", company, lbl_s,
                        target_is_guess=getattr(self.qe, "_last_answer_source", "") in GUESS_SOURCES)
                    if ok:
                        report["fields_filled"].append({"field": sf["name"], "label": lbl_s[:80], "value": chosen, "type": "combobox"})
                elif sf["type"] == "checkbox":
                    if str(ans).lower() in ("yes", "true", "checked", "i agree") or "privacy" in lbl_low or "declare" in lbl_low:
                        page.evaluate("""(k) => {
                            const collectAll = (root, s) => {
                                let found = [];
                                try { found = Array.from(root.querySelectorAll(s)); } catch(e) {}
                                const allNodes = Array.from(root.querySelectorAll('*'));
                                for (const n of allNodes) {
                                    if (n.shadowRoot) found.push(...collectAll(n.shadowRoot, s));
                                }
                                return found;
                            };
                            const cEl = collectAll(document, `[data-agy-sr-key="${k}"]`)[0];
                            if (!cEl) return false;
                            cEl.scrollIntoView({ block: 'nearest' });
                            const lbl = (cEl.id && cEl.getRootNode() ? cEl.getRootNode().querySelector(`label[for="${CSS.escape(cEl.id)}"]`) : null) || cEl.closest('label');
                            if (lbl) lbl.click();
                            if (!cEl.checked) {
                                cEl.click();
                                cEl.checked = true;
                                cEl.dispatchEvent(new Event('change', { bubbles: true }));
                            }
                            return true;
                        }""", sf["key"])
                        report["fields_filled"].append({"field": sf["name"], "label": lbl_s[:80], "value": "Checked", "type": "checkbox"})
                elif sf["type"] != "radio" and ans and ans != "__NEEDS_LIVE_OPTIONS__":
                    # Never fill optional social URL inputs (Facebook, Twitter) or non-required fields with 'Yes'
                    if any(soc in lbl_low or soc in sf["name"].lower() for soc in ("facebook", "twitter", "fka twitter", "instagram", "tiktok")):
                        continue
                    if not is_req and ans.strip().lower() in ("yes", "no", "not applicable"):
                        continue
                    loc = page.locator(sel).first
                    if loc.count() > 0:
                        self._human_type(page, loc, ans)
                        report["fields_filled"].append({"field": sf["name"], "label": lbl_s[:80], "value": ans[:100], "type": sf["tag"]})
          except Exception as e_sr:
            report.setdefault("warnings", []).append(f"sr_scan exception: {e_sr}")

          break

        report["status"] = "staged_ready"

    def _fill_generic_ats(
        self,
        page: Page,
        url: str,
        ats: str,
        company: str,
        job_title: str,
        resume_path: str,
        report: Dict[str, Any]
    ) -> None:
        """
        Universal Heuristic Multi-ATS Form Filler for Workable (apply.workable.com),
        Rippling (ats.rippling.com), Jobvite (app.jobvite.com), BambooHR, Paylocity,
        iCIMS, UKG/UltiPro, Dayforce, ADP, and custom corporate career portals.
        """
        if self._goto_with_dead_page_retry(page, url, wait_ms=3000):
            report["final_url"] = page.url
            report["status"] = "closed_or_expired"
            report["errors"].append(f"{ats} job posting returned 404/Bad Gateway or is closed (retried once).")
            return
        self._simulate_human_reading(page)

        # Click any prominent "Apply" / "Apply Now" / "Apply for this job" button to reveal the application form
        for sel in (
            "a[data-ui='application-form-tab']",
            "button[data-ui='overview-apply-now']",
            "a:has-text('Apply for this job')",
            "button:has-text('Apply for this job')",
            "a:has-text('Apply Now')",
            "button:has-text('Apply Now')",
            "a:has-text('Apply')",
        ):
            try:
                btn = page.locator(sel).first
                if btn.count() > 0 and btn.is_visible() and page.locator("input[type='file'], input[name*='name' i], input[name*='email' i]").count() == 0:
                    btn.click(timeout=3000)
                    page.wait_for_timeout(3000)
                    break
            except Exception:
                pass

        report["final_url"] = page.url

        # 1. Upload Resume PDF to first non-cover-letter file input (and NEVER upload to Cover Letter; skip if Cover Letter is required!)
        has_required_cover_letter = self._upload_resume_once(page, resume_path, report)

        if has_required_cover_letter:
            report["status"] = "skipped_cover_letter_required"
            report.setdefault("warnings", []).append("Skipped: Required Cover Letter file upload")
            return

        # 2. Extract and fill all visible inputs, textareas, selects, div[role='combobox'], and button[aria-haspopup='listbox'] using QuestionEngine + SelfHealer
        dom_fields = page.evaluate("""() => {
            const els = Array.from(document.querySelectorAll('input, textarea, select, [role="combobox"], button[aria-haspopup="listbox"]'));
            return els.map((el, idx) => {
                const isListboxBtn = el.tagName === 'BUTTON' && el.getAttribute('aria-haspopup') === 'listbox';
                const isCombo = el.getAttribute('role') === 'combobox';
                if (el.type === 'hidden' || el.type === 'file' || el.type === 'submit' || (el.type === 'button' && !isListboxBtn && !isCombo)) return null;
                if (el.getAttribute('data-testid') === 'input-select-search-input') return null;
                if (el.offsetParent === null) return null;
                const isSelectPlaceholder = (s) => {
                    const norm = (s || '').replace(/[\\-–—\\.\\s]+/g, '').toLowerCase();
                    return !norm || norm === 'textbox' || norm === 'select' || norm === 'selectone' || norm === 'choose' || norm === 'chooseone';
                };
                if (isListboxBtn && !isSelectPlaceholder(el.innerText)) return null;
                const key = `gen_${idx}`;
                el.setAttribute('data-agy-gen-key', key);
                let rawAria = (el.getAttribute('aria-label') || el.getAttribute('placeholder') || '').replace(/\\s*[\\-–—]+\\s*Select\\s*[\\-–—]*\\s*$/i, '').trim();
                let label = rawAria;
                const ariaLabelledBy = el.getAttribute('aria-labelledby');
                if (!label && ariaLabelledBy) {
                    label = ariaLabelledBy
                        .split(/\\s+/)
                        .map(id => document.getElementById(id)?.innerText || '')
                        .join(' ')
                        .trim();
                }
                if (isSelectPlaceholder(label)) label = '';
                if (el.id) {
                    const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                    if (l && !isSelectPlaceholder(l.innerText)) label = l.innerText.trim() || label;
                }
                const wrap = el.closest('[data-testid="field"]') || el.closest('label, .field, [class*="form-group"], [data-ui], [class*="fab-FormRow"], [class*="FormField"], [class*="fab-Select"]') || el.closest('[class*="field"]');
                const searchScopes = [wrap, wrap ? wrap.parentElement : null].filter(Boolean);
                for (const scope of searchScopes) {
                    if (label) break;
                    const cands = Array.from(scope.querySelectorAll('label, p, [data-testid="label"], [class*="label"], [class*="Label"]'));
                    for (const c of cands) {
                        if (el.contains(c)) continue;
                        const t = (c.innerText || '').trim();
                        if (t && !isSelectPlaceholder(t)) {
                            label = t;
                            break;
                        }
                    }
                    if (!label) {
                        const firstLine = (scope.innerText || '').replace(/\\s*[\\-–—]*Select[\\-–—\\.]*\\s*$/i, '').split('\\n')[0].trim();
                        if (firstLine && !isSelectPlaceholder(firstLine)) label = firstLine;
                    }
                }
                const isSingleFieldWrap = wrap && wrap.querySelectorAll('input:not([type="hidden"]), textarea, select, button[aria-haspopup="listbox"]').length <= 1;
                const wrapText = isSingleFieldWrap ? (wrap.innerText || '') : '';
                const hiddenSelect = isListboxBtn && wrap ? wrap.querySelector('select') : null;
                const opts = el.tagName === 'SELECT'
                    ? Array.from(el.options).map(o => o.text.trim()).filter(Boolean)
                    : (hiddenSelect ? Array.from(hiddenSelect.options).map(o => o.text.trim()).filter(t => t && !isSelectPlaceholder(t)) : []);
                return {
                    key,
                    tag: el.tagName.toLowerCase(),
                    type: el.tagName === 'TEXTAREA' ? 'textarea' : (isListboxBtn ? 'select' : (el.getAttribute('type') || 'text')),
                    id: el.id || '',
                    name: el.getAttribute('name') || (hiddenSelect ? hiddenSelect.name : '') || el.getAttribute('data-ui') || el.getAttribute('data-testid') || '',
                    role: isListboxBtn ? 'combobox' : (el.getAttribute('role') || ''),
                    required: el.required || (hiddenSelect && hiddenSelect.required) || el.getAttribute('aria-required') === 'true' || label.includes('*') || wrapText.includes('*'),
                    label: label.replace(/\\s+/g, ' ').trim(),
                    options: opts
                };
            }).filter(Boolean);
        }""")

        for f in dom_fields:
            lbl_low = (f["label"] or "").lower()
            ans = self.qe.answer_question(
                label=f["label"] or f["name"],
                field_type="select" if (f["role"] == "combobox" or f["options"]) else f["type"],
                options=f["options"],
                company=company,
                job_title=job_title,
                required=f["required"],
                field_name=f["name"]
            )
            if not ans:
                continue
            if ans == "__SKIP_REQUIRED_COVER_LETTER__":
                report["status"] = "skipped_cover_letter_required"
                report.setdefault("warnings", []).append(f"Skipped: Required Cover Letter ({f['label']})")
                return
            sel = f"[data-agy-gen-key='{f['key']}']"
            try:
                if f["role"] == "combobox":
                    ok, chosen, _ = self.healer.fill_react_combobox(
                        page, sel, ans, ats, company, f["label"],
                        target_is_guess=getattr(self.qe, "_last_answer_source", "") in GUESS_SOURCES)
                    if ok:
                        report["fields_filled"].append({"field": f["name"] or f["key"], "label": f["label"], "value": chosen, "type": "combobox"})
                elif f["tag"] == "select":
                    page.locator(sel).first.select_option(label=ans, timeout=2000)
                    report["fields_filled"].append({"field": f["name"] or f["key"], "label": f["label"], "value": ans, "type": "select"})
                elif f["type"] == "checkbox":
                    if str(ans).lower() in ("yes", "true", "checked"):
                        page.locator(sel).first.check(force=True)
                        report["fields_filled"].append({"field": f["name"] or f["key"], "label": f["label"], "value": "Checked", "type": "checkbox"})
                elif f["type"] != "radio":
                    loc = page.locator(sel).first
                    self._human_type(page, loc, ans)
                    if "location" in lbl_low or "city" in lbl_low:
                        page.wait_for_timeout(900)
                        opt_loc = page.locator("[role='option'], [data-testid*='option'], ul[role='listbox'] li").first
                        if opt_loc.count() > 0 and opt_loc.is_visible():
                            opt_loc.click()
                            page.wait_for_timeout(300)
                    report["fields_filled"].append({"field": f["name"] or f["key"], "label": f["label"], "value": ans[:100], "type": f["tag"]})
            except Exception:
                pass

        # 3. Handle Rippling / Workable / Generic [role='radiogroup'] and <fieldset> radio blocks
        try:
            rgroups = page.locator("[role='radiogroup'], fieldset:has(input[type='radio'])")
            for r_idx in range(rgroups.count()):
                rg = rgroups.nth(r_idx)
                rg_info = page.evaluate("""(el) => {
                    let label = '';
                    const al = el.getAttribute('aria-labelledby');
                    if (al) {
                        label = al.split(/\\s+/).map(id => document.getElementById(id)?.innerText || '').join(' ').trim();
                    }
                    if (!label) {
                        const leg = el.querySelector('legend');
                        if (leg && leg.innerText.trim()) label = leg.innerText.trim();
                    }

                    // Extract actual radio option labels
                    const radElements = Array.from(el.querySelectorAll("[role='radio'], input[type='radio']"));
                    const options = [];
                    const seen = new Set();
                    for (const r of radElements) {
                        let optText = '';
                        const rAl = r.getAttribute('aria-labelledby');
                        if (rAl) {
                            optText = rAl.split(/\\s+/).map(id => document.getElementById(id)?.innerText || '').join(' ').trim();
                        }
                        if (!optText) {
                            const l = r.closest('label') || (r.id ? document.querySelector(`label[for="${CSS.escape(r.id)}"]`) : null);
                            if (l) optText = l.innerText.trim();
                        }
                        if (!optText) optText = r.innerText.trim();
                        if (!optText) optText = (r.getAttribute('aria-label') || r.value || '').trim();
                        if (optText && !seen.has(optText.toLowerCase())) {
                            seen.add(optText.toLowerCase());
                            options.push(optText);
                        }
                    }

                    // Helper to check if text is just option words like 'Yes', 'No', 'Yes/No'
                    const isPureOptionText = (t) => {
                        if (!t) return true;
                        const stripped = t.replace(/[\\s\\*\\-\\/\n\r\t]/g, '').toLowerCase();
                        return stripped === 'yes' || stripped === 'no' || stripped === 'yesno' || stripped === 'noyes' || stripped === '';
                    };

                    // Search parent container for real question prompt if label is missing or is just options
                    if (!label || isPureOptionText(label)) {
                        label = '';
                        const container = el.closest('[data-testid*="field"], [data-testid*="question"], [class*="question"], [class*="field"], [class*="form-group"], [class*="form-item"], [class*="form-control"], [class*="card"], [class*="sc-"], fieldset') || el.parentElement;
                        if (container) {
                            const candidates = Array.from(container.querySelectorAll('label, legend, [class*="label"], [class*="title"], [class*="header"], [class*="question"], h1, h2, h3, h4, h5, h6, p, strong, span'));
                            for (const cand of candidates) {
                                if (cand.closest("[role='radio'], input[type='radio']") || cand.querySelector("[role='radio'], input[type='radio']")) continue;
                                const txt = (cand.innerText || '').trim();
                                if (txt && txt.length > 2 && txt.length < 350 && !isPureOptionText(txt)) {
                                    label = txt;
                                    break;
                                }
                            }
                            if (!label) {
                                let cText = (container.innerText || '').trim();
                                for (const opt of options) {
                                    if (opt) {
                                        cText = cText.replace(new RegExp(opt.replace(/[.*+?^${}()|[\\]\\\\]/g, '\\\\$&'), 'gi'), ' ');
                                    }
                                }
                                cText = cText.replace(/[\\*\\✱\\n\\r\\t]+/g, ' ').replace(/\\s{2,}/g, ' ').trim();
                                if (cText && cText.length > 3 && !isPureOptionText(cText)) {
                                    label = cText;
                                }
                            }
                        }
                    }

                    // Preceding siblings search
                    if (!label || isPureOptionText(label)) {
                        let cur = el;
                        for (let depth = 0; depth < 5 && cur && cur !== document.body; depth++) {
                            let sib = cur.previousElementSibling;
                            while (sib) {
                                const sibText = (sib.innerText || '').trim();
                                if (sibText && sibText.length < 350 && !isPureOptionText(sibText)) {
                                    label = sibText;
                                    break;
                                }
                                sib = sib.previousElementSibling;
                            }
                            if (label) break;
                            cur = cur.parentElement;
                        }
                    }

                    return { label, options };
                }""", rg.element_handle())

                rg_text = rg_info.get("label") or ""
                rg_opts = rg_info.get("options") or ["Yes", "No"]

                # Python-side fallback: if label is still degraded or contains only option text
                if not rg_text or re.match(r"^(?:yes|no|select|option|\s|\*|\/|-)+$", rg_text, re.I):
                    try:
                        p_loc = rg.locator("xpath=ancestor::*[contains(@class, 'question') or contains(@class, 'field') or contains(@class, 'form-group') or contains(@data-testid, 'question') or contains(@data-testid, 'field') or self::fieldset][1]")
                        if p_loc.count() == 0:
                            p_loc = rg.locator("xpath=..")
                        p_raw = p_loc.inner_text(timeout=800)
                        for opt in rg_opts:
                            p_raw = re.sub(re.escape(opt), " ", p_raw, flags=re.I)
                        p_clean = re.sub(r"[\*\✱\n\r\t]+", " ", p_raw).strip()
                        if len(p_clean) > 3 and not re.match(r"^(?:yes|no|\s)+$", p_clean, re.I):
                            rg_text = p_clean
                    except Exception:
                        pass

                ans = self.qe.answer_question(rg_text, "radio", rg_opts, company, job_title, required=True)
                if ans:
                    # filter(has_text=) instead of :has-text('...') so answers with apostrophes don't break the selector.
                    r_opt = rg.locator("[role='radio'], label").filter(has_text=ans).or_(
                        rg.locator(f"[data-value={json.dumps(ans.lower(), ensure_ascii=False)}]")
                    ).first
                    if r_opt.count() > 0 and r_opt.is_visible():
                        r_opt.click()
                        report["fields_filled"].append({"field": f"radiogroup_{r_idx}", "label": rg_text[:60], "value": ans, "type": "radio"})
                    else:
                        # Fallback: click first matching radio by text or value
                        r_sub = rg.locator("*").filter(has_text=ans).last
                        if r_sub.count() > 0 and r_sub.is_visible():
                            r_sub.click()
                            report["fields_filled"].append({"field": f"radiogroup_{r_idx}", "label": rg_text[:60], "value": ans, "type": "radio"})
        except Exception:
            pass

        report["status"] = "staged_ready"

    _REVIEW_SKIP_LABELS = re.compile(
        r"^(?:legal |full |first |last |preferred (?:first )?)?name|^e-?mail|^phone|^resume|^cv\b|linkedin|github|website|portfolio|"
        r"^location|^country|^address|^city|^state\b|^zip|^postal|^current (?:company|location)", re.I)

    def _review_answers_before_submit(self, page: Page, ats: str, company: str, job_title: str, report: Dict[str, Any]) -> None:
        """Last check before Submit: keyword rules + the local 7B model read this form's questions and answers and
        correct what they agree is wrong (see answer_review.py). Never waits for a person; never raises."""
        try:
            self._review_answers_before_submit_inner(page, ats, company, job_title, report)
        except Exception as e:
            report.setdefault("warnings", []).append(f"Answer review failed: {str(e)[:120]}")

    def _review_answers_before_submit_inner(self, page: Page, ats: str, company: str, job_title: str, report: Dict[str, Any]) -> None:
        try:
            import importlib
            import answer_audit
            import answer_review
            importlib.reload(answer_audit)
            importlib.reload(answer_review)
        except Exception as e:
            report.setdefault("warnings", []).append(f"Answer review unavailable: {e}")
            return
        from workday_filler import WorkdayFiller
        items: List[Dict[str, Any]] = []
        for f in report.get("fields_filled") or []:
            ftype, field = str(f.get("type") or ""), str(f.get("field") or "")
            label, value = str(f.get("label") or "").strip(), str(f.get("value") or "").strip()
            if not label or not value or ftype in ("file", "checkbox", "location", "auth") or self._REVIEW_SKIP_LABELS.search(label):
                continue
            it: Dict[str, Any] = {"label": label, "value": value, "report_label": f.get("label"), "type": ftype, "field": field,
                                  "ftype": "select" if ftype in ("combobox", "select", "radio", "button_pair") else ("textarea" if ftype == "textarea" or len(value) > 120 else "text")}
            if ats == "greenhouse" and ftype == "combobox" and field:
                sel = f"[id=\"{field}\"]"
                it["selector"] = sel
                it["load_options"] = (lambda sel=sel: self._read_react_select_options(page, sel))
            elif ats == "greenhouse" and ftype in ("input", "textarea", "text", "select") and field:
                it["selector"] = f"[id=\"{field}\"], [name=\"{field}\"]"
            elif ats == "lever" and ftype == "radio" and field:
                it["options"] = page.evaluate("""(n) => Array.from(document.querySelectorAll(`input[type="radio"][name="${CSS.escape(n)}"]`))
                    .map(r => ((r.closest('label') && r.closest('label').innerText) || r.value || '').trim()).filter(Boolean)""", field) or None
            elif ats == "ashby" and ftype == "button_pair" and field.startswith("ashby_yesno_"):
                it["options"] = ["Yes", "No"]
            items.append(it)

        src_by_label = {}
        for e in getattr(self.qe, "answer_log", None) or []:
            if isinstance(e, dict) and e.get("label"):
                src_by_label[str(e["label"]).strip()[:75].lower()] = str(e.get("source") or "")
        for it in items:
            it["source"] = src_by_label.get(it["label"][:75].lower(), "")

        def apply_fn(it: Dict[str, Any], new: str) -> bool:
            ftype, field = it["type"], it["field"]
            if ats == "greenhouse" and it.get("selector") and ftype == "combobox":
                return self._pick_react_select_exact(page, it["selector"], new)
            if ats == "greenhouse" and it.get("selector"):
                loc = page.locator(it["selector"]).first
                if loc.count() == 0:
                    return False
                if loc.evaluate("e => e.tagName") == "SELECT":
                    loc.select_option(label=new)
                else:
                    WorkdayFiller._human_type(page, loc, new)
                return True
            if ats == "lever" and ftype == "radio" and field:
                return bool(page.evaluate("""({n, t}) => {
                    const tl = t.trim().toLowerCase();
                    const r = Array.from(document.querySelectorAll(`input[type="radio"][name="${CSS.escape(n)}"]`))
                        .find(r => ((r.closest('label') && r.closest('label').innerText) || r.value || '').trim().toLowerCase() === tl);
                    if (!r) return false; r.click(); return r.checked; }""", {"n": field, "t": new}))
            if ats == "ashby" and ftype == "button_pair" and field.startswith("ashby_yesno_"):
                idx = field.rsplit("_", 1)[-1]
                btn = page.locator(f"[data-agy-entry-idx='{idx}'] button", has_text=re.compile(f"^{re.escape(new)}$", re.I)).first
                if btn.count() == 0:
                    return False
                WorkdayFiller._human_click(page, btn)
                return True
            return False  # other kinds: reviewed and logged, not changed

        try:
            summary = answer_review.review_and_fix(items, apply_fn, self.qe, report, company, job_title)
            if summary.get("changed"):
                page.wait_for_timeout(400)
        except Exception as e:
            report.setdefault("warnings", []).append(f"Answer review failed: {str(e)[:120]}")

    @staticmethod
    def _pick_react_select_exact(page: Page, selector: str, text: str) -> bool:
        """Clicks exactly this option in a Greenhouse react-select (no fallback to another option); True when it shows."""
        from workday_filler import WorkdayFiller
        loc = page.locator(selector).first
        if loc.count() == 0:
            return False
        WorkdayFiller._human_click(page, loc)
        page.wait_for_timeout(350)
        opt = page.locator(".select__menu .select__option, [role='listbox'] [role='option']").filter(
            has_text=re.compile(r"^\s*" + re.escape(text.strip()) + r"\s*$")).first
        if opt.count() == 0:
            page.keyboard.press("Escape")
            return False
        WorkdayFiller._human_click(page, opt)
        page.wait_for_timeout(300)
        shown = page.evaluate("""(sel) => { const el = document.querySelector(sel); if (!el) return '';
            const c = el.closest('.select__control') || el.closest('[class*="select__"]') || el.parentElement;
            const v = c && (c.querySelector('.select__single-value') || c.querySelector('[class*="singleValue"]'));
            return v ? v.innerText.trim() : ''; }""", selector) or ""
        return shown.strip().lower() == text.strip().lower()

    @staticmethod
    def _read_react_select_options(page: Page, selector: str) -> List[str]:
        """Opens a Greenhouse react-select just long enough to read its choices."""
        try:
            loc = page.locator(selector).first
            if loc.count() == 0:
                return []
            loc.click(timeout=2000)
            page.wait_for_timeout(350)
            opts = page.evaluate("""() => Array.from(document.querySelectorAll('.select__menu .select__option, [role="listbox"] [role="option"]'))
                .filter(o => o.offsetParent !== null).map(o => (o.innerText || '').trim()).filter(Boolean)""") or []
            page.keyboard.press("Escape")
            return opts[:60]
        except Exception:
            try:
                page.keyboard.press("Escape")
            except Exception:
                pass
            return []

    def _attempt_live_submit(self, page: Page, report: Dict[str, Any], submit_locator=None) -> None:
        """
        Submits the populated form in the browser window when dry_run=False.
        Ignores passive corner badges (e.g. 256x60 reCAPTCHA v3 anchor) and only
        pauses if an active challenge popup (bframe > 250px tall) is blocking.
        When running in a visible Chrome window (headless=False), if an 8-digit email
        security code or user action is requested after clicking Submit, keeps the
        window open so the user can complete it live.
        """
        active_challenge_popup = page.evaluate("""() => {
            const frames = Array.from(document.querySelectorAll('iframe[src*="bframe"], iframe[src*="hcaptcha.com/captcha"]'));
            return frames.some(f => {
                const r = f.getBoundingClientRect();
                return r.width > 200 && r.height > 250 && f.offsetParent !== null;
            });
        }""")
        if active_challenge_popup:
            report["captcha_detected"] = True
            report["status"] = "staged_captcha_gate"
            if not self.headless and getattr(self, "supervised", False):
                self._wait_for_human_or_confirmation(page, report, max_wait_sec=120)
            return

        submit_btn = submit_locator if submit_locator is not None else page.locator(
            "button.ashby-application-form-submit-button, "
            "button#submit_app, "
            "[data-test='footer-submit'], "
            "[data-test='footer-next'], "
            "button:has-text('Submit Application'), "
            "button:has-text('Submit application'), "
            "input[type='submit'], "
            "button[type='submit']:not(:has-text('Upload')):not(:has-text('Yes')):not(:has-text('No'))"
        )
        # Use the first VISIBLE match: Lever puts a hidden #hcaptchaSubmitBtn ahead of the real button,
        # and taking .first blindly made every Lever job silently fall into the 10-minute human wait.
        _visible_btn = None
        try:
            for _i in range(min(submit_btn.count(), 12)):
                _cand = submit_btn.nth(_i)
                if _cand.is_visible():
                    _visible_btn = _cand
                    break
        except Exception:
            _visible_btn = None
        if _visible_btn is None:
            report.setdefault("warnings", []).append("No visible submit button found; left for you to submit.")
        submit_btn = _visible_btn if _visible_btn is not None else submit_btn.first
        if submit_btn.count() > 0 and submit_btn.is_visible():
            if submit_btn.get_attribute("aria-disabled") == "true" or submit_btn.get_attribute("data-disabled") == "true" or not submit_btn.is_enabled():
                report["status"] = "staged_ready"
                return
            # Pre-submit human reading/mouse entropy so reCAPTCHA v3 registers natural review dwell time before click
            self._simulate_human_reading(page)
            try:
                page.evaluate("""() => {
                    document.querySelectorAll('#joveo-web-widget-container, #joveo-web-widget, iframe[title="Chatbot"], [class*="joveo-widget"]').forEach(e => e.remove());
                }""")
            except Exception:
                pass
            submit_btn.scroll_into_view_if_needed(timeout=2000)
            page.wait_for_timeout(450)
            try:
                box = submit_btn.bounding_box(timeout=1500)
                if box:
                    page.mouse.move(box["x"] + box["width"] * 0.5, box["y"] + box["height"] * 0.5, steps=22)
                    page.wait_for_timeout(180)
            except Exception:
                pass
            try:
                submit_btn.click(timeout=5000)
            except Exception:
                page.evaluate("""() => {
                    const b = document.querySelector('[data-test="footer-submit"], oc-button[data-test="footer-submit"], [data-test="footer-next"], oc-button[data-test="footer-next"]');
                    if (b) ((b.shadowRoot && b.shadowRoot.querySelector('button')) || b).click();
                }""")
            page.wait_for_timeout(4000)

            if self._check_is_submitted(page):
                report["status"] = "submitted"
                if not self.headless:
                    page.wait_for_timeout(2500)
                return

            def _detect_rate_limit_or_duplicate() -> Optional[Tuple[str, str]]:
                try:
                    b_txt = (page.locator("body").inner_text() or "").lower()
                    for lim_phrase in (
                        "may not apply more than",
                        "cannot apply more than",
                        "reached the application limit",
                        "reached our application limit",
                        "exceeded the application limit",
                        "application limit reached",
                        "maximum number of applications",
                        "too many applications",
                        "exceeded the maximum number of applications",
                    ):
                        if lim_phrase in b_txt:
                            return "rate_limited", f"ATS candidate application rate limit reached ('{lim_phrase}')."
                    for dup_phrase in (
                        "you have already applied",
                        "already submitted an application",
                        "already applied for this job",
                        "already applied to this job",
                        "already applied to this position",
                    ):
                        if dup_phrase in b_txt:
                            return "already_applied", f"ATS indicates candidate already applied ('{dup_phrase}')."
                except Exception:
                    pass
                return None

            lim_or_dup = _detect_rate_limit_or_duplicate()
            if lim_or_dup:
                st_code, msg = lim_or_dup
                report["status"] = st_code
                report.setdefault("warnings", []).append(msg)
                if msg not in report["errors"]:
                    report["errors"].append(msg)
                return

            body_txt = (page.locator("body").inner_text() or "").lower()
            if any(k in body_txt for k in ("security code", "verification code", "sent a code to your email", "enter the 8-character")):
                report["status"] = "needs_email_code"
                return

            # Clicking Submit can pop an hCaptcha/reCAPTCHA puzzle (Lever): that needs you, not field healing.
            try:
                if page.evaluate("""() => Array.from(document.querySelectorAll('iframe[src*="bframe"], iframe[src*="hcaptcha.com/captcha"]')).some(f => {
                        const r = f.getBoundingClientRect(); return r.width > 200 && r.height > 250 && f.offsetParent !== null; })"""):
                    report["captcha_detected"] = True
                    report["status"] = "staged_captcha_gate"
                    return
            except Exception:
                pass

            # If still on the form after clicking Submit, run up to 2 active Vision + DOM Self-Healing passes
            # (handles both inline field errors AND top-of-page error banners) BEFORE returning to apply_to_job's screenshot & single human wait!
            report["status"] = "validation_blocked"
            for _heal_pass in range(2):
                try:
                    from ollama_helper import heal_unfilled_or_error_fields_with_vision
                    sr_added = self._sr_ensure_section_entries(page, report) if report.get("ats") == "smartrecruiters" else 0
                    fixed = sr_added + heal_unfilled_or_error_fields_with_vision(
                        page,
                        report.get("company", ""),
                        report.get("job_title", ""),
                        report.get("ats", ""),
                        self.qe,
                        self.healer,
                        report,
                    )
                    if fixed <= 0:
                        break
                    if submit_btn.count() > 0 and submit_btn.is_visible() and submit_btn.is_enabled():
                        submit_btn.scroll_into_view_if_needed(timeout=2000)
                        submit_btn.click(timeout=5000)
                        page.wait_for_timeout(3500)
                        if self._check_is_submitted(page):
                            report["status"] = "submitted"
                            if not self.headless:
                                page.wait_for_timeout(2000)
                            return
                        lim_or_dup_retry = _detect_rate_limit_or_duplicate()
                        if lim_or_dup_retry:
                            st_code, msg = lim_or_dup_retry
                            report["status"] = st_code
                            report.setdefault("warnings", []).append(msg)
                            if msg not in report["errors"]:
                                report["errors"].append(msg)
                            return
                        b_after = (page.locator("body").inner_text() or "").lower()
                        if any(k in b_after for k in ("security code", "verification code", "sent a code to your email", "enter the 8-character")):
                            report["status"] = "needs_email_code"
                            return
                except Exception:
                    break

    def _flush_human_edits(self, page, report: Dict[str, Any]) -> None:
        """Saves fields you edited by hand during review as learned answers.
        record_learned_answer() refuses to save when the last machine answer came from Ollama,
        so mark these as human-sourced; otherwise your corrections would be silently dropped."""
        try:
            human_edits = page.evaluate("""() => {
                const items = window.__agyHumanEdits || [];
                window.__agyHumanEdits = [];
                return items;
            }""")
        except Exception:
            return
        prev_source = getattr(self.qe, "_last_answer_source", "")
        self.qe._last_answer_source = "human"
        try:
            for he in (human_edits or []):
                report.setdefault("human_edits", []).append({"label": he.get("label", ""), "value": he.get("value", "")})
                try:
                    self.qe.record_learned_answer(
                        label=he.get("label", ""),
                        answer=he.get("value", ""),
                        company=report.get("company", ""),
                        field_type=he.get("field_type", "text"),
                    )
                except Exception:
                    pass
        finally:
            self.qe._last_answer_source = prev_source

    @staticmethod
    def _check_is_submitted(page: Page) -> bool:
        try:
            if page.locator(
                "[data-automation-id='thankYouMessage'], "
                "[data-automation-id='applicationSubmitted'], "
                ".ashby-application-form-success-container, "
                "[class*='application-form-success']"
            ).count() > 0:
                return True
            body_txt = (page.locator("body").inner_text() or "").lower()
            u = (page.url or "").lower()
            if "confirmation" in u or "thank" in u:
                return True
            if any(k in body_txt for k in (
                "thank you for applying",
                "thank you for your application",
                "application has been submitted",
                "was successfully submitted",
                "successfully submitted",
                "submitted successfully",
                "application received",
                "we have received your application",
                "we've received your application",
                "thanks for applying",
                "your application has been received",
                "congratulations",
                "you've applied",
                "application submitted",
            )):
                return True
            # Structural confirmation check (catches custom Ashby/ATS success copy like Veho's "Success / Package received"):
            # Form inputs & submit button are gone AND a visible "success" confirmation references the application.
            if "ashbyhq.com" in u or ("success" in body_txt and "application" in body_txt):
                has_active_form = page.locator(
                    "button.ashby-application-form-submit-button, "
                    "button[type='submit']:visible, "
                    "input[type='email']:visible, "
                    "input[name='_systemfield_name']:visible"
                ).count() > 0
                if not has_active_form and "success" in body_txt and any(
                    w in body_txt for w in ("your application", "application is", "application has", "received")
                ):
                    return True
            return False
        except Exception:
            return False

    def _wait_for_human_or_confirmation(self, page: Page, report: Dict[str, Any], max_wait_sec: int = 600) -> None:
        """Amazon (you press Submit): never injects codes or presses Submit, and counts as submitted only on Amazon's
        own thank-you page (its applications dashboard also says "Application submitted")."""
        self._wait_for_human_or_confirmation_impl(page, report, max_wait_sec)
        if report.get("ats") == "amazon" and report.get("status") == "submitted":
            import amazon_filler
            if page.is_closed() or not amazon_filler.confirmed(page):
                report["status"] = "staged_ready"
                report.setdefault("warnings", []).append("Amazon submission not confirmed by a thank-you page; mark it applied yourself if you sent it.")

    def _wait_for_human_or_confirmation_impl(self, page: Page, report: Dict[str, Any], max_wait_sec: int = 600) -> None:
        """
        Polls for up to max_wait_sec when Greenhouse asks for an 8-character email verification code.
        Supports THREE ways to complete the code (works both interactively and overnight):
        1. Automatic Gmail Poll (IMAP via GMAIL_APP_PASSWORD or Google Apps Script webhook every 4s).
        2. User enters the code via Career Radar UI / pending_security_code.txt.
        3. User types/pastes the code directly in the open Chrome window on their screen.
        """
        code_file = os.path.join(LOGS_DIR, "pending_security_code.txt")
        abort_sig_file = os.path.join(LOGS_DIR, "abort_previous_wait.signal")
        supervised = getattr(self, "supervised", False)
        if supervised:
            _notify_needs_human(report, max_wait_sec)
        # Clear any stale code file from prior run
        if os.path.exists(code_file):
            try:
                os.remove(code_file)
            except Exception:
                pass

        # Focus & scroll to the security code input box so it's front-and-center in the visible window
        try:
            sec_input = page.locator("input[id*='security'], input[name*='security'], input[aria-label*='Security'], .security-code input").first
            if sec_input.count() > 0:
                sec_input.scroll_into_view_if_needed(timeout=2000)
                sec_input.focus()
        except Exception:
            pass

        # Attach a live DOM change listener while the form is mounted so any human field edits are captured BEFORE post-submit navigation!
        try:
            page.evaluate("""() => {
                if (window.__agyHumanListenerAttached) return;
                window.__agyHumanListenerAttached = true;
                window.__agyHumanEdits = window.__agyHumanEdits || [];
                const recordEdit = (e) => {
                    const el = e.target;
                    if (!el || !['INPUT', 'SELECT', 'TEXTAREA'].includes(el.tagName)) return;
                    if (el.type === 'hidden' || el.type === 'file' || el.type === 'password' || el.type === 'submit') return;
                    const val = el.tagName === 'SELECT'
                        ? (el.selectedOptions?.[0]?.text || el.value || '').trim()
                        : (el.type === 'checkbox' || el.type === 'radio' ? (el.closest('label')?.innerText || el.value || '').trim() : (el.value || '').trim());
                    if (!val) return;
                    const wrap = el.closest('[data-automation-id^="formField-"], [data-testid="field"], .field, .application-question, .ashby-application-form-field-entry, fieldset, [class*="form-group"]') || el.parentElement;
                    const lblNode = (el.id ? document.querySelector(`label[for="${CSS.escape(el.id)}"]`) : null) || (wrap ? wrap.querySelector('label, legend, .text, [class*="label"]') : null);
                    const label = (lblNode ? lblNode.innerText : (el.getAttribute('aria-label') || el.name || '')).replace(/\\s+/g, ' ').trim();
                    if (label && label.length >= 3) {
                        window.__agyHumanEdits.push({
                            label: label.slice(0, 140),
                            value: val.slice(0, 140),
                            field_type: el.tagName.toLowerCase()
                        });
                    }
                };
                document.addEventListener('change', recordEdit, true);
            }""")
        except Exception:
            pass

        you_submit = report.get("ats") == "amazon"  # never press Submit or inject codes for you
        import amazon_filler as _amz
        blocked = blocked_field_keys(page) if report.get("status") == "validation_blocked" and not you_submit else []
        filled_polls, auto_resubmits, last_sig = 0, 0, None
        for elapsed in range(max_wait_sec):
            if page.is_closed():
                break
            # Auto-apply never waits on you: ~20 s covers the automatic self-heal retries below (at 3 s and 12 s);
            # an emailed security code gets up to 2 minutes because it is fetched from Gmail automatically.
            if not supervised and elapsed >= (120 if report.get("status") == "needs_email_code" else 20):
                if report.get("status") not in ("submitted",):
                    report.setdefault("warnings", []).append("Stuck: left in Staged for you (auto-apply does not wait).")
                break
            # You filled the fields the form flagged but didn't press Submit: press it for you (max 3 times).
            if blocked and auto_resubmits < 3:
                st = blocked_fields_state(page, blocked)
                # filled, cursor out of the box, and unchanged for 3 polls in a row: they've finished
                if st.get("filled") and not st.get("editing") and st.get("sig") == last_sig:
                    filled_polls += 1
                else:
                    filled_polls = 0
                last_sig = st.get("sig")
                if filled_polls >= 3:
                    filled_polls = 0
                    auto_resubmits += 1
                    try:
                        self._flush_human_edits(page, report)
                        sub_btn = page.locator(SUBMIT_BUTTON_SELECTOR).first
                        if sub_btn.count() > 0 and sub_btn.is_visible() and sub_btn.is_enabled():
                            WorkdayFiller._human_click(page, sub_btn)
                            report.setdefault("warnings", []).append("You fixed the flagged fields; pressed Submit for you.")
                            page.wait_for_timeout(3500)
                            if self._check_is_submitted(page):
                                report["status"] = "submitted"
                                break
                        blocked = blocked_field_keys(page)  # anything still flagged after the resubmit
                    except Exception:
                        pass
            if os.path.exists(abort_sig_file):
                try:
                    os.remove(abort_sig_file)
                except Exception:
                    pass
                break

            # Flush any live human-edited fields captured while the form is mounted through record_learned_answer()
            if elapsed % 2 == 1:
                self._flush_human_edits(page, report)
            if (_amz.confirmed(page) if you_submit else self._check_is_submitted(page)):
                report["status"] = "submitted"
                try:
                    page.wait_for_timeout(2500)
                except Exception:
                    pass
                break

            # Dynamically detect if the page transitioned to a Greenhouse / ATS security code challenge at any point
            if not you_submit and report.get("status") != "needs_email_code" and elapsed % 3 == 0:
                try:
                    b_low = (page.locator("body").inner_text() or "").lower()
                    # Employer-side application caps ("we limit the number of applications... reached this limit"): no human can fix these
                    if re.search(r"limit the number of applications|reached (?:this|the|your) (?:application )?limit|maximum number of applications|too many applications", b_low):
                        report["status"] = "application_limit_reached"
                        report["errors"].append("Employer application limit reached for this company; not submitted.")
                        break
                    if any(k in b_low for k in ("security code", "verification code", "sent a code to your email", "paste this code")):
                        report["status"] = "needs_email_code"
                except Exception:
                    pass

            # Self-Unsticking Retry: If status is validation_blocked, attempt one extra Vision + DOM self-heal pass and re-click Submit if any field was fixed or if human resolved the error
            if not you_submit and report.get("status") == "validation_blocked" and elapsed in (3, 12):
                try:
                    from ollama_helper import heal_unfilled_or_error_fields_with_vision
                    fixed_now = heal_unfilled_or_error_fields_with_vision(
                        page,
                        report.get("company", ""),
                        report.get("job_title", ""),
                        report.get("ats", ""),
                        self.qe,
                        self.healer,
                        report,
                    )
                    if fixed_now > 0:
                        sub_btn = page.locator(
                            "button.ashby-application-form-submit-button, button#submit_app, [data-test='footer-submit'], "
                            "button:has-text('Submit Application'), button:has-text('Submit application'), input[type='submit'], "
                            "button[type='submit']:not(:has-text('Upload')):not(:has-text('Yes')):not(:has-text('No'))"
                        ).first
                        if sub_btn.count() > 0 and sub_btn.is_visible() and sub_btn.is_enabled():
                            sub_btn.scroll_into_view_if_needed(timeout=2000)
                            sub_btn.click(timeout=5000)
                            page.wait_for_timeout(3500)
                            if self._check_is_submitted(page):
                                report["status"] = "submitted"
                                break
                except Exception:
                    pass

            # 1. Automatic Gmail cascade every 4 seconds (after 5s initial arrival delay):
            #    Primary: Official Gmail Plugin OAuth CLI -> Fallback 1: Apps Script -> Fallback 2: IMAP App Password
            if not you_submit and report.get("status") == "needs_email_code" and elapsed >= 5 and elapsed % 4 == 1:
                try:
                    auto_code = (
                        fetch_greenhouse_code_via_gmail_cli()
                        or fetch_greenhouse_code_via_apps_script()
                        or fetch_greenhouse_code_via_imap()
                    )
                    if auto_code and len(auto_code) >= 6:
                        mark_code_used(auto_code)
                        self._inject_security_code_and_submit(page, auto_code)
                        page.wait_for_timeout(4000)
                        if self._check_is_submitted(page):
                            report["status"] = "submitted"
                            page.wait_for_timeout(2500)
                            break
                except Exception:
                    pass

            # 2. Check if a security code was supplied via pending_security_code.txt (UI or chat bridge)
            if not you_submit and os.path.exists(code_file):
                try:
                    with open(code_file, "r", encoding="utf-8") as cf:
                        code_val = cf.read().strip()
                    os.remove(code_file)
                    if code_val and len(code_val) >= 6:
                        mark_code_used(code_val)
                        self._inject_security_code_and_submit(page, code_val)
                        page.wait_for_timeout(4000)
                        if self._check_is_submitted(page):
                            report["status"] = "submitted"
                            page.wait_for_timeout(2500)
                            break
                except Exception:
                    pass

            try:
                page.wait_for_timeout(1000)
            except Exception:
                break
        if blocked:
            clear_tags(page)

    @staticmethod
    def _inject_security_code_and_submit(page: Page, code_val: str) -> None:
        """
        Types the 8-character Greenhouse security code into the verification boxes and clicks Submit.
        """
        clean_code = re.sub(r"\s+", "", code_val)
        # Find the security code input(s)
        sec_inputs = page.locator("input[id*='security'], input[name*='security'], input[aria-label*='security' i], input[aria-label*='verification' i], input[maxlength='1']")
        if sec_inputs.count() >= 6:
            # 8 individual 1-char boxes: click first box and type sequentially
            first_box = sec_inputs.first
            first_box.scroll_into_view_if_needed(timeout=2000)
            first_box.click(force=True)
            page.keyboard.type(clean_code, delay=60)
        elif sec_inputs.count() > 0:
            box = sec_inputs.first
            box.scroll_into_view_if_needed(timeout=2000)
            box.fill(clean_code)

        page.wait_for_timeout(500)
        submit_btn = page.locator("button[type='submit'], input[type='submit'], button#submit_app").first
        if submit_btn.count() > 0 and submit_btn.is_visible():
            submit_btn.click(timeout=5000)

    @staticmethod
    def _highlight_filled_elements(page: Page) -> None:
        """
        Adds a clean green visual verification border around all populated inputs/textareas/selects
        before capturing the staging screenshot.
        """
        try:
            page.evaluate("""() => {
                const els = Array.from(document.querySelectorAll('input, textarea, select, .select__control'));
                els.forEach(el => {
                    if (el.value || el.checked || el.classList.contains('select__control')) {
                        el.style.outline = '2px solid #10b981';
                        el.style.outlineOffset = '1px';
                    }
                });
            }""")
        except Exception:
            pass

    def _upload_resume_once(self, page: Page, resume_path: str, report: Dict[str, Any]) -> bool:
        """Upload the resume to the first eligible file input only (never to cover letter, avatar or
        extra-document slots). Returns True if a required cover-letter upload was found."""
        has_required_cover_letter = False
        resume_uploaded = False
        try:
            file_inps = page.locator("input[type='file']")
            for idx in range(file_inps.count()):
                fi = file_inps.nth(idx)
                fid = (fi.get_attribute("id") or "") + " " + (fi.get_attribute("name") or "") + " " + (fi.get_attribute("data-ui") or "") + " " + (fi.get_attribute("data-testid") or "")
                if "avatar" in fid.lower() or "photo" in fid.lower():
                    continue
                if "cover" in fid.lower():
                    is_req_cov = page.evaluate("""(el) => {
                        const w = el.closest('[data-testid="field"], .field, label');
                        return w ? (w.innerText || '').includes('*') : false;
                    }""", fi.element_handle())
                    if is_req_cov:
                        has_required_cover_letter = True
                    continue
                if resume_uploaded:
                    continue  # keep scanning for a required cover letter, but upload the resume only once
                self._human_upload_file(page, fi, resume_path)
                page.wait_for_timeout(2000)
                resume_uploaded = True
                report["fields_filled"].append({
                    "field": "resume",
                    "label": "Resume/CV",
                    "value": os.path.basename(resume_path),
                    "type": "file"
                })
        except Exception:
            pass
        return has_required_cover_letter

    @staticmethod
    def _append_run_history(report: Dict[str, Any]) -> None:
        history_path = os.path.join(LOGS_DIR, "run_history.json")
        history = load_json(history_path, [])
        if not isinstance(history, list):
            history = []
        history.append(report)
        atomic_write_json(history_path, history[-200:])
        try:
            import apply_events
            apply_events.record("run", ts=report.get("timestamp"), company=report.get("company"), title=report.get("job_title"),
                                ats=report.get("ats"), status=report.get("status"), mode=report.get("mode"),
                                url=report.get("original_url"))
        except Exception:
            pass


