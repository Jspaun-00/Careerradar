"""Eightfold careers portals (Starbucks, Qualcomm, Microsoft) inside the auto-applier.

fill_eightfold() signs in with the saved portal login, uploads the run's resume (the tailored one the app built,
resolved by resume_bridge like every other ATS), answers every dropdown and text question with the answer engine,
checks required acknowledgements the same way the other fillers do, and leaves the final click to the engine's
shared submit step (_attempt_live_submit), which only runs in submit mode.

Eightfold dropdowns are comboboxes whose options live in their own listbox (aria-controls). Options are read from
and clicked inside that listbox only, with checked clicks, so a click can never land on the sticky
"Submit application" bar.
"""
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import eightfold_portal as ef

# careers hosts that run on Eightfold (vanity domains included)
EIGHTFOLD_HOSTS = ("apply.starbucks.com", "starbucks.eightfold.ai", "apply.careers.microsoft.com",
                   "careers.qualcomm.com", "qualcomm.eightfold.ai")
SUBMIT_NAME = re.compile(r"^\s*submit application\s*$", re.I)
_CLOSED = re.compile(r"no longer (?:accepting|available)|position (?:has been )?(?:filled|closed)|job is closed", re.I)

COMBO_JS = """() => [...document.querySelectorAll('input[role=combobox]')].filter(e => e.getBoundingClientRect().width > 0).map((e, i) => {
  e.setAttribute('data-cr-c', String(i));
  const l = document.getElementById((e.getAttribute('aria-labelledby') || '').split(' ')[0]);
  return {i, label: ((l && l.innerText) || e.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').replace(/\\*\\s*$/, '').trim(),
          value: e.value || '', list: e.getAttribute('aria-controls') || '', required: e.getAttribute('aria-required') === 'true'};
})"""

FIELDS_JS = """() => [...document.querySelectorAll('input:not([type=hidden]):not([type=file]):not([role=combobox]), textarea')]
  .filter(e => e.getBoundingClientRect().width > 0).map((e, i) => {
    e.setAttribute('data-cr-f', String(i));
    let label = (e.labels && e.labels[0] && e.labels[0].innerText) || '';
    if (e.type === 'checkbox' && label.trim().length < 20) {
      // a bare "Yes" box: the question is the text of the block around it
      let n = e; for (let k = 0; k < 6 && n.parentElement && (n.innerText || '').length < 40; k++) n = n.parentElement;
      label = n.innerText || label;
    }
    label = label || e.getAttribute('aria-label') || e.placeholder || '';
    return {i, tag: e.tagName.toLowerCase(), type: e.type || '', label: label.replace(/\\s+/g, ' ').replace(/\\*\\s*$/, '').trim().slice(0, 300),
            required: e.required || e.getAttribute('aria-required') === 'true',
            value: e.type === 'checkbox' || e.type === 'radio' ? (e.checked ? 'on' : '') : (e.value || '')};
  })"""


def is_eightfold_url(url: str) -> bool:
    host = (urlparse(url or "").hostname or "").lower()
    return host in EIGHTFOLD_HOSTS or host.endswith(".eightfold.ai")


def apply_url(url: str) -> Optional[str]:
    """The application form for a job page / tracker-resolved link: https://<host>/careers/apply?pid=<id>."""
    u = urlparse(url or "")
    m = re.search(r"[?&]pid=(\d+)", url or "") or re.search(r"/(?:careers/)?job/(\d+)", u.path or "")
    if not m or not u.hostname:
        return None
    return f"https://{u.hostname}/careers/apply?pid={m.group(1)}"


def _company_site(url: str) -> str:
    host = (urlparse(url or "").hostname or "").lower()
    for name in ("starbucks", "microsoft", "qualcomm"):
        if name in host:
            return name
    return host.split(".")[0] or "eightfold"


def _list_options(page, list_id: str):
    lb = page.locator(f"[id='{list_id}'] [role=option]")
    return lb, [t.strip() for t in lb.all_inner_texts() if t.strip()]


def _choose(page, list_id: str, text: str) -> bool:
    lb, opts = _list_options(page, list_id)
    for i, t in enumerate(opts):
        if t.lower() == text.strip().lower():
            lb.nth(i).click(timeout=4000)     # checked click: refuses if anything covers the option
            page.wait_for_timeout(700)
            return True
    return False


def _fill_combos(page, qe, company: str, job_title: str, country: str, report: Dict[str, Any]) -> None:
    for c in page.evaluate(COMBO_JS, isolated_context=False):
        lab = c["label"]
        if not lab:
            continue
        inp = page.locator(f"[data-cr-c='{c['i']}']").first
        try:
            inp.evaluate("e => e.scrollIntoView({block: 'center'})")
            page.wait_for_timeout(300)
            inp.click(timeout=3000)
            page.wait_for_timeout(900)
            _, opts = _list_options(page, c["list"])
            if len(opts) > 40 or not opts:
                # type-ahead list (city, country): narrow it with the profile value first
                seed = country if "country" in lab.lower() else qe.answer_question(lab, "text", None, company=company, job_title=job_title, required=c["required"])
                if seed and seed != "__NEEDS_LIVE_OPTIONS__":
                    inp.fill("")
                    inp.press_sequentially(seed[:25], delay=40)
                    page.wait_for_timeout(1500)
                    _, opts = _list_options(page, c["list"])
            if "country" in lab.lower() and qe.match_option(country, opts):
                ans = country
            else:
                ans = qe.answer_question(lab, "select", opts or None, company=company, job_title=job_title, required=c["required"])
            pick = qe.match_option(ans, opts) if (ans and opts) else None
            if not pick:
                page.keyboard.press("Escape")
                if c["required"] and not c["value"]:
                    report["errors"].append(f"Unanswered required question: {lab[:120]}")
                continue
            if c["value"].strip().lower() == pick.strip().lower():
                page.keyboard.press("Escape")
                continue
            ok = _choose(page, c["list"], pick) and inp.input_value().strip().lower() == pick.strip().lower()
            if ok:
                report["fields_filled"].append({"field": f"ef_combo_{c['i']}", "label": lab[:200], "value": pick, "type": "combobox",
                                                "source": getattr(qe, "_last_answer_source", "")})
            else:
                page.keyboard.press("Escape")
                if c["required"]:
                    report["errors"].append(f"Could not select '{pick[:40]}' for: {lab[:100]}")
        except Exception as e:
            try:
                page.keyboard.press("Escape")
            except Exception:
                pass
            if c["required"] and not c["value"]:
                report["errors"].append(f"{lab[:100]}: {type(e).__name__}")


def _fill_texts_and_acks(page, qe, company: str, job_title: str, report: Dict[str, Any]) -> None:
    for f in page.evaluate(FIELDS_JS, isolated_context=False):
        if f["value"] or not f["label"] or f["type"] in ("radio", "submit", "button"):
            continue
        loc = page.locator(f"[data-cr-f='{f['i']}']").first
        try:
            if f["type"] == "checkbox":
                # same rule as the other fillers: required privacy / terms acknowledgements are checked
                if f["required"] and re.search(r"acknowledge|agree|privacy|terms|certify", f["label"], re.I):
                    loc.check(timeout=3000)
                    report["fields_filled"].append({"field": "consent_checkbox", "label": f["label"][:200], "value": "Checked", "type": "checkbox"})
                continue
            if not f["required"]:
                continue
            ans = qe.answer_question(f["label"], "textarea" if f["tag"] == "textarea" else "text", None,
                                     company=company, job_title=job_title, required=True)
            if ans and ans != "__NEEDS_LIVE_OPTIONS__":
                loc.fill(ans)
                report["fields_filled"].append({"field": f"ef_text_{f['i']}", "label": f["label"][:200], "value": ans, "type": f["tag"],
                                                "source": getattr(qe, "_last_answer_source", "")})
            else:
                report["errors"].append(f"Unanswered required question: {f['label'][:120]}")
        except Exception as e:
            report["errors"].append(f"{f['label'][:100]}: {type(e).__name__}")


def fill_eightfold(page, url: str, company: str, job_title: str, resume_path: str, report: Dict[str, Any], qe) -> None:
    target = apply_url(url)
    if not target:
        report["status"] = "error"
        report["errors"].append(f"No Eightfold job id in the link: {url[:120]}")
        return
    run = ef.Run(page, f"{_company_site(target)}_apply")
    page.goto(target, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(7000)
    report["final_url"] = page.url
    for _ in range(3):        # privacy notice that opens the application (not a submission)
        if not run.click_text(["Agree", "Agree & Continue"]):
            break
        page.wait_for_timeout(3000)

    if ef.auth_box(page) is not None:
        contact, password = ef._contact(), ef._password()
        res = ef.authenticate(run, contact, password, mode="signin")
        if res not in ("signed_in", "password_rejected") and "microsoft" not in target:
            # no account on this portal yet: create one (main email + the portal password), as for Workday portals
            page.goto(target, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(6000)
            for _ in range(3):
                if not run.click_text(["Agree", "Agree & Continue"]):
                    break
                page.wait_for_timeout(3000)
            if ef.auth_box(page) is not None:
                res = ef.authenticate(run, contact, password, mode="create")
                if res == "signed_in":
                    host = urlparse(target).hostname or ""
                    ef.save_credential(host, target, contact["email"], password)
                    report.setdefault("warnings", []).append(f"Created a candidate account on {host} (saved to the vault).")
            else:
                res = "signed_in"
        if res != "signed_in":
            report["status"] = "auth_failed"
            report["errors"].append(f"Sign-in to {_company_site(target).title()} careers did not complete ({res}). "
                                    "Microsoft needs a one-time Google sign-in in the visible window.")
            return
        page.wait_for_timeout(5000)
        for _ in range(3):
            if not run.click_text(["Agree", "Agree & Continue"]):
                break
            page.wait_for_timeout(3000)

    body = (page.locator("body").inner_text() or "")[:20000]
    if _CLOSED.search(body) and not page.get_by_role("button", name=SUBMIT_NAME).count():
        report["status"] = "closed_or_expired"
        report["errors"].append("Job posting is no longer accepting applications.")
        return
    if not page.get_by_role("button", name=SUBMIT_NAME).count():
        report["status"] = "error"
        report["errors"].append("The application form did not open (no 'Submit application' button).")
        return

    # this run's resume (tailored when the app built one) replaces whatever the profile holds
    files = page.locator("input[type=file]")
    if resume_path and files.count():
        try:
            files.first.set_input_files(resume_path)
            page.wait_for_timeout(12000)      # Eightfold parses the upload and may refill contact fields
            report["fields_filled"].append({"field": "resume", "label": "Resume", "value": resume_path.split("/")[-1], "type": "file"})
        except Exception as e:
            report["errors"].append(f"Resume upload failed: {type(e).__name__}")

    country = ((getattr(qe, "profile", {}) or {}).get("contact") or {}).get("country") or "United States"
    _fill_combos(page, qe, company, job_title, country, report)
    page.wait_for_timeout(1500)
    _fill_combos(page, qe, company, job_title, country, report)      # questions revealed by earlier answers
    _fill_texts_and_acks(page, qe, company, job_title, report)

    if re.search(r"Complete WOTC", body or "", re.I) or page.get_by_role("button", name=re.compile(r"complete wotc", re.I)).count():
        report.setdefault("warnings", []).append(
            "Starbucks asks for its Work Opportunity Tax Credit survey (the 'Complete WOTC' button). It is a personal "
            "eligibility survey on a separate site: complete it yourself once; it is not filled automatically.")

    # anything required still empty blocks the submit
    still = [c["label"][:100] for c in page.evaluate(COMBO_JS, isolated_context=False) if c["required"] and not c["value"]]
    still += [f["label"][:100] for f in page.evaluate(FIELDS_JS, isolated_context=False)
              if f["required"] and not f["value"] and f["type"] not in ("radio", "button", "submit")]
    if still:
        report["status"] = "validation_blocked"
        for s in still:
            msg = f"Unanswered required question: {s}"
            if msg not in report["errors"]:
                report["errors"].append(msg)
    else:
        report["errors"] = [e for e in report["errors"] if not e.startswith("Unanswered required question")]
        report["status"] = "staged_ready"


def submit_button(page):
    return page.get_by_role("button", name=SUBMIT_NAME).first
