"""amazon.jobs applications, supervised only (owner ruling 2026-12-22).

The owner applies on their EXISTING Amazon jobs account and does the sign-in themselves; Career Radar never types an
Amazon password and never creates an Amazon account. Amazon jobs never go through bulk auto-apply: a run that is
not supervised stops at once and the job waits on the Staged page.

A supervised run (the Staged page's Amazon tab) opens the posting in the applier's Chrome (its profile keeps the
sign-in between runs), presses Apply, waits up to 5 minutes for you to sign in, then walks the form steps: uploads the
resume, answers what the answer engine can, and presses only Continue/Next/Save-and-continue buttons. It never presses
a Submit button. You review and submit in that window; the engine's shared wait detects the confirmation and the job
is marked Applied.

Amazon's form sits behind the sign-in, so this was written before seeing it: the first supervised run records every
step's fields in the run report (fields_filled / skipped) so the form can be learned.
"""
import os
import re
import time
from typing import Any, Callable, Dict, Optional
from urllib.parse import urlparse

AMAZON_HOSTS = ("amazon.jobs", "www.amazon.jobs")
# Since late 2026 amazon.jobs postings open on Amazon A to Z (atoz.amazon) and Apply signs in at atoz-login.amazon.work,
# which takes the Amazon.jobs candidate email (the separate "Amazon work account" button is the employee login: not used).
ATOZ_HOSTS = ("atoz.amazon", "atoz.amazon.work")
SIGN_IN_WAIT_S = 300
MAX_STEPS = 10
_NEXT = re.compile(r"^\s*(continue|next|save (?:and|&) continue|save (?:and|&) next|next step|proceed)\s*$", re.I)
_SUBMIT = re.compile(r"submit", re.I)
_CLOSED = re.compile(r"no longer (?:accepting|available)|job (?:is )?(?:no longer|not) available|job you(?:'|’)re looking for is not available|position (?:has been )?(?:filled|closed)|"
                     r"page (?:you(?:'re| are) looking for )?(?:can(?:no|')t be found|not found)", re.I)


def is_amazon_url(url: str) -> bool:
    host = (urlparse(url or "").hostname or "").lower()
    return host == "amazon.jobs" or host.endswith(".amazon.jobs") or host in ATOZ_HOSTS


def _on_sign_in(page) -> bool:
    """Amazon's sign-in lives on passport.amazon.jobs / account.amazon.jobs (or a password box on the page)."""
    u = (page.url or "").lower()
    host = (urlparse(u).hostname or "").lower()
    try:
        pw = page.locator("input[type=password]:visible").count() > 0
    except Exception:
        pw = False
    if _on_application(page) and not pw:
        return False  # the signed-in applicant pages
    return pw or host.startswith(("passport.", "atoz-login.")) or any(k in urlparse(u).path for k in ("signin", "/login", "authenticate"))


ROLE_RESUME_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "compiled_resumes", "amazon")


def role_id(url: str) -> str:
    """Amazon's job id from an amazon.jobs / A to Z posting URL ("" when absent)."""
    m = re.search(r"/jobs?/(\d{5,})", urlparse(url or "").path or "")
    return m.group(1) if m and is_amazon_url(url) else ""


def role_resume(url: str) -> Optional[str]:
    """The tailored resume built for THIS Amazon role. Resume filenames drop the title after its first comma or dash,
    so ~200 Amazon roles share ~60 names; each build is also kept in compiled_resumes/amazon/<job id>/ and only that
    copy is used (never another role's file of the same name)."""
    rid = role_id(url)
    folder = os.path.join(ROLE_RESUME_DIR, rid) if rid else ""
    if not folder or not os.path.isdir(folder):
        return None
    pdfs = sorted((os.path.join(folder, f) for f in os.listdir(folder) if f.lower().endswith(".pdf")), key=os.path.getmtime)
    pdfs = [p for p in pdfs if os.path.getsize(p) > 1000]
    return pdfs[-1] if pdfs else None


def keep_role_resume(url: str, pdf_path: str) -> Optional[str]:
    """Copies a just-compiled resume into this Amazon role's own folder; returns the copy's path."""
    rid = role_id(url)
    if not rid or not pdf_path or not os.path.exists(pdf_path):
        return None
    import shutil
    folder = os.path.join(ROLE_RESUME_DIR, rid)
    os.makedirs(folder, exist_ok=True)
    dst = os.path.join(folder, os.path.basename(pdf_path))
    shutil.copy2(pdf_path, dst)
    return dst


def _on_application(page) -> bool:
    path = urlparse((page.url or "").lower()).path
    return "/applicant/" in path or "/applications" in path


_APPLY_NAME = re.compile(r"^\s*apply(?: now)?\s*$", re.I)


def _click_apply(page) -> bool:
    """Presses the posting's own Apply / Apply now (exact name: never "Apply filters" or "How to apply"). If it opens a
    new tab, that tab's address is loaded in this page (the engine keeps working on this one) and the tab is closed."""
    for role in ("button", "link"):
        try:
            loc = page.get_by_role(role, name=_APPLY_NAME).first
            if not (loc.count() and loc.is_visible()):
                continue
            before = list(page.context.pages)
            loc.click(timeout=8000)
            page.wait_for_timeout(3000)
            for extra in [pg for pg in page.context.pages if pg not in before]:
                target = extra.url
                extra.close()
                if target and target != "about:blank":
                    page.goto(target, wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_timeout(2500)
            return True
        except Exception:
            continue
    return False


def confirmed(page) -> bool:
    """Amazon's own thank-you page after you press Submit (the applications dashboard also says "Application
    submitted", so that alone never counts)."""
    try:
        if not is_amazon_url(page.url) or _has_submit(page):
            return False
        body = page.locator("body").inner_text(timeout=3000) or ""
    except Exception:
        return False
    return bool(re.search(r"thank(?:s| you) for (?:applying|your application)|we(?:'|’)ve received your application", body, re.I))


def _next_button(page):
    """The visible Continue/Next button of the current step, or None. Never a button whose name says Submit."""
    try:
        for b in page.locator("button:visible, input[type=submit]:visible, [role=button]:visible").all()[:80]:
            name = (b.inner_text(timeout=500) if b.evaluate("e => e.tagName") != "INPUT" else b.get_attribute("value")) or ""
            name = re.sub(r"\s+", " ", name).strip()
            if name and _NEXT.match(name) and not _SUBMIT.search(name):
                return b
    except Exception:
        pass
    return None


def _has_submit(page) -> bool:
    try:
        return page.locator("button:visible:has-text('Submit'), input[type=submit][value*='Submit' i]:visible").count() > 0
    except Exception:
        return False


_RESUME_BTN = re.compile(r"(?:upload|replace|change|update|add|attach)\w*\s+(?:a\s+|new\s+|your\s+)*(?:resume|r[eé]sum[eé]|cv)\b", re.I)
_RESUME_WORD = re.compile(r"r[eé]sum[eé]|\bcv\b|curriculum vitae", re.I)
_RESUME_INPUTS_JS = """() => [...document.querySelectorAll('input[type=file]')].map((el, i) => {
  el.setAttribute('data-cr-amz-file', String(i));
  let t = [el.id, el.name, el.getAttribute('aria-label') || '', el.getAttribute('accept') || ''].join(' ');
  if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) t += ' ' + l.innerText; }
  let n = el; for (let k = 0; k < 4 && n.parentElement; k++) { n = n.parentElement; if ((n.innerText || '').length > 400) break; t += ' ' + (n.innerText || '').slice(0, 400); }
  return {i, text: t.replace(/\\s+/g, ' ').slice(0, 1200)};
})"""


def _shows_file(page, resume_path: str) -> bool:
    """Amazon lists the attached file by name: the upload counts only once the page shows it."""
    stem = os.path.splitext(os.path.basename(resume_path))[0].lower()
    for _ in range(5):
        try:
            if stem in re.sub(r"\s+", " ", page.locator("body").inner_text(timeout=3000) or "").lower():
                return True
        except Exception:
            pass
        page.wait_for_timeout(1000)
    return False


def _set_resume_file(page, resume_path: str) -> bool:
    """Only a file box whose label / surroundings say resume or CV (never "supporting documents" or a bare Upload)."""
    try:
        boxes = page.evaluate(_RESUME_INPUTS_JS) or []
    except Exception:
        return False
    for b in boxes:
        if _RESUME_WORD.search(b.get("text") or "") and not re.search(r"cover letter|transcript|portfolio|photo", b.get("text") or "", re.I):
            try:
                page.locator(f"input[type=file][data-cr-amz-file='{b['i']}']").set_input_files(resume_path)
                page.wait_for_timeout(2500)
                return True
            except Exception:
                continue
    return False


def _swap_resume(page, resume_path: str, report: Dict[str, Any]) -> bool:
    """Puts this role's tailored resume in place of whatever Amazon has saved (a resume file box, or the file chooser
    behind an Upload / Replace resume button) and confirms the page shows its file name."""
    done = _set_resume_file(page, resume_path)
    if not done:
        for role in ("button", "link"):
            try:
                btn = page.get_by_role(role, name=_RESUME_BTN).first
                if not (btn.count() and btn.is_visible()):
                    continue
                try:
                    with page.expect_file_chooser(timeout=5000) as fc:
                        btn.click(timeout=5000)
                    fc.value.set_files(resume_path)
                    page.wait_for_timeout(2500)
                    done = True
                except Exception:
                    page.wait_for_timeout(1000)  # the button may just reveal a file box
                    done = _set_resume_file(page, resume_path)
                break
            except Exception:
                continue
    if not done:
        return False
    if not _shows_file(page, resume_path):
        report.setdefault("warnings", []).append("Tailored resume was sent to Amazon's upload but the page does not show it yet; check it.")
        return False
    report["fields_filled"].append({"field": "resume_file", "label": "Resume (replaced)", "value": os.path.basename(resume_path), "type": "file"})
    return True


def fill_amazon(page, url: str, company: str, job_title: str, resume_path: str, report: Dict[str, Any], universal,
                supervised: bool = False, notify: Optional[Callable[[Dict[str, Any], int], None]] = None) -> None:
    report["ats"] = "amazon"
    if not supervised:
        report["status"] = "custom_auth_wall"
        report["errors"].append("Amazon applications run only with you watching (Staged page, Amazon tab): you sign in, Career Radar fills, you submit.")
        return
    page.goto(url, wait_until="domcontentloaded", timeout=30000)
    try:  # A to Z renders the posting client-side
        page.get_by_test_id("job-detail-page-main").wait_for(timeout=12000)
        page.wait_for_timeout(1500)
    except Exception:
        page.wait_for_timeout(2500)
    report["final_url"] = page.url
    try:
        body = page.locator("body").inner_text(timeout=5000)
    except Exception:
        body = ""
    if _CLOSED.search(body or ""):
        report["status"] = "closed_or_expired"
        report["errors"].append("Amazon posting is no longer available.")
        return
    if not _on_application(page):
        _click_apply(page)
    if _on_sign_in(page):
        report["status"] = "needs_sign_in"
        report.setdefault("warnings", []).append("Waiting for you to sign in to Amazon jobs in the applier window.")
        if notify:
            notify({"status": "needs_sign_in", "company": company}, SIGN_IN_WAIT_S)
        deadline = time.time() + SIGN_IN_WAIT_S
        while time.time() < deadline and not page.is_closed() and _on_sign_in(page):
            page.wait_for_timeout(2000)
        if page.is_closed() or _on_sign_in(page):
            report["status"] = "auth_failed"
            report["errors"].append("Amazon sign-in was not completed within 5 minutes.")
            return
        page.wait_for_timeout(2500)
        if not _on_application(page):
            _click_apply(page)  # some sign-ins land back on the posting
    if not _on_application(page):  # Apply missing or landed somewhere unexpected: never fill the posting page itself
        report["status"] = "lost_link_redirect"
        report["errors"].append(f"Amazon application form not reached (at {page.url[:120]}).")
        return
    report["status"] = "pending"
    uploaded = False
    # Amazon's saved profile (contact, EEO, past answers) is kept: only empty fields are answered, answered radio
    # groups are never changed, and the resume is always swapped for this role's tailored one (owner 2026-12-22).
    universal.keep_saved_answers = True
    try:
        uploaded = _walk_steps(page, company, job_title, resume_path, report, universal)
    finally:
        universal.keep_saved_answers = False
    if not uploaded:
        report["errors"].append("Tailored resume NOT attached: no resume step was found. Replace the resume yourself before submitting.")
        report["status"] = "validation_blocked"
        return
    report["status"] = "staged_ready"
    report.setdefault("warnings", []).append("Amazon form filled with this role's tailored resume; review and press Submit yourself.")


def _warn_saved_resume_choice(page, report) -> None:
    """A step that lists saved resumes as choices keeps its saved pick (saved answers win): say so."""
    try:
        txt = page.evaluate("() => [...document.querySelectorAll('input[type=radio]')].map(r => (r.closest('fieldset,[role=radiogroup],div') || r).innerText || '').join(' ').slice(0, 3000)") or ""
    except Exception:
        return
    if _RESUME_WORD.search(txt):
        w = "A step lists saved resumes to choose from: make sure the tailored one is selected before you submit."
        if w not in report.setdefault("warnings", []):
            report["warnings"].append(w)


def _walk_steps(page, company: str, job_title: str, resume_path: str, report: Dict[str, Any], universal) -> bool:
    uploaded = False
    for step in range(MAX_STEPS):
        report["final_url"] = page.url
        universal._dismiss_overlays_and_cookies(page)
        if not uploaded and resume_path:
            uploaded = _swap_resume(page, resume_path, report)
        _warn_saved_resume_choice(page, report)
        universal._fill_standard_dom_fields(page, company, job_title, report)
        universal._fill_custom_comboboxes(page, company, job_title, report)
        universal._fill_radio_groups(page, company, job_title, report)
        universal._check_consent_boxes(page, company, job_title, report)
        page.wait_for_timeout(600)
        universal._fill_standard_dom_fields(page, company, job_title, report)  # fields revealed by the answers above
        if _has_submit(page):
            break  # the review / final step: you press Submit
        nxt = _next_button(page)
        if nxt is None:
            break
        before = page.url + str(len(page.locator("input, select, textarea").all()))
        try:
            nxt.click(timeout=8000)
        except Exception:
            break
        page.wait_for_timeout(2500)
        if page.url + str(len(page.locator("input, select, textarea").all())) == before:
            # the step did not advance: a required answer is missing; leave it for you
            report.setdefault("warnings", []).append(f"Amazon step {step + 1} did not advance; finish it in the window.")
            break
    return uploaded
