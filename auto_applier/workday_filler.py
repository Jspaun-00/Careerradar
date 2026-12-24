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
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
try:
    from patchright.sync_api import Page
except ImportError:
    from playwright.sync_api import Page

from email_code_fetcher import _load_env_vars
from question_engine import QuestionEngine, company_matches
import persona
from self_healer import SelfHealer
import importlib as _importlib
import form_recovery as _form_recovery
_importlib.reload(_form_recovery)  # app.py reloads the fillers per job but not this module
from form_recovery import clear_tags

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WORKDAY_VAULT_PATH = os.path.join(BASE_DIR, "workday_accounts.json")


class WorkdayFiller:
    """
    Standardized Multi-Step Workday (myworkdayjobs.com / myworkdaysite.com) Autofill Engine.
    - Never touches Workday's `data-automation-id="beecatcher"` honeypot input.
    - Uses `div[data-automation-id="click_filter"]` overlays on Sign-In / Create Account.
    - Automatically signs in with WORKDAY_PASSWORD (or creates an account on that company's
      Workday tenant if the email does not exist yet).
    - Walks all 6 standardized Workday wizard steps:
        1. My Information
        2. My Experience (4 canonical roles + tailored Phase 7 bullets + Education + Resume PDF)
        3. Application Questions
        4. Voluntary Disclosures
        5. Self Identify (Disability signature + Today's Date)
        6. Review & Submit (`button[data-automation-id="pageFooterNextButton"]` / Submit)
    """

    def __init__(self, qe: QuestionEngine, healer: SelfHealer):
        self.qe = qe
        self.healer = healer
        env = _load_env_vars()
        self.workday_password = env.get("WORKDAY_PASSWORD", "").strip()
        self.workday_fallback_password = env.get("WORKDAY_FALLBACK_PASSWORD", "").strip()

    def _pw_hint(self, pw: str) -> str:
        """Describes which password was used without ever logging the password itself."""
        if pw and pw == self.workday_password:
            return "primary password"
        if pw and pw == self.workday_fallback_password:
            return "fallback password"
        return "saved vault password" if pw else "no password"

    @staticmethod
    def _sanitize_workday_text(text: str) -> str:
        """
        Strips characters forbidden by Workday's server-side validator:
        < > [ ] " { } \\ ` plus smart double/single quotes (“ ” ‘ ’).
        """
        if not text:
            return ""
        s = str(text)
        s = s.replace("“", "").replace("”", "").replace('"', "")
        s = s.replace("‘", "'").replace("’", "'").replace("`", "'")
        s = s.replace("[", "(").replace("]", ")").replace("{", "(").replace("}", ")")
        s = s.replace("<", "").replace(">", "").replace("\\", " ")
        return s

    @staticmethod
    def _simulate_human_reading(page: Page) -> None:
        """Curved multi-step mouse trajectories and natural scroll cadence for anti-detection."""
        try:
            for _ in range(2):
                tx = random.randint(240, 860)
                ty = random.randint(180, 640)
                page.mouse.move(tx, ty, steps=random.randint(14, 24))
                page.wait_for_timeout(random.randint(140, 280))
            page.mouse.wheel(0, random.randint(180, 320))
            page.wait_for_timeout(random.randint(280, 480))
            page.mouse.wheel(0, -random.randint(140, 240))
            page.wait_for_timeout(random.randint(180, 320))
        except Exception:
            pass

    @staticmethod
    def _human_click(page: Page, loc: Any, force: bool = False) -> None:
        """Moves the mouse along a smooth curve to the element bounding box before clicking."""
        try:
            loc.scroll_into_view_if_needed(timeout=2000)
            box = loc.bounding_box(timeout=1200)
            if box:
                mx = box["x"] + box["width"] * random.uniform(0.3, 0.7)
                my = box["y"] + box["height"] * random.uniform(0.3, 0.7)
                page.mouse.move(mx, my, steps=random.randint(10, 18))
                page.wait_for_timeout(random.randint(60, 130))
        except Exception:
            pass
        try:
            loc.click(force=force, timeout=3000)
        except Exception:
            loc.click(force=True, timeout=3000)

    @staticmethod
    def _human_type(page: Page, loc: Any, text: str) -> None:
        """
        Moves the mouse along a smooth curve (12-20 steps) to the target input, clicks, clears,
        and types at ~90 WPM human cadence (45-95ms per keystroke) for normal inputs.
        For multi-bullet role descriptions (>120 chars), simulates a human copy-pasting from their
        resume (click -> 450-850ms Cmd+V pause -> paste -> 500-900ms reading review pause).
        """
        val = str(text or "")
        try:
            loc.scroll_into_view_if_needed(timeout=2000)
            box = loc.bounding_box(timeout=1200)
            if box:
                mx = box["x"] + box["width"] * random.uniform(0.25, 0.65)
                my = box["y"] + box["height"] * random.uniform(0.3, 0.7)
                page.mouse.move(mx, my, steps=random.randint(12, 20))
                page.wait_for_timeout(random.randint(70, 150))
        except Exception:
            pass
        try:
            loc.click(timeout=3000)
        except Exception:
            loc.click(force=True, timeout=3000)
        page.wait_for_timeout(random.randint(90, 180))
        try:
            loc.fill("", timeout=2000)
        except Exception:
            pass
        if not val:
            return
        if len(val) <= 120 and "\n" not in val:
            try:
                loc.press_sequentially(val, delay=random.randint(45, 95))
            except Exception:
                loc.fill(val, timeout=3000)
            try:
                loc.dispatch_event("input")
                loc.dispatch_event("change")
            except Exception:
                pass
            page.wait_for_timeout(random.randint(260, 520))
        else:
            # Synthetic DOM text insertion after human pause — never touches macOS system clipboard!
            page.wait_for_timeout(random.randint(450, 850))
            try:
                page.keyboard.insert_text(val)
            except Exception:
                loc.fill(val, timeout=3000)
            try:
                loc.dispatch_event("input")
                loc.dispatch_event("change")
            except Exception:
                pass
            page.wait_for_timeout(random.randint(500, 900))

    @staticmethod
    def _human_upload_file(page: Page, file_input_loc: Any, file_path: str) -> None:
        """
        Simulates a natural macOS Finder file-picker interaction before attaching a file:
        1. Moves mouse along a curve to the Workday dropzone / Select Files button.
        2. Dispatches window blur + visibilitychange (simulating native OS file dialog opening).
        3. Pauses 850-1450ms (human selecting file in Finder).
        4. Attaches file via set_input_files and restores window focus.
        """
        try:
            upload_zone = page.locator(
                "button[data-automation-id='select-files'], "
                "[data-automation-id='file-upload-drop-zone'], "
                "input[data-automation-id='file-upload-input-ref'], "
                "input[type='file']"
            ).first
            if upload_zone.count() > 0:
                upload_zone.scroll_into_view_if_needed(timeout=2000)
                box = upload_zone.bounding_box(timeout=1000)
                if box:
                    page.mouse.move(
                        box["x"] + box["width"] * random.uniform(0.3, 0.7),
                        box["y"] + box["height"] * random.uniform(0.3, 0.7),
                        steps=random.randint(12, 20)
                    )
                    page.wait_for_timeout(random.randint(140, 260))
            page.evaluate("() => { window.dispatchEvent(new Event('blur')); document.dispatchEvent(new Event('visibilitychange')); }")
            page.wait_for_timeout(random.randint(850, 1450))
        except Exception:
            pass
        file_input_loc.set_input_files(file_path)
        try:
            page.evaluate("() => { window.dispatchEvent(new Event('focus')); }")
        except Exception:
            pass
        page.wait_for_timeout(random.randint(750, 1250))

    def fill_workday(
        self,
        page: Page,
        url: str,
        company: str,
        job_title: str,
        resume_path: str,
        report: Dict[str, Any],
        dry_run: bool = False
    ) -> None:
        page.set_default_timeout(6000)

        # Skip application if this job URL was already submitted previously
        if self._is_url_already_applied(url):
            report["status"] = "already_applied"
            report.setdefault("warnings", []).append("Skipped: This Workday application URL was already submitted in historical logs.")
            return

        def _is_wd_dead_or_closed(http_code: Optional[int]) -> Tuple[bool, str]:
            if http_code and http_code in (404, 410, 500, 502, 503, 504):
                return True, f"HTTP {http_code}"
            try:
                if page.locator("[data-automation-id='errorContainer'], [data-automation-id='errorMessage']").count() > 0:
                    err_txt = (page.locator("[data-automation-id='errorMessage'], [data-automation-id='errorContainer']").first.text_content() or "").strip()
                    if any(k in err_txt.lower() for k in ("doesn't exist", "does not exist", "no longer available", "not found", "has been filled", "expired")):
                        return True, err_txt
                b_txt = ((page.title() or "") + "\n" + (page.locator("body").text_content() or "")[:1500]).lower()
                if any(k in b_txt for k in (
                    "page not found", "404 not found", "502 bad gateway", "503 service unavailable",
                    "504 gateway time-out", "nothing can be found", "the page you are looking for doesn't exist",
                    "job you are looking for is no longer open", "this job is no longer available",
                    "position has been filled", "no longer accepting applications"
                )):
                    if page.locator("[data-automation-id='progressBarActiveStep'], a[data-automation-id='adventureButton'], a[data-automation-id='applyButton'], button[data-automation-id='applyButton']").count() == 0:
                        return True, "Workday job posting 404 / Bad Gateway / Closed"
            except Exception:
                pass
            return False, ""

        # Navigate with 1 automatic retry if 404 / Bad Gateway / Closed is encountered
        for nav_attempt in range(2):
            http_status = None
            try:
                resp = page.goto(url, wait_until="domcontentloaded", timeout=25000)
                http_status = resp.status if resp else None
            except Exception as nav_err:
                if nav_attempt == 0:
                    page.wait_for_timeout(2500)
                    continue
                report["status"] = "closed_or_expired"
                report["errors"].append(f"Workday URL unreachable after retry: {nav_err}")
                return
            page.wait_for_timeout(3500)
            is_dead, dead_reason = _is_wd_dead_or_closed(http_status)
            if not is_dead:
                break
            if nav_attempt == 0:
                page.wait_for_timeout(2500)
            else:
                report["status"] = "closed_or_expired"
                report["errors"].append(f"Workday job closed/404 after retry: {dead_reason}")
                return

        self._simulate_human_reading(page)

        if self._is_workday_submitted(page, url=url, job_title=job_title):
            report["status"] = "submitted"
            report.setdefault("warnings", []).append("Workday indicates you have already applied to this role.")
            return

        # 1. Click "Apply" / "Continue" -> "Apply Manually" (if not already inside the apply wizard)
        if page.locator("[data-automation-id='progressBarActiveStep']").count() == 0:
            adv_btn = page.locator(
                "a[data-automation-id='continueButton'], button[data-automation-id='continueButton'], "
                "a[data-automation-id='adventureButton'], button[data-automation-id='adventureButton'], "
                "a[data-automation-id='applyButton'], button[data-automation-id='applyButton']"
            ).first
            if adv_btn.count() > 0 and adv_btn.is_visible():
                self._human_click(page, adv_btn)
                page.wait_for_timeout(2000)
            # Wait explicitly for application method modal / direct /apply landing page and click "Apply Manually"
            for _ in range(6):
                man_btn = page.locator(
                    "a[data-automation-id='applyManually'], "
                    "button[data-automation-id='applyManually'], "
                    "[data-automation-id='applyManually'], "
                    "a:has-text('Apply Manually'), "
                    "button:has-text('Apply Manually')"
                ).first
                if man_btn.count() > 0 and man_btn.is_visible():
                    self._human_click(page, man_btn)
                    page.wait_for_timeout(4500)
                    break
                page.wait_for_timeout(800)

        # 2. Authenticate (Look up tenant in workday_accounts.json; Sign In ONLY if saved account exists, else Create Account directly!)
        for _ in range(12):
            if self._is_authenticated(page):
                break
            scope = self._get_active_auth_scope(page)
            email_sso_btn = scope.locator(
                "button:has-text('Sign in with email'), a:has-text('Sign in with email'), "
                "button:has-text('Create account with email'), a:has-text('Create account with email'), "
                "button:has-text('Continue with email'), [data-automation-id='signInWithEmailButton']"
            ).first
            if email_sso_btn.count() > 0 and email_sso_btn.is_visible():
                self._human_click(page, email_sso_btn)
                page.wait_for_timeout(1500)
                scope = self._get_active_auth_scope(page)
            auth_fields = scope.locator(
                "input[data-automation-id='password'], input[type='password'], "
                "button[data-automation-id='signInSubmitButton'], button[data-automation-id='createAccountSubmitButton'], "
                "input[data-automation-id='email'], input[type='email']"
            )
            if auth_fields.count() > 0 and any(auth_fields.nth(i).is_visible() for i in range(min(auth_fields.count(), 4))):
                self._authenticate_workday(page, report, company=company)
                break
            page.wait_for_timeout(1000)

        report["final_url"] = page.url

        # Load optional Phase 7 Workday tailored role descriptions matching this resume
        phase7_roles = self._load_phase7_roles(resume_path)

        # 3. Walk through Workday's multi-step wizard (up to 16 steps)
        last_step_text = ""
        same_step_repetition = 0
        error_answer_rounds = 0
        just_answered = 0  # fields the error pass below filled this round; they count as healed
        self._human_wait_budget = 600  # total seconds this application may wait on a human, across all steps

        for step_iter in range(16):
            page.wait_for_timeout(1500)
            if self._is_workday_submitted(page, url=url, job_title=job_title):
                report["status"] = "submitted"
                self._record_workday_application_success(url, company=company)
                return

            if not self._is_authenticated(page):
                if self._wd_home_reentry(page, url, report):
                    continue
                self._authenticate_workday(page, report, company=company)
                page.wait_for_timeout(1500)
                if not self._is_authenticated(page):
                    if self._wd_home_reentry(page, url, report):
                        continue
                    report["errors"].append("Authentication not completed on Workday tenant")
                    report["status"] = "auth_failed"
                    return

            active_step_loc = page.locator("[data-automation-id='progressBarActiveStep']").first
            if active_step_loc.count() == 0:
                is_dead, dead_reason = _is_wd_dead_or_closed(None)
                if is_dead:
                    report["status"] = "closed_or_expired"
                    report["errors"].append(f"Workday job closed/expired: {dead_reason}")
                    return
                if self._is_workday_submitted(page, url=url, job_title=job_title):
                    report["status"] = "submitted"
                    report.setdefault("warnings", []).append("Already applied on Workday candidate portal.")
                    self._record_workday_application_success(url, company=company)
                    return
                # If on step_iter == 0 an Apply / Continue button is visible after authentication, click it once to enter the wizard
                if step_iter == 0:
                    adv_btn_retry = page.locator(
                        "a[data-automation-id='continueButton'], button[data-automation-id='continueButton'], "
                        "a[data-automation-id='adventureButton'], button[data-automation-id='adventureButton'], "
                        "a[data-automation-id='applyButton'], button[data-automation-id='applyButton']"
                    ).first
                    if adv_btn_retry.count() > 0 and adv_btn_retry.is_visible():
                        self._human_click(page, adv_btn_retry)
                        page.wait_for_timeout(2000)
                    man_btn_retry = page.locator(
                        "a[data-automation-id='applyManually'], button[data-automation-id='applyManually'], "
                        "[data-automation-id='applyManually'], a:has-text('Apply Manually'), button:has-text('Apply Manually')"
                    ).first
                    if man_btn_retry.count() > 0 and man_btn_retry.is_visible():
                        self._human_click(page, man_btn_retry)
                        page.wait_for_timeout(4000)
                    active_step_loc = page.locator("[data-automation-id='progressBarActiveStep']").first

                if active_step_loc.count() == 0:
                    is_dead, dead_reason = _is_wd_dead_or_closed(None)
                    if is_dead:
                        report["status"] = "closed_or_expired"
                        report["errors"].append(f"Workday job closed/expired: {dead_reason}")
                        return
                    if self._is_workday_submitted(page, url=url, job_title=job_title):
                        report["status"] = "submitted"
                        report.setdefault("warnings", []).append("Already applied on Workday candidate portal.")
                        self._record_workday_application_success(url, company=company)
                        return
                    report["status"] = "lost_link_redirect"
                    report.setdefault("warnings", []).append(
                        f"Workday redirected outside application wizard ({page.url}) without matching requisition; skipping without marking APPLIED."
                    )
                    return

            step_text = (active_step_loc.inner_text() if active_step_loc.count() > 0 else "").strip()
            step_low = step_text.lower()

            if "create account" in step_low or "sign in" in step_low or "login" in step_low:
                self._authenticate_workday(page, report, company=company)
                page.wait_for_timeout(1500)
                if not self._is_authenticated(page):
                    report["errors"].append(f"Workday authentication stuck on step: {step_text}")
                    report["status"] = "auth_failed"
                    return
                continue

            # Wait up to 8s for the step's form fields and footer navigation button to finish rendering out of Workday's skeleton loader
            for _ in range(16):
                footer_btn = page.locator("button[data-automation-id='pageFooterNextButton'], button[data-automation-id='bottom-navigation-next-button']").first
                if footer_btn.count() > 0 and footer_btn.is_visible():
                    break
                page.wait_for_timeout(500)

            # If a previously saved draft opens directly on Review on iteration 0 and is missing our roles, address/ZIP snippets, correct Resume PDF, or tailored PDF role bullets,
            # step back to Step 1 (My Information) so the draft gets updated completely!
            if step_iter == 0 and "review" in step_low:
                body_review = (page.locator("body").inner_text() or "")
                expected_res_name = os.path.basename(resume_path) if resume_path else ""
                amz_pdf_snippet = ""
                if phase7_roles.get("Amazon"):
                    amz_pdf_snippet = re.sub(r"^[•\-\*\s]+", "", phase7_roles["Amazon"].splitlines()[0]).strip()[:40]
                if (
                    any(snip not in body_review for snip in persona.private("workday_review_required_snippets", []))
                    or (expected_res_name and expected_res_name not in body_review)
                    or (amz_pdf_snippet and amz_pdf_snippet not in body_review)
                ):
                    for _ in range(5):
                        back_btn = page.locator("button[data-automation-id='pageFooterBackButton'], button[data-automation-id='bottom-navigation-back-button'], button:has-text('Back')").first
                        if back_btn.count() > 0 and back_btn.is_visible():
                            self._human_click(page, back_btn)
                            page.wait_for_timeout(2800)
                            cur_st = (page.locator("[data-automation-id='progressBarActiveStep']").first.inner_text() if page.locator("[data-automation-id='progressBarActiveStep']").count() > 0 else "").strip().lower()
                            if "my information" in cur_st:
                                break
                        else:
                            break
                    active_step_loc = page.locator("[data-automation-id='progressBarActiveStep']").first
                    step_text = (active_step_loc.inner_text() if active_step_loc.count() > 0 else "").strip()
                    step_low = step_text.lower()

            if step_text and step_text == last_step_text:
                same_step_repetition += 1
            else:
                same_step_repetition = 0
                error_answer_rounds = 0
                last_step_text = step_text

            # Still on the same step after Save and Continue: answer the flagged fields from the real
            # choices on the page before asking for a human (at most 2 rounds per step).
            if same_step_repetition >= 2 and error_answer_rounds < 2:
                error_answer_rounds += 1
                just_answered = self._answer_workday_field_errors(page, company, job_title, report)
                if just_answered > 0:
                    same_step_repetition = 1

            # If we clicked Save & Continue and remained on the same step, inspect the errors immediately!
            # Never mindlessly click Save & Continue in a loop if no field was healed.
            if same_step_repetition >= 2:
                err_locs = page.locator("[data-automation-id='errorMessage'], [data-automation-id='errorHeading']")
                for i in range(min(err_locs.count(), 8)):
                    txt = (err_locs.nth(i).inner_text() or "").strip()
                    if txt and "successfully uploaded" not in txt.lower() and f"Step validation blocked: {txt}" not in report["errors"]:
                        report["errors"].append(f"Step validation blocked: {txt}")
                try:
                    from ollama_helper import diagnose_blocking_error_with_vision
                    diagnose_blocking_error_with_vision(page, company, job_title, "workday", report)
                except Exception:
                    pass
                if self._wait_for_human_or_step_advance(page, step_text, report, max_wait_sec=600):
                    if self._is_workday_submitted(page) or report.get("status") == "submitted":
                        report["status"] = "submitted"
                        self._record_workday_application_success(url, company=company)
                        return
                    same_step_repetition = 0
                    last_step_text = ""
                    continue
                report["status"] = "validation_blocked"
                return

            before_fill_cnt = len(report["fields_filled"])

            if "my information" in step_low:
                self._fill_step_my_info(page, company, job_title, report)
            elif "my experience" in step_low:
                self._fill_step_my_experience(page, company, job_title, resume_path, phase7_roles, report)
            elif "review" in step_low:
                # Final Review Step!
                if dry_run:
                    report["status"] = "staged_ready"
                    return
                next_btn = page.locator("button[data-automation-id='pageFooterNextButton'], button[data-automation-id='bottom-navigation-next-button']").first
                if next_btn.count() > 0 and next_btn.is_visible():
                    next_btn.scroll_into_view_if_needed()
                    next_btn.click()
                    # Poll up to 15s for Workday confirmation redirect to settle (avoids falling through to staged_ready & leaving browser open!)
                    for _poll in range(15):
                        page.wait_for_timeout(1000)
                        if self._is_workday_submitted(page, url=url, job_title=job_title):
                            report["status"] = "submitted"
                            self._record_workday_application_success(url, company=company)
                            return
                        try:
                            if _poll >= 3 and page.locator("[data-automation-id='errorMessage']").count() > 0:
                                break
                        except Exception:
                            pass
                break
            else:
                # Generic step handler for Application Questions, Voluntary Disclosures, Self Identify
                self._fill_generic_questionnaire_step(page, company, job_title, report)

            # Whenever we are retrying on the same step (same_step_repetition >= 1), ALWAYS run
            # targeted Workday error healing + Layer 3 Vision Self-Healer before clicking Save and Continue!
            if same_step_repetition >= 1:
                healed_total = self._heal_workday_step_errors(page, company, job_title, report)
                healed_total += self._answer_workday_field_errors(page, company, job_title, report) + just_answered
                just_answered = 0
                try:
                    from ollama_helper import heal_unfilled_or_error_fields_with_vision
                    healed_total += heal_unfilled_or_error_fields_with_vision(
                        page, company, job_title, "workday", self.qe, self.healer, report
                    )
                except Exception:
                    pass

                if healed_total == 0 and len(report["fields_filled"]) == before_fill_cnt:
                    err_locs = page.locator("[data-automation-id='errorMessage'], [data-automation-id='errorHeading']")
                    for i in range(min(err_locs.count(), 8)):
                        try:
                            txt = (err_locs.nth(i).text_content() or "").strip()
                        except Exception:
                            txt = ""
                        if txt and "successfully uploaded" not in txt.lower() and f"Step validation blocked: {txt}" not in report["errors"]:
                            report["errors"].append(f"Step validation blocked: {txt}")
                    try:
                        from ollama_helper import diagnose_blocking_error_with_vision
                        diagnose_blocking_error_with_vision(page, company, job_title, "workday", report)
                    except Exception:
                        pass
                    if self._wait_for_human_or_step_advance(page, step_text, report, max_wait_sec=600):
                        if self._is_workday_submitted(page) or report.get("status") == "submitted":
                            report["status"] = "submitted"
                            self._record_workday_application_success(url, company=company)
                            return
                        same_step_repetition = 0
                        last_step_text = ""
                        continue
                    report["status"] = "validation_blocked"
                    return

            # Last look at this step's answers before leaving it (question steps only, once per step)
            # (also after a retry re-filled the step, so a correction the filler just undid is made again)
            if not dry_run and len(report["fields_filled"]) > before_fill_cnt and not any(k in step_low for k in ("my information", "my experience", "review")):
                self._review_workday_step(page, company, job_title, report, before_fill_cnt)

            # Click "Save and Continue" to advance to the next wizard step
            next_btn = page.locator("button[data-automation-id='pageFooterNextButton'], button[data-automation-id='bottom-navigation-next-button']").first
            if next_btn.count() > 0 and next_btn.is_visible():
                btn_txt = (next_btn.inner_text() or "").strip().lower()
                if btn_txt == "submit" and dry_run:
                    report["status"] = "staged_ready"
                    return
                try:
                    page.keyboard.press("Escape")
                    page.evaluate("() => { if (document.activeElement && typeof document.activeElement.blur === 'function') document.activeElement.blur(); }")
                    page.wait_for_timeout(250)
                except Exception:
                    pass
                self._human_click(page, next_btn)
                page.wait_for_timeout(4500)
                # If an open multiselect popover swallowed the first click (same step & zero errorMessage elements), click once more
                cur_step_after = (page.locator("[data-automation-id='progressBarActiveStep']").first.inner_text() if page.locator("[data-automation-id='progressBarActiveStep']").count() > 0 else "").strip()
                if cur_step_after == step_text and page.locator("[data-automation-id='errorMessage']").count() == 0 and next_btn.count() > 0 and next_btn.is_visible():
                    self._human_click(page, next_btn)
                    page.wait_for_timeout(4500)
                if self._is_workday_submitted(page, url=url, job_title=job_title):
                    report["status"] = "submitted"
                    self._record_workday_application_success(url, company=company)
                    return
            else:
                break

        if report["status"] == "pending":
            if self._is_workday_submitted(page, url=url, job_title=job_title):
                report["status"] = "submitted"
                self._record_workday_application_success(url, company=company)
            elif page.locator("[data-automation-id='progressBarActiveStep']").count() == 0:
                is_dead, dead_reason = _is_wd_dead_or_closed(None)
                if is_dead:
                    report["status"] = "closed_or_expired"
                    report["errors"].append(f"Workday job closed/expired: {dead_reason}")
                else:
                    report["status"] = "lost_link_redirect"
                    report.setdefault("warnings", []).append(
                        f"Workday exited outside application wizard ({page.url}) without matching requisition."
                    )
            elif self._is_authenticated(page):
                report["status"] = "staged_ready"
            else:
                report["status"] = "auth_failed"
                report["errors"].append("Failed to authenticate on Workday tenant")

        if report.get("status") == "submitted":
            self._record_workday_application_success(url, company=company)

    def _heal_workday_step_errors(self, page: Page, company: str, job_title: str, report: Dict[str, Any]) -> int:
        """
        Inspects active Workday validation error messages on the current step and performs
        deterministic DOM repairs before Vision Self-Healer runs:
          1. Illegal characters (< > [ ] " { } \\) in Role Description or text fields -> scrubs & re-fills.
          2. Duplicate skills ("You cannot enter duplicate skills") -> removes duplicate skill pills.
        """
        fixed = 0
        try:
            err_text_all = ""
            err_locs = page.locator("[data-automation-id='errorMessage'], [data-automation-id='errorHeading'], [role='alert']")
            for i in range(min(err_locs.count(), 12)):
                try:
                    err_text_all += "\n" + (err_locs.nth(i).text_content() or "")
                except Exception:
                    pass
            err_low = err_text_all.lower()

            # 1. Scrub illegal characters (< > [ ] " { } \ ` “ ”) from all visible textareas and text inputs
            if (
                "illegal character" in err_low
                or "invalid character" in err_low
                or "unsupported character" in err_low
                or "cannot enter" in err_low
                or "not supported" in err_low
                or any(c in err_text_all for c in ('< >', '[ ]', '{ }', '"', '\\', '“', '”'))
            ):
                tas = page.locator("textarea, input[type='text']:not([data-automation-id='beecatcher'])")
                for idx in range(tas.count()):
                    ta = tas.nth(idx)
                    if not ta.is_visible():
                        continue
                    curr = ta.input_value() or ""
                    if any(ch in curr for ch in '<>[]"{}\\“”`'):
                        cleaned = self._sanitize_workday_text(curr)
                        if cleaned != curr:
                            self._human_type(page, ta, cleaned)
                            fixed += 1
                            report["fields_filled"].append({
                                "field": f"sanitized_text_{idx}",
                                "label": "[Self-Healed] Scrubbed illegal characters from text field",
                                "value": cleaned[:80],
                                "type": "self_heal"
                            })

            # 2. Remove duplicate skill pills if Workday reports duplicate skills
            if "duplicate skill" in err_low or "duplicate" in err_low:
                removed = self._deduplicate_workday_skill_pills(page)
                if removed > 0:
                    fixed += removed
                    report["fields_filled"].append({
                        "field": "deduplicated_skills",
                        "label": f"[Self-Healed] Removed {removed} duplicate skill pill(s)",
                        "value": f"Removed {removed} duplicates",
                        "type": "self_heal"
                    })
        except Exception:
            pass
        return fixed

    def _wait_for_human_or_step_advance(
        self, page: Page, current_step_text: str, report: Dict[str, Any], max_wait_sec: int = 240
    ) -> bool:
        """
        Human-in-the-loop sentry when a Workday wizard step hits an unresolvable validation error:
        - Condition A: progressBarActiveStep, step heading, or URL changes because the user manually edited
          the field and clicked Save and Continue / Next. Clears resolved step errors, resets repetition
          counters, and immediately resumes auto-filling subsequent steps!
        - Condition B: Error messages clear after user clicks Next / Save on the current page.
        - Condition C: _is_workday_submitted(page) becomes True because the user completed the application.
        """
        if not getattr(self, "supervised", False):
            # Auto-apply never waits on a person: the step stays blocked and the job goes to Staged.
            report.setdefault("warnings", []).append("Stuck: left in Staged for you (auto-apply does not wait).")
            return False
        try:
            if page.is_closed():
                return False
        except Exception:
            return False

        abort_sig_file = os.path.join(BASE_DIR, "logs", "abort_previous_wait.signal")
        base_step = (current_step_text or "").strip().lower()
        base_url = (page.url or "").strip()
        try:
            hdr_loc = page.locator("h2, [data-automation-id='pageHeaderTitle']").first
            base_hdr = (hdr_loc.text_content() if hdr_loc.count() > 0 else "").strip().lower()
        except Exception:
            base_hdr = ""

        # One shared human-wait budget per application, so a stuck job can't wait 10 minutes over and over.
        budget = getattr(self, "_human_wait_budget", max_wait_sec)
        max_wait_sec = int(max(0, min(max_wait_sec, budget)))
        wait_started = time.time()
        # Condition D: the blocking fields at the start of the wait. If the human fills them in place,
        # click Save and Continue for them instead of waiting for them to do it.
        blocked_labels = self._workday_error_field_labels(page)
        try:
            return self._poll_for_human_fix(page, report, current_step_text, max_wait_sec, abort_sig_file,
                                            base_step, base_url, base_hdr, blocked_labels)
        finally:
            clear_tags(page)
            self._human_wait_budget = max(0.0, budget - (time.time() - wait_started))
            report["_human_wait_left"] = self._human_wait_budget  # the final wait after the filler gets only what's left

    def _poll_for_human_fix(self, page: Page, report: Dict[str, Any], current_step_text: str, max_wait_sec: int,
                            abort_sig_file: str, base_step: str, base_url: str, base_hdr: str,
                            blocked_labels: List[str]) -> bool:
        filled_polls, last_sig = 0, None
        for _ in range(max_wait_sec):
            try:
                if page.is_closed():
                    return False
                if os.path.exists(abort_sig_file):
                    return False

                # Condition C: Final submission confirmed
                if self._is_workday_submitted(page):
                    report["status"] = "submitted"
                    report["errors"] = [
                        e for e in report.get("errors", [])
                        if not e.startswith("Step validation blocked:") and not e.startswith("[LLM Diagnosis]")
                    ]
                    return True

                # Condition A: Active wizard step, header, or URL changed (human clicked Save and Continue / Next)
                active_loc = page.locator("[data-automation-id='progressBarActiveStep']").first
                cur_step = (active_loc.text_content() if active_loc.count() > 0 else "").strip()
                hdr_now_loc = page.locator("h2, [data-automation-id='pageHeaderTitle']").first
                cur_hdr = (hdr_now_loc.text_content() if hdr_now_loc.count() > 0 else "").strip()
                cur_url = (page.url or "").strip()

                step_changed = bool(cur_step and cur_step.lower() != base_step)
                hdr_changed = bool(cur_hdr and base_hdr and cur_hdr.lower() != base_hdr)
                url_changed = bool(cur_url and base_url and cur_url != base_url and not cur_url.endswith("#"))

                # Condition B: Errors cleared after human interaction and page is submitting / progressing
                err_cnt = page.locator("[data-automation-id='errorMessage'], [data-automation-id='errorHeading']").count()
                errors_cleared = (err_cnt == 0 and len(report.get("errors", [])) > 0)

                if step_changed or hdr_changed or url_changed or (errors_cleared and (step_changed or hdr_changed)):
                    page.wait_for_timeout(1800)
                    # Prune resolved step errors so the resumed run finishes cleanly
                    report["errors"] = [
                        e for e in report.get("errors", [])
                        if not e.startswith("Step validation blocked:") and not e.startswith("[LLM Diagnosis]")
                    ]
                    report.setdefault("warnings", []).append(
                        f"Human intervention advanced step from '{current_step_text}' to '{cur_step or cur_hdr}' — resumed auto-fill."
                    )
                    return True

                # Condition D: the human filled every blocking field but hasn't clicked Save and Continue yet
                st = self._workday_fields_state(page, blocked_labels) if blocked_labels else {}
                if st.get("filled") and not st.get("editing") and st.get("sig") == last_sig:
                    filled_polls += 1
                    # unchanged for 3 polls in a row and the cursor is out of the box: they've finished
                    if filled_polls >= 3:
                        report.setdefault("warnings", []).append(
                            f"You filled {', '.join(blocked_labels)[:160]}; clicked Save and Continue and resumed auto-fill."
                        )
                        report["errors"] = [
                            e for e in report.get("errors", [])
                            if not e.startswith("Step validation blocked:") and not e.startswith("[LLM Diagnosis]")
                        ]
                        next_btn = page.locator("button[data-automation-id='pageFooterNextButton'], button[data-automation-id='bottom-navigation-next-button']").first
                        if next_btn.count() > 0 and next_btn.is_visible():
                            try:
                                page.keyboard.press("Escape")
                            except Exception:
                                pass
                            self._human_click(page, next_btn)
                            page.wait_for_timeout(3000)
                        return True
                else:
                    filled_polls = 0
                last_sig = st.get("sig")

                page.wait_for_timeout(1000)
            except Exception:
                return False

        return False

    # --- Answering the fields Workday flags as blocking --------------------------------------------

    _WD_FIELD_JS = r"""
        const PLACEHOLDERS = ['select one', 'select an option', 'choose one', '--', ''];
        const labelOf = (wrap) => {
            const l = wrap.querySelector('[data-automation-id="formLabel"], label, legend');
            return ((l && l.innerText) || '').replace(/\*/g, '').replace(/\s+/g, ' ').trim();
        };
        const fieldFilled = (wrap) => {
            if (wrap.querySelector('[data-automation-id="selectedItem"]')) return true;
            if (wrap.querySelector('[data-automation-id="multiSelectContainer"], [data-automation-id="promptIcon"], '
                + '[data-automation-id="promptSearchButton"]')) return false;  // search text alone is not an answer
            const btn = wrap.querySelector('button[aria-haspopup="listbox"]');
            if (btn) return !PLACEHOLDERS.includes((btn.innerText || '').trim().toLowerCase());
            const radios = wrap.querySelectorAll('input[type="radio"]');
            if (radios.length) return Array.from(radios).some(r => r.checked);
            const boxes = wrap.querySelectorAll('input[type="checkbox"]');
            if (boxes.length) return Array.from(boxes).some(b => b.checked);
            const inp = wrap.querySelector('textarea, input:not([type="hidden"]):not([type="file"])');
            if (inp) return (inp.value || '').trim().length > 0;
            return false;
        };
        const errorWraps = () => {
            const out = [];
            document.querySelectorAll('[data-automation-id="errorMessage"]').forEach(e => {
                if (e.offsetParent === null) return;
                const wrap = e.closest('[data-automation-id^="formField"]');
                if (wrap && !out.includes(wrap)) out.push(wrap);
            });
            return out;
        };
        const wrapsByLabel = (lbl) => Array.from(document.querySelectorAll('[data-automation-id^="formField"]'))
            .filter(w => w.offsetParent !== null && !w.querySelector('[data-automation-id^="formField"]') && labelOf(w) === lbl);
    """

    def _workday_error_field_labels(self, page: Page) -> List[str]:
        """Labels of the still-empty fields that show a Workday validation error (bad-format fields already have a value)."""
        try:
            return page.evaluate("() => {" + self._WD_FIELD_JS + "return errorWraps().filter(w => !fieldFilled(w)).map(labelOf).filter(Boolean); }") or []
        except Exception:
            return []

    def _workday_fields_state(self, page: Page, labels: List[str]) -> Dict[str, Any]:
        """filled: every field has a value; editing: the person's cursor is still in a text box among them;
        sig: the current values, so the caller can wait until they stop changing."""
        try:
            return page.evaluate(
                "(labels) => {" + self._WD_FIELD_JS + """
                const wraps = labels.flatMap(l => wrapsByLabel(l));
                const a = document.activeElement;
                const editing = Boolean(a && (a.tagName === 'TEXTAREA' || (a.tagName === 'INPUT' && !['radio','checkbox','button','submit'].includes(a.type)))
                    && wraps.some(w => w.contains(a)));
                const sig = wraps.map(w => Array.from(w.querySelectorAll('input, textarea, button[aria-haspopup="listbox"], [data-automation-id="selectedItem"]'))
                    .map(e => (e.type === 'radio' || e.type === 'checkbox') ? String(e.checked) : (e.value !== undefined && e.tagName !== 'BUTTON' ? e.value : e.innerText)).join('|')).join('||');
                return {filled: labels.every(l => { const ws = wrapsByLabel(l); return ws.length > 0 && ws.every(fieldFilled); }), editing, sig};
            }""", labels) or {}
        except Exception:
            return {}

    def _workday_fields_filled(self, page: Page, labels: List[str]) -> bool:
        """True when every field with one of these labels now has a value (chosen option, text, checked box)."""
        try:
            return bool(page.evaluate(
                "(labels) => {" + self._WD_FIELD_JS +
                "return labels.every(l => { const ws = wrapsByLabel(l); return ws.length > 0 && ws.every(fieldFilled); }); }",
                labels,
            ))
        except Exception:
            return False

    def _choose_answer(self, label: str, ftype: str, options: List[str], company: str, job_title: str) -> Optional[str]:
        """
        1. Your rules (question engine) answer and it's one of the page's choices (or a text field): use it.
        2. Your rules answer but the page words it differently ("No" vs "I will not require sponsorship"):
           the local model maps YOUR answer onto the matching choice; it does not decide the answer itself.
        3. Your rules have nothing usable: the local model reads the question and picks from the page's choices
           (or writes a short text answer; essays stay with the story bank, the model refuses those).
        Any pick must be one of the page's real choices.
        """
        try:
            ans = self.qe.answer_question(label, ftype, options or None, company, job_title, required=True)
        except Exception:
            ans = None
        ans = str(ans).strip() if ans is not None else ""
        usable = bool(ans) and not ans.startswith("__")
        if usable and options and self.healer._pick_best_option_index(options, ans) is not None:
            return ans
        if usable and not options and ans != "Not applicable":
            return ans

        try:
            from ollama_helper import ask_ollama_question_fallback
        except Exception:
            return None
        if usable and options and ans != "Not applicable":
            ask_label = f"{label}\nThe candidate's answer is: {ans}. Choose the option that means exactly that."
        else:
            ask_label = label
        try:
            pick = ask_ollama_question_fallback(label=ask_label, field_type=ftype, options=options or None,
                                                company=company, job_title=job_title)
        except Exception:
            pick = None
        if not pick:
            return ans if (usable and not options) else None
        if options and self.healer._pick_best_option_index(options, pick) is None:
            return None
        return pick

    def _visible_option_texts(self, page: Page) -> List[str]:
        try:
            return page.evaluate("""() => Array.from(document.querySelectorAll(
                'li[role="option"], div[role="option"], [data-automation-id="promptOption"]'))
                .filter(o => o.offsetParent !== null && o.getAttribute('aria-disabled') !== 'true')
                .map(o => (o.innerText || '').trim())""") or []
        except Exception:
            return []

    def _click_option(self, page: Page, text: str) -> None:
        opts = page.locator("li[role='option'], div[role='option'], [data-automation-id='promptOption']")
        for i in range(min(opts.count(), 300)):
            o = opts.nth(i)
            try:
                if o.is_visible() and (o.inner_text() or "").strip() == text:
                    self._human_click(page, o)
                    return
            except Exception:
                continue

    def _answer_workday_field_errors(self, page: Page, company: str, job_title: str, report: Dict[str, Any]) -> int:
        """
        Reads every field Workday flags with an error, works out an answer from the real choices on the page
        (question engine, then the local model), fills it, and counts it only if the field now has a value.
        Fields it can't answer confidently are left for a human.
        """
        try:
            from ollama_helper import OPT_IN_RE
        except Exception:
            OPT_IN_RE = re.compile(r"text message|\bsms\b|whatsapp|newsletter|marketing|talent community|job alerts?\b", re.I)
        try:
            fields = page.evaluate("() => {" + self._WD_FIELD_JS + """
                document.querySelectorAll('[data-cr-fix]').forEach(w => w.removeAttribute('data-cr-fix'));
                return errorWraps().filter(w => !fieldFilled(w)).map((w, i) => {
                    w.setAttribute('data-cr-fix', String(i));
                    let kind = 'text';
                    if (w.querySelector('button[aria-haspopup="listbox"]')) kind = 'listbox';
                    else if (w.querySelector('[data-automation-id="multiSelectContainer"], [data-automation-id="promptIcon"], [data-automation-id="promptSearchButton"]')) kind = 'prompt';
                    else if (w.querySelector('input[type="radio"]')) kind = 'radio';
                    else if (w.querySelector('input[type="checkbox"]')) kind = 'checkbox';
                    else if (w.querySelector('[data-automation-id*="dateSection"], input[data-automation-id*="date" i]')) kind = 'date';
                    const radios = Array.from(w.querySelectorAll('input[type="radio"]')).map(r => {
                        const l = (r.id && document.querySelector(`label[for="${CSS.escape(r.id)}"]`)) || r.closest('label');
                        return {text: ((l && l.innerText) || r.value || '').trim(), id: r.id || ''};
                    });
                    return {key: String(i), label: labelOf(w), kind, radios};
                }).filter(f => f.label);
            }""") or []
        except Exception:
            return 0

        fixed = 0
        for f in fields[:8]:
            label, kind = f["label"], f["kind"]
            if kind in ("date", "checkbox") or OPT_IN_RE.search(label):
                continue  # dates and tick-boxes (consents, opt-ins) are left for a human
            wrap = page.locator(f"[data-cr-fix='{f['key']}']").first
            chosen = None
            try:
                if wrap.count() == 0:
                    continue
                if kind == "listbox":
                    btn = wrap.locator("button[aria-haspopup='listbox']").first
                    self._human_click(page, btn)
                    opts: List[str] = []
                    for _ in range(10):
                        page.wait_for_timeout(250)
                        opts = [o for o in self._visible_option_texts(page)
                                if o and o.strip().lower() not in ("select one", "select an option", "choose one", "--")]
                        if opts:
                            break
                    ans = self._choose_answer(label, "select", opts, company, job_title) if opts else None
                    idx = self.healer._pick_best_option_index(opts, ans) if ans else None
                    if idx is None:
                        page.keyboard.press("Escape")
                        continue
                    chosen = opts[idx]
                    self._click_option(page, chosen)
                elif kind == "prompt":
                    inp = wrap.locator("input").first
                    ans = self._choose_answer(label, "select", [], company, job_title)
                    self._human_click(page, inp)
                    if ans:
                        self._human_type(page, inp, ans[:40])
                        inp.press("Enter")
                    for _level in range(2):  # Workday prompts can nest: category, then the item
                        page.wait_for_timeout(900)
                        opts = self._visible_option_texts(page)
                        idx = self.healer._pick_best_option_index(opts, ans or "") if opts else None
                        if idx is None and opts:
                            pick = self._choose_answer(label, "select", opts, company, job_title)
                            idx = self.healer._pick_best_option_index(opts, pick) if pick else None
                        if idx is None:
                            break
                        chosen = opts[idx]
                        self._click_option(page, chosen)
                        if wrap.locator("[data-automation-id='selectedItem']").count() > 0:
                            break
                    page.keyboard.press("Escape")
                elif kind == "radio":
                    radios = [r for r in f.get("radios") or [] if r.get("text")]
                    opts = [r["text"] for r in radios]
                    ans = self._choose_answer(label, "radio", opts, company, job_title) if opts else None
                    idx = self.healer._pick_best_option_index(opts, ans) if ans else None
                    if idx is None:
                        continue
                    chosen = opts[idx]
                    rid = radios[idx]["id"]
                    target = page.locator(f"label[for={json.dumps(rid)}]").first if rid else None
                    if target is None or target.count() == 0:
                        target = page.locator(f"[id={json.dumps(rid)}]").first if rid else None
                    if target is None or target.count() == 0:
                        continue
                    self._human_click(page, target)
                else:
                    box = wrap.locator("textarea, input:not([type='hidden']):not([type='file'])").first
                    is_essay = box.evaluate("e => e.tagName === 'TEXTAREA'")
                    ans = self._choose_answer(label, "textarea" if is_essay else "text", [], company, job_title)
                    if not ans:
                        continue
                    chosen = ans
                    self._human_type(page, box, ans)
                page.wait_for_timeout(400)
            except Exception:
                try:
                    page.keyboard.press("Escape")
                except Exception:
                    pass
                continue
            if kind == "radio" and chosen:
                try:
                    rid = f["radios"][[r["text"] for r in f["radios"] if r.get("text")].index(chosen)]["id"]
                    if not page.locator(f"[id={json.dumps(rid)}]").first.is_checked():
                        chosen = None
                except Exception:
                    chosen = None
            if chosen and self._workday_fields_filled(page, [label]):
                fixed += 1
                report["fields_filled"].append({"field": "error_answer", "label": f"[Answered error] {label}",
                                                "value": str(chosen)[:120], "type": "error_answer"})
                report.setdefault("warnings", []).append(f"Answered blocking question '{label[:80]}' with '{str(chosen)[:60]}'.")
        clear_tags(page)
        return fixed

    def _review_workday_step(self, page: Page, company: str, job_title: str, report: Dict[str, Any], since_idx: int) -> None:
        """Before Save and Continue on a question step: keyword rules + the local 7B model check this step's answers and
        correct what they agree is wrong (answer_review.py). Never waits for a person; never raises."""
        try:
            import answer_audit
            import answer_review
            _importlib.reload(answer_audit)
            _importlib.reload(answer_review)
        except Exception as e:
            report.setdefault("warnings", []).append(f"Answer review unavailable: {e}")
            return
        items: List[Dict[str, Any]] = []
        for f in (report.get("fields_filled") or [])[since_idx:]:
            ftype = str(f.get("type") or "")
            label, value = str(f.get("label") or "").strip(), str(f.get("value") or "").strip()
            label = re.sub(r"^\[[^\]]*\]\s*", "", label)  # "[Answered error] ..." entries
            if not label or not value or ftype in ("file", "auth", "checkbox", "checkbox_group", "workday_date", "skills", "workday_experience"):
                continue
            kind_ftype = "select" if ftype in ("workday_select", "workday_radio", "select", "radio", "prompt", "error_answer") else ("textarea" if len(value) > 120 else "text")
            it = {"label": label, "value": value, "report_label": f.get("label"), "ftype": kind_ftype}
            it["load_options"] = (lambda lbl=label: self._workday_options_for_label(page, lbl))
            items.append(it)

        src_by_label = {}
        for e in getattr(self.qe, "answer_log", None) or []:
            if isinstance(e, dict) and e.get("label"):
                src_by_label[str(e["label"]).strip()[:75].lower()] = str(e.get("source") or "")
        for it in items:
            it["source"] = src_by_label.get(it["label"][:75].lower(), "")

        def apply_fn(it: Dict[str, Any], new: str) -> bool:
            return self._set_workday_answer(page, it["label"], new)

        try:
            import answer_review as _ar
            _ar.review_and_fix(items, apply_fn, self.qe, report, company, job_title)
        except Exception as e:
            report.setdefault("warnings", []).append(f"Answer review failed: {str(e)[:120]}")
        clear_tags(page)

    _WD_TAG_BY_LABEL_JS = r"""(lbl) => {
        const norm = t => (t || '').replace(/\*/g, '').replace(/\s+/g, ' ').trim().toLowerCase();
        const want = norm(lbl).slice(0, 75);
        document.querySelectorAll('[data-cr-fix]').forEach(w => w.removeAttribute('data-cr-fix'));
        const leaves = Array.from(document.querySelectorAll('[data-automation-id^="formField"]'))
            .filter(w => w.offsetParent !== null && !w.querySelector('[data-automation-id^="formField"]'))
            .map(w => { const l = w.querySelector('[data-automation-id="formLabel"], label, legend'); return {w, t: norm(l && l.innerText)}; })
            .filter(x => x.t);
        // the same question, never a look-alike: exact (first 75 chars), else the recorded label is this label plus its
        // option text ("Question? Yes No"); and only when exactly one field qualifies
        let hits = leaves.filter(x => x.t.slice(0, 75) === want);
        if (!hits.length) hits = leaves.filter(x => x.t.length >= 12 && want.startsWith(x.t));
        if (hits.length !== 1) return null;
        const w = hits[0].w;
        w.setAttribute('data-cr-fix', 'r');
        let kind = 'text';
        if (w.querySelector('button[aria-haspopup="listbox"]')) kind = 'listbox';
        else if (w.querySelector('[data-automation-id="multiSelectContainer"], [data-automation-id="promptIcon"]')) kind = 'prompt';
        else if (w.querySelector('input[type="radio"]')) kind = 'radio';
        else if (w.querySelector('input[type="checkbox"]')) kind = 'checkbox';
        const radios = Array.from(w.querySelectorAll('input[type="radio"]')).map(r => {
            const l = (r.id && document.querySelector(`label[for="${CSS.escape(r.id)}"]`)) || r.closest('label');
            return {text: ((l && l.innerText) || r.value || '').trim(), id: r.id || ''};
        });
        return {kind, radios};
    }"""

    def _workday_options_for_label(self, page: Page, label: str) -> List[str]:
        try:
            info = page.evaluate(self._WD_TAG_BY_LABEL_JS, label)
            if not info:
                return []
            if info["kind"] == "radio":
                return [r["text"] for r in info["radios"] if r.get("text")]
            if info["kind"] != "listbox":
                return []
            self._human_click(page, page.locator("[data-cr-fix='r'] button[aria-haspopup='listbox']").first)
            opts: List[str] = []
            for _ in range(8):
                page.wait_for_timeout(250)
                opts = [o for o in self._visible_option_texts(page) if o.strip().lower() not in ("select one", "select an option", "choose one", "--")]
                if opts:
                    break
            page.keyboard.press("Escape")
            return opts
        except Exception:
            try:
                page.keyboard.press("Escape")
            except Exception:
                pass
            return []

    def _set_workday_answer(self, page: Page, label: str, answer: str) -> bool:
        """Sets the field with this label to `answer` (a listbox option, a radio choice, or text). True when it took."""
        try:
            info = page.evaluate(self._WD_TAG_BY_LABEL_JS, label)
            if not info:
                return False
            wrap = page.locator("[data-cr-fix='r']").first
            if info["kind"] == "listbox":
                self._human_click(page, wrap.locator("button[aria-haspopup='listbox']").first)
                for _ in range(8):
                    page.wait_for_timeout(250)
                    if answer in self._visible_option_texts(page):
                        break
                if answer not in self._visible_option_texts(page):
                    page.keyboard.press("Escape")
                    return False
                self._click_option(page, answer)
                page.wait_for_timeout(400)
                shown = (wrap.locator("button[aria-haspopup='listbox']").first.inner_text() or "").strip()
                return shown == answer
            if info["kind"] == "radio":
                hit = next((r for r in info["radios"] if r.get("text", "").strip().lower() == answer.strip().lower() and r.get("id")), None)
                if not hit:
                    return False
                target = page.locator(f"label[for={json.dumps(hit['id'])}]").first
                if target.count() == 0:
                    target = page.locator(f"[id={json.dumps(hit['id'])}]").first
                self._human_click(page, target)
                page.wait_for_timeout(300)
                return page.locator(f"[id={json.dumps(hit['id'])}]").first.is_checked()
            if info["kind"] == "text":
                box = wrap.locator("textarea, input:not([type='hidden']):not([type='file'])").first
                if box.count() == 0:
                    return False
                self._human_type(page, box, answer)
                return True
            return False
        except Exception:
            try:
                page.keyboard.press("Escape")
            except Exception:
                pass
            return False

    def _is_url_already_applied(self, url: str) -> bool:
        """Checks if this specific job URL has already been recorded as submitted in workday_accounts.json."""
        if not url or not os.path.exists(WORKDAY_VAULT_PATH):
            return False
        try:
            with open(WORKDAY_VAULT_PATH, "r", encoding="utf-8") as f:
                vault = json.load(f)
            # 1. Check historical_applications
            for hist in vault.get("historical_applications", []):
                h_url = hist.get("url", "") if isinstance(hist, dict) else ""
                if h_url and (h_url == url or h_url.split("?")[0] == url.split("?")[0]):
                    return True
            # 2. Check tenants_by_host applied_job_urls
            parsed = urllib.parse.urlsplit(url)
            host = parsed.netloc.lower()
            if host:
                entry = vault.get("tenants_by_host", {}).get(host, {})
                for a_url in entry.get("applied_job_urls", []):
                    if a_url and (a_url == url or a_url.split("?")[0] == url.split("?")[0]):
                        return True
        except Exception:
            pass
        return False

    def _record_workday_application_success(self, url: str, company: str = "") -> None:
        """Persists submitted job URL to workday_accounts.json historical_applications & applied_job_urls."""
        if not url or not os.path.exists(WORKDAY_VAULT_PATH):
            return
        try:
            with open(WORKDAY_VAULT_PATH, "r", encoding="utf-8") as f:
                vault = json.load(f)
            parsed = urllib.parse.urlsplit(url)
            host = parsed.netloc.lower()
            if not host:
                return
            tenant = host.split(".")[0]
            entry = vault.setdefault("tenants_by_host", {}).setdefault(host, {
                "company": (company or "").strip() or tenant.capitalize(),
                "host": host,
                "tenant": tenant,
                "site": "",
                "credentials": [],
                "login_urls": [],
                "applied_job_urls": []
            })
            applied = entry.setdefault("applied_job_urls", [])
            if url not in applied:
                applied.append(url)
            vault.setdefault("tenants_by_slug", {})[tenant] = entry

            hist = vault.setdefault("historical_applications", [])
            existing = any((h.get("url") == url or h.get("url", "").split("?")[0] == url.split("?")[0]) for h in hist if isinstance(h, dict))
            if not existing:
                hist.append({
                    "company": (company or entry.get("company", "")).strip(),
                    "ats": "Workday",
                    "role_slug": url.split("/")[-1] if url else "",
                    "url": url
                })
            atomic_write_json(WORKDAY_VAULT_PATH, vault)
        except Exception:
            pass

    def _get_vault_credentials_for_url(self, url: str, company: str = "") -> List[Tuple[str, str]]:
        """
        Looks up tenant-specific saved Workday logins in workday_accounts.json.
        STRICT RULE: Only returns credentials if this specific Workday host, tenant slug,
        or company has a matching entry in workday_accounts.json. NEVER returns global
        fallback lists for unknown tenants (so new companies go straight to Create Account).
        """
        results: List[Tuple[str, str]] = []
        if not os.path.exists(WORKDAY_VAULT_PATH):
            return results
        try:
            with open(WORKDAY_VAULT_PATH, "r", encoding="utf-8") as f:
                vault = json.load(f)
            parsed = urllib.parse.urlsplit(url)
            host = parsed.netloc.lower()
            tenant = host.split(".")[0] if host else ""
            entry = vault.get("tenants_by_host", {}).get(host) or vault.get("tenants_by_slug", {}).get(tenant)
            if not entry and company:
                comp_norm = re.sub(r"[^a-z0-9]", "", company.lower())
                if comp_norm:
                    for h_ent in vault.get("tenants_by_host", {}).values():
                        v_comp = re.sub(r"[^a-z0-9]", "", (h_ent.get("company") or "").lower())
                        if v_comp and v_comp == comp_norm:
                            entry = h_ent
                            break
            if entry:
                for cred in entry.get("credentials", []):
                    u = (cred.get("username") or "").strip()
                    p = (cred.get("password") or "").strip()
                    if u and p and (u, p) not in results:
                        results.append((u, p))
        except Exception:
            pass
        return results

    def _save_working_credential_to_vault(self, url: str, username: str, password: str, company: str = "") -> None:
        """Persists newly verified or created Workday tenant credentials back to workday_accounts.json."""
        try:
            vault: Dict[str, Any] = {"default_workday_credentials": [], "tenants_by_host": {}, "tenants_by_slug": {}, "historical_applications": []}
            if os.path.exists(WORKDAY_VAULT_PATH):
                with open(WORKDAY_VAULT_PATH, "r", encoding="utf-8") as f:
                    vault = json.load(f)
            parsed = urllib.parse.urlsplit(url)
            host = parsed.netloc.lower()
            if not host:
                return
            tenant = host.split(".")[0]
            parts = [p for p in parsed.path.split("/") if p]
            if parts and re.match(r"^[a-z]{2}(-[A-Z]{2})?$", parts[0]):
                parts = parts[1:]
            site = parts[0] if parts else ""
            entry = vault.setdefault("tenants_by_host", {}).setdefault(host, {
                "company": (company or "").strip() or tenant.capitalize(),
                "host": host,
                "tenant": tenant,
                "site": site,
                "credentials": [],
                "login_urls": [],
                "applied_job_urls": []
            })
            if company and (not entry.get("company") or entry.get("company", "").lower() == tenant.lower()):
                entry["company"] = company.strip()
            cred = {"username": username, "password": password}
            existing_creds = entry.setdefault("credentials", [])
            if cred in existing_creds:
                existing_creds.remove(cred)
            existing_creds.insert(0, cred)
            entry["credentials"] = existing_creds[:2]
            vault.setdefault("tenants_by_slug", {})[tenant] = entry
            atomic_write_json(WORKDAY_VAULT_PATH, vault)
        except Exception:
            pass

    def _get_active_auth_scope(self, page: Page):
        """
        Returns the active modal/dialog element if an auth popup is open,
        otherwise returns the page object itself.
        This guarantees that input fills and button clicks target the visible dialog
        rather than obscured background elements.
        """
        modal_selectors = [
            "[role='dialog']:visible",
            "[aria-modal='true']:visible",
            "[data-automation-id='wd-popup-content']:visible",
            "[data-automation-id*='popup']:visible",
            "div.wd-popup:visible",
            "div[class*='Modal']:visible",
            "div[class*='Popup']:visible",
        ]
        for sel in modal_selectors:
            try:
                modals = page.locator(sel)
                cnt = modals.count()
                for i in range(cnt):
                    m = modals.nth(i)
                    if m.is_visible() and m.locator(
                        "input[type='password'], input[data-automation-id='password'], input[data-automation-id='email'], button[data-automation-id='signInSubmitButton'], button[data-automation-id='createAccountSubmitButton']"
                    ).count() > 0:
                        return m
            except Exception:
                continue
        return page

    def _click_auth_submit_button(self, scope, page: Page, is_sign_in: bool = True) -> bool:
        """
        Clicks the Workday Sign In or Create Account submit button,
        specifically targeting div[data-automation-id='click_filter'] or the button itself.
        """
        auto_id = "signInSubmitButton" if is_sign_in else "createAccountSubmitButton"
        btn_text = "Sign In" if is_sign_in else "Create Account"
        selectors = [
            f"[data-automation-id='{auto_id}'] div[data-automation-id='click_filter']",
            "div[data-automation-id='click_filter']",
            f"button[data-automation-id='{auto_id}']",
            f"[data-automation-id='{auto_id}']",
            f"button:has-text({json.dumps(btn_text)})",
        ]
        for sel in selectors:
            try:
                loc = scope.locator(sel).first
                if loc.count() > 0 and loc.is_visible():
                    loc.scroll_into_view_if_needed()
                    loc.click(force=True)
                    return True
            except Exception:
                pass
        # Fallback to page level
        try:
            loc = page.locator(f"[data-automation-id='{auto_id}']").first
            if loc.count() > 0 and loc.is_visible():
                loc.click(force=True)
                return True
        except Exception:
            pass
        return False

    @staticmethod
    def _has_verification_prompt(page: Page) -> bool:
        """Returns True if the current Workday page displays an email verification or security code prompt."""
        try:
            body_txt = (page.locator("body").text_content() or "").lower()
            return any(phrase in body_txt for phrase in (
                "check your email",
                "verify your email",
                "verify your account",
                "verify your candidate account",
                "confirm your email",
                "an email has been sent to you",
                "verification email sent",
                "sent a verification link",
                "enter the code",
                "security code",
            ))
        except Exception:
            return False

    def _check_and_handle_email_verification(
        self, page: Page, report: Dict[str, Any], force_poll: bool = False
    ) -> bool:
        """
        Detects if Workday is presenting an email verification or OTP gate (or if Create Account
        just completed with positive confirmation and awaits email activation), and polls Gmail (CLI + IMAP)
        filtered to this specific Workday tenant host to complete verification.
        """
        try:
            needs_verify = force_poll or self._has_verification_prompt(page)
            if not needs_verify:
                return False

            parsed_host = urllib.parse.urlsplit(page.url or "").netloc.lower()
            report["fields_filled"].append({
                "field": "workday_verification_gate",
                "label": "Workday Email Verification Gate Encountered",
                "value": f"Polling Gmail for {parsed_host or 'Workday'}",
                "type": "auth"
            })

            try:
                from email_code_fetcher import fetch_workday_verification_link_or_code
                res = fetch_workday_verification_link_or_code(max_wait_seconds=55, tenant_host=parsed_host)
                if res:
                    if res.get("type") == "url":
                        vurl = res["value"]
                        report["fields_filled"].append({
                            "field": "workday_activation_url",
                            "label": "Workday Verification Link Activated",
                            "value": vurl,
                            "type": "auth"
                        })
                        v_page = page.context.new_page()
                        try:
                            v_page.goto(vurl, wait_until="domcontentloaded", timeout=25000)
                            v_page.wait_for_timeout(3500)
                        finally:
                            try:
                                v_page.close()
                            except Exception:
                                pass
                        page.reload(wait_until="domcontentloaded")
                        page.wait_for_timeout(3000)
                        return True
                    elif res.get("type") == "code":
                        code = res["value"]
                        code_inp = page.locator("input[data-automation-id='verificationCode'], input[name*='code' i], input[id*='code' i]").first
                        if code_inp.count() > 0 and code_inp.is_visible():
                            code_inp.fill(code)
                            page.wait_for_timeout(300)
                            page.locator("button[data-automation-id='submitButton'], button:has-text('Submit'), button:has-text('Verify')").first.click(force=True)
                            page.wait_for_timeout(4000)
                            return True
            except Exception as e:
                report["errors"].append(f"Workday verification email fetch error: {e}")
        except Exception:
            pass
        return False

    def _on_signed_in_home(self, page: Page) -> bool:
        """Signed in, but Workday parked us on Candidate Home ('Welcome, <name>' / My Applications)
        instead of the job's application. Amgen did this after a good sign-in, and the filler read it
        as a failed sign-in and sat in the 10-minute human wait."""
        try:
            if page.locator("[data-automation-id='progressBarActiveStep']").count() > 0:
                return False
            pw = page.locator("input[type='password']")
            if any(pw.nth(i).is_visible() for i in range(min(pw.count(), 3))):
                return False
            u = (page.url or "").lower()
            if "userhome" in u or "candidatehome" in u:
                return True
            body = (page.locator("body").inner_text(timeout=3000) or "").lower()[:4000]
            return "my applications" in body and ("welcome," in body or "candidate home" in body or "my tasks" in body)
        except Exception:
            return False

    def _wd_home_reentry(self, page: Page, url: str, report: Dict[str, Any]) -> bool:
        """From Candidate Home, go back to the job and open its application (at most twice per job).
        Returns True when it tried, so the step loop looks again instead of declaring auth_failed."""
        if not url or not self._on_signed_in_home(page):
            return False
        tries = report.get("_wd_home_reentries", 0)
        if tries >= 2:
            return False
        report["_wd_home_reentries"] = tries + 1
        report.setdefault("warnings", []).append("Workday: signed in but landed on Candidate Home; went back to the job's application.")
        report["errors"] = [e for e in report.get("errors", []) if "authentication could not be completed" not in str(e).lower()
                            and "authentication not completed" not in str(e).lower()]
        if report.get("status") == "auth_failed":
            report["status"] = "pending"
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=25000)
            page.wait_for_timeout(3500)
            adv = page.locator(
                "a[data-automation-id='continueButton'], button[data-automation-id='continueButton'], "
                "a[data-automation-id='adventureButton'], button[data-automation-id='adventureButton'], "
                "a[data-automation-id='applyButton'], button[data-automation-id='applyButton']"
            ).first
            if adv.count() > 0 and adv.is_visible():
                self._human_click(page, adv)
                page.wait_for_timeout(2500)
            for _ in range(6):
                man = page.locator(
                    "a[data-automation-id='applyManually'], button[data-automation-id='applyManually'], "
                    "[data-automation-id='applyManually'], a:has-text('Apply Manually'), button:has-text('Apply Manually')"
                ).first
                if man.count() > 0 and man.is_visible():
                    self._human_click(page, man)
                    page.wait_for_timeout(4500)
                    break
                if page.locator("[data-automation-id='progressBarActiveStep']").count() > 0:
                    break
                page.wait_for_timeout(800)
        except Exception as exc:
            report.setdefault("warnings", []).append(f"Workday: going back to the job from Candidate Home failed ({type(exc).__name__}).")
        return True

    def _is_authenticated(self, page: Page) -> bool:
        """Determines if the session has passed authentication into the Workday application wizard."""
        try:
            scope = self._get_active_auth_scope(page)

            # 1. If any password inputs are present and visible in the active scope or page, NOT authenticated
            pw_loc = scope.locator("input[data-automation-id='password'], input[type='password'], input[data-automation-id='verifyPassword']")
            for i in range(min(pw_loc.count(), 3)):
                if pw_loc.nth(i).is_visible():
                    return False

            # 2. If Sign In or Create Account submit buttons are visible, NOT authenticated
            auth_btns = scope.locator("button[data-automation-id='signInSubmitButton'], button[data-automation-id='createAccountSubmitButton'], [data-automation-id='signInSubmitButton'], [data-automation-id='createAccountSubmitButton']")
            for i in range(min(auth_btns.count(), 2)):
                if auth_btns.nth(i).is_visible():
                    return False

            # 3. Check active wizard step
            active_step = page.locator("[data-automation-id='progressBarActiveStep'], [data-automation-id='wizardStep']").first
            if active_step.count() > 0:
                st = (active_step.inner_text() or "").strip().lower()
                if "create account" in st or "sign in" in st or "login" in st:
                    return False
                if any(step in st for step in ["information", "experience", "question", "voluntary", "disclosure", "identify", "review"]):
                    return True

            # 4. If wizard navigation button exists (Save and Continue / Next), authenticated
            if page.locator("button[data-automation-id='pageFooterNextButton'], button[data-automation-id='bottom-navigation-next-button']").count() > 0:
                return True
        except Exception:
            pass
        return False

    def _authenticate_workday(self, page: Page, report: Dict[str, Any], company: str = "") -> None:
        if self._is_authenticated(page):
            return

        def _click_email_sso_if_present() -> None:
            try:
                email_sso_btn = page.locator(
                    "button:has-text('Sign in with email'), a:has-text('Sign in with email'), "
                    "button:has-text('Create account with email'), a:has-text('Create account with email'), "
                    "button:has-text('Continue with email'), [data-automation-id='signInWithEmailButton']"
                ).first
                if email_sso_btn.count() > 0 and email_sso_btn.is_visible():
                    self._human_click(page, email_sso_btn)
                    page.wait_for_timeout(1800)
            except Exception:
                pass

        # Handle Workday SSO gate ('Sign in with Apple' / 'Sign in with Google' / 'Sign in with email')
        _click_email_sso_if_present()

        contact = self.qe.profile["contact"]
        pmode = (contact.get("portal_email_mode") or "").lower()
        use_junk = bool(contact.get("use_junk_for_portals", False)) or (pmode == "junk")
        careers_email = contact.get("careers_email", "")
        junk_email = contact.get("portal_email", "")
        main_email = contact.get("resume_email") or contact.get("email", "")
        if pmode == "careers":
            preferred_email = careers_email
        elif use_junk:
            preferred_email = junk_email
        else:
            preferred_email = main_email

        def safe_fill_input(loc, value: str) -> bool:
            try:
                if loc.count() > 0:
                    el = loc.first
                    self._human_type(page, el, value)
                    curr = (el.input_value() or "").strip()
                    if curr != value:
                        el.click(force=True)
                        el.press("Meta+A")
                        el.press("Backspace")
                        el.press_sequentially(value, delay=random.randint(45, 85))
                        el.dispatch_event("input")
                        el.dispatch_event("change")
                    return True
            except Exception:
                try:
                    if loc.count() > 0:
                        loc.first.click(force=True)
                        page.keyboard.press("Meta+A")
                        page.keyboard.press("Backspace")
                        page.keyboard.type(value, delay=random.randint(45, 85))
                        return True
                except Exception:
                    pass
            return False

        def is_create_account_active(curr_scope) -> bool:
            try:
                vpw = curr_scope.locator("input[data-automation-id='verifyPassword'], input[id*='verify' i], input[name*='verify' i], input[id*='confirm' i], input[name*='confirm' i]")
                for i in range(vpw.count()):
                    if vpw.nth(i).is_visible():
                        return True
                ca_submit = curr_scope.locator("button[data-automation-id='createAccountSubmitButton'], [data-automation-id='createAccountSubmitButton']")
                for i in range(ca_submit.count()):
                    if ca_submit.nth(i).is_visible():
                        return True
                pw_inputs = curr_scope.locator("input[type='password'], input[data-automation-id='password']")
                vis_pw = sum(1 for i in range(pw_inputs.count()) if pw_inputs.nth(i).is_visible())
                if vis_pw >= 2:
                    return True
            except Exception:
                pass
            return False

        def is_sign_in_active(curr_scope) -> bool:
            try:
                si_submit = curr_scope.locator("button[data-automation-id='signInSubmitButton'], [data-automation-id='signInSubmitButton']")
                for i in range(si_submit.count()):
                    if si_submit.nth(i).is_visible():
                        return True
            except Exception:
                pass
            return False

        def switch_to_sign_in() -> bool:
            try:
                si_link = page.locator(
                    "button[data-automation-id='auth_signin_link'], "
                    "button[data-automation-id='signInLink'], "
                    "a[data-automation-id='auth_signin_link'], "
                    "a[data-automation-id='signInLink'], "
                    "[data-automation-id='auth_signin_link'], "
                    "[data-automation-id='signInLink'], "
                    "[data-automation-id='createAccount_signInLink'], "
                    "a:has-text('Sign In'), "
                    "button:has-text('Sign In'):not([data-automation-id='signInSubmitButton']), "
                    "a[href*='login']"
                ).first
                if si_link.count() > 0:
                    si_link.scroll_into_view_if_needed()
                    si_link.click(force=True)
                    page.wait_for_timeout(1800)
                    _click_email_sso_if_present()
                    return True
            except Exception:
                pass
            return False

        def switch_to_create_account() -> bool:
            try:
                ca_link = page.locator(
                    "button[data-automation-id='createAccountLink'], "
                    "a[data-automation-id='createAccountLink'], "
                    "[data-automation-id='createAccountLink'], "
                    "[data-automation-id='signIn_createAccountLink'], "
                    "button:has-text('Create Account'):not([data-automation-id='createAccountSubmitButton']), "
                    "a:has-text('Create Account')"
                ).first
                if ca_link.count() > 0:
                    ca_link.scroll_into_view_if_needed()
                    ca_link.click(force=True)
                    page.wait_for_timeout(1800)
                    _click_email_sso_if_present()
                    return True
            except Exception:
                pass
            return False

        def _collect_auth_error_text() -> str:
            """
            Collects visible Workday authentication error messages while ignoring
            verification-email-sent banners that Workday renders inside [role='alert'].
            """
            collected: List[str] = []
            err_loc = page.locator("[data-automation-id='errorMessage'], [data-automation-id='errorHeading'], [role='alert'], .css-error")
            for i in range(min(err_loc.count(), 6)):
                try:
                    el = err_loc.nth(i)
                    if not el.is_visible():
                        continue
                    txt = (el.text_content() or "").strip().lower()
                    if not txt:
                        continue
                    if any(vp in txt for vp in (
                        "an email has been sent to you",
                        "please verify your account",
                        "verify your email",
                        "verify your candidate account",
                        "check your email",
                        "verification email sent",
                    )):
                        continue
                    collected.append(txt)
                except Exception:
                    pass
            return " ".join(collected).strip()

        def _detect_min_password_length(curr_scope) -> int:
            """
            Inspects the visible Password Requirements block on the Create Account view
            for explicit character length rules (e.g. 'A minimum of 12 characters', 'At least 12 characters').
            """
            min_len = 8
            try:
                txt = ""
                try:
                    txt = (curr_scope.text_content() or "")
                except Exception:
                    txt = ""
                if not txt or "password" not in txt.lower():
                    txt = (page.locator("body").text_content() or "")
                for pat in (
                    r"(?:minimum(?:\s+of)?|at\s+least|min\.?)\s*(\d+)\s*characters?",
                    r"(\d+)\s*(?:\+|or\s+more|minimum)\s*characters?",
                    r"between\s*(\d+)\s*(?:and|-|to)\s*\d+\s*characters?",
                ):
                    for m in re.finditer(pat, txt, flags=re.IGNORECASE):
                        val = int(m.group(1))
                        if 8 <= val <= 64 and val > min_len:
                            min_len = val
            except Exception:
                pass
            return min_len

        auth_email_sel = "input[data-automation-id='email'], input#email, input[type='email'], input[name*='email' i]:not([data-automation-id='beecatcher'])"
        pw_first_sel = "input[data-automation-id='password'], input[type='password'], input[id*='password' i], input[name*='password' i]"
        pw_verify_sel = "input[data-automation-id='verifyPassword'], input[id*='verify' i], input[name*='verify' i], input[id*='confirm' i], input[name*='confirm' i]"
        ca_cb_sel = "input[data-automation-id='createAccountCheckbox'], input[type='checkbox']"

        # Look up ONLY the credentials explicitly saved for this Workday tenant in workday_accounts.json!
        # If this company/tenant is NOT in workday_accounts.json, candidate_logins is empty [] and we skip Sign In completely!
        candidate_logins: List[Tuple[str, str]] = self._get_vault_credentials_for_url(page.url, company=company)

        def _complete_sign_in_after_verification(
            email_val: str, pw_candidates: List[str], label_text: str = "Workday Portal Authentication (Verified & Signed In)"
        ) -> bool:
            if self._is_authenticated(page):
                chosen_pw = pw_candidates[0] if pw_candidates else self.workday_password
                self._save_working_credential_to_vault(page.url, email_val, chosen_pw, company=company)
                report["fields_filled"].append({
                    "field": "workday_auth",
                    "label": label_text,
                    "value": f"{email_val} ({self._pw_hint(chosen_pw)})",
                    "type": "auth"
                })
                return True
            _click_email_sso_if_present()
            curr_scope = self._get_active_auth_scope(page)
            if is_create_account_active(curr_scope):
                switch_to_sign_in()
                page.wait_for_timeout(1200)
                curr_scope = self._get_active_auth_scope(page)
            for pw_try in pw_candidates:
                if not pw_try:
                    continue
                curr_scope = self._get_active_auth_scope(page)
                if is_sign_in_active(curr_scope) or curr_scope.locator(auth_email_sel).count() > 0:
                    safe_fill_input(curr_scope.locator(auth_email_sel), email_val)
                    safe_fill_input(curr_scope.locator(pw_first_sel), pw_try)
                    page.wait_for_timeout(350)
                    self._click_auth_submit_button(curr_scope, page, is_sign_in=True)
                    page.wait_for_timeout(4500)
                if self._is_authenticated(page):
                    self._save_working_credential_to_vault(page.url, email_val, pw_try, company=company)
                    report["fields_filled"].append({
                        "field": "workday_auth",
                        "label": label_text,
                        "value": f"{email_val} ({self._pw_hint(pw_try)})",
                        "type": "auth"
                    })
                    return True
            return False

        # 0. If the page is ALREADY displaying 'An email has been sent to you. Please verify your account.'
        # (e.g. on a second auth check right after account creation), handle verification & sign-in immediately!
        if self._has_verification_prompt(page):
            fallback_pws: List[str] = []
            for _, v_pw in candidate_logins:
                if v_pw not in fallback_pws:
                    fallback_pws.append(v_pw)
            for d_pw in (self.workday_password, self.workday_fallback_password):
                if d_pw and d_pw not in fallback_pws:
                    fallback_pws.append(d_pw)
            verify_email = candidate_logins[0][0] if candidate_logins else preferred_email
            if self._check_and_handle_email_verification(page, report, force_poll=True):
                if _complete_sign_in_after_verification(verify_email, fallback_pws):
                    return

        # 1. Scope active authentication UI (dialog modal if present, else page)
        scope = self._get_active_auth_scope(page)

        # 2. Attempt Sign In ONLY when candidate_logins exist for this tenant in workday_accounts.json!
        if candidate_logins:
            if is_create_account_active(scope):
                switch_to_sign_in()
                page.wait_for_timeout(1200)
                scope = self._get_active_auth_scope(page)

            if is_sign_in_active(scope) or not is_create_account_active(scope):
                for try_email, try_pw in candidate_logins[:2]:
                    if self._is_authenticated(page):
                        break
                    scope = self._get_active_auth_scope(page)
                    if is_create_account_active(scope):
                        break

                    em_loc = scope.locator(auth_email_sel)
                    pw_loc = scope.locator(pw_first_sel)
                    if em_loc.count() == 0 or pw_loc.count() == 0:
                        break

                    safe_fill_input(em_loc, try_email)
                    safe_fill_input(pw_loc, try_pw)
                    page.wait_for_timeout(350)

                    self._click_auth_submit_button(scope, page, is_sign_in=True)
                    page.wait_for_timeout(4000)

                    if self._is_authenticated(page):
                        self._save_working_credential_to_vault(page.url, try_email, try_pw, company=company)
                        report["fields_filled"].append({
                            "field": "workday_auth",
                            "label": "Workday Portal Authentication (Sign In)",
                            "value": f"{try_email} ({self._pw_hint(try_pw)})",
                            "type": "auth"
                        })
                        return

                    # Check if email verification gate was presented after Sign In attempt
                    if self._check_and_handle_email_verification(page, report):
                        if _complete_sign_in_after_verification(try_email, [try_pw]):
                            return

        # 4. Create Account flow (runs immediately if tenant is not in workday_accounts.json, or if saved login failed)
        if not self._is_authenticated(page):
            scope = self._get_active_auth_scope(page)
            if not is_create_account_active(scope):
                switch_to_create_account()
                page.wait_for_timeout(1500)
                scope = self._get_active_auth_scope(page)

            create_email = preferred_email
            # Pre-detect if this Workday tenant requires 12+ character passwords on Create Account:
            # - Standard tenants (< 11 chars required): try WORKDAY_PASSWORD first, fall back to WORKDAY_FALLBACK_PASSWORD on password validation error.
            # - 12+ char tenants (e.g. Fiserv, Northrop Grumman): start directly with WORKDAY_FALLBACK_PASSWORD (17 chars).
            req_min_len = _detect_min_password_length(scope)
            if req_min_len > len(self.workday_password):
                create_pw_candidates = [self.workday_fallback_password, self.workday_password]
            else:
                create_pw_candidates = [self.workday_password, self.workday_fallback_password]
            # Deduplicate while preserving order
            seen_pws = set()
            ordered_create_pws: List[str] = []
            for p_cand in create_pw_candidates:
                if p_cand and p_cand not in seen_pws:
                    seen_pws.add(p_cand)
                    ordered_create_pws.append(p_cand)

            err_txt = ""
            for create_pw in ordered_create_pws:
                if self._is_authenticated(page):
                    break
                scope = self._get_active_auth_scope(page)
                if not is_create_account_active(scope):
                    break

                # 4a. Email
                em_loc = scope.locator(auth_email_sel)
                safe_fill_input(em_loc, create_email)

                # 4b. Password (first password input)
                all_pws = scope.locator("input[data-automation-id='password'], input[type='password'], input[id*='password' i]")
                pw_loc = scope.locator("input[data-automation-id='password']").first
                if pw_loc.count() == 0 or not pw_loc.is_visible():
                    pw_loc = all_pws.first if all_pws.count() > 0 else pw_loc
                safe_fill_input(pw_loc, create_pw)

                # 4c. Verify Password (second password input)
                vpw_loc = scope.locator(pw_verify_sel).first
                if vpw_loc.count() == 0 or not vpw_loc.is_visible():
                    vpw_loc = all_pws.nth(1) if all_pws.count() >= 2 else vpw_loc
                safe_fill_input(vpw_loc, create_pw)

                # 4d. Terms / Account Checkbox
                cb = scope.locator(ca_cb_sel).first
                if cb.count() > 0:
                    try:
                        if not cb.is_checked():
                            cb.check(force=True)
                    except Exception:
                        pass
                    try:
                        if not cb.is_checked():
                            scope.locator("[data-automation-id='createAccountCheckbox'] ~ label, label:has(input[data-automation-id='createAccountCheckbox']), [data-automation-id='createAccountCheckbox']").first.click(force=True)
                    except Exception:
                        pass

                page.wait_for_timeout(400)

                # 4e. Submit Create Account
                self._click_auth_submit_button(scope, page, is_sign_in=False)

                # Wait up to 9s for Workday's post-Create-Account loading spinner to settle into either the wizard, a verification prompt, or an error
                for _ in range(9):
                    page.wait_for_timeout(1000)
                    if self._is_authenticated(page):
                        break
                    if self._has_verification_prompt(page):
                        break
                    if _collect_auth_error_text():
                        break
                    b_txt_check = (page.locator("body").text_content() or "").strip().lower()
                    if "sign in" in b_txt_check and not is_create_account_active(self._get_active_auth_scope(page)):
                        break

                if self._is_authenticated(page):
                    self._save_working_credential_to_vault(page.url, create_email, create_pw, company=company)
                    report["fields_filled"].append({
                        "field": "workday_auth",
                        "label": "Workday Portal Authentication (Account Created)",
                        "value": f"{create_email} ({self._pw_hint(create_pw)})",
                        "type": "auth"
                    })
                    return

                # 4f. Positive Confirmation Gate:
                # NEVER write a credential to workday_accounts.json or poll Gmail unless Create Account
                # positively succeeded (either an email verification prompt appeared, OR the form transitioned
                # out of Create Account with zero auth error alerts).
                scope = self._get_active_auth_scope(page)
                err_txt = _collect_auth_error_text()
                verify_prompt_visible = self._has_verification_prompt(page)
                still_on_create = is_create_account_active(scope)
                create_accepted = verify_prompt_visible or (not still_on_create and not err_txt)

                if create_accepted:
                    self._save_working_credential_to_vault(page.url, create_email, create_pw, company=company)
                    if self._check_and_handle_email_verification(page, report, force_poll=True):
                        if _complete_sign_in_after_verification(create_email, [create_pw]):
                            return
                    break

                # If Create Account failed because the account already exists, stop trying Create Account passwords and switch to Sign In
                if any(k in err_txt for k in ("already exists", "already registered", "sign in", "log in")):
                    break

                # Otherwise (Create Account remained active with a password validation error such as 12-char minimum),
                # loop to the next password in ordered_create_pws (WORKDAY_FALLBACK_PASSWORD) immediately.

            if any(k in err_txt for k in ("already exists", "already registered", "sign in", "log in")):
                if switch_to_sign_in():
                    page.wait_for_timeout(1500)
                    scope = self._get_active_auth_scope(page)
                    sign_in_pw_tries: List[str] = []
                    for _, c_pw in candidate_logins:
                        if c_pw and c_pw not in sign_in_pw_tries:
                            sign_in_pw_tries.append(c_pw)
                    for d_pw in (self.workday_password, self.workday_fallback_password):
                        if d_pw and d_pw not in sign_in_pw_tries:
                            sign_in_pw_tries.append(d_pw)

                    for pw_try in sign_in_pw_tries:
                        if self._is_authenticated(page):
                            break
                        scope = self._get_active_auth_scope(page)
                        safe_fill_input(scope.locator(auth_email_sel), create_email)
                        safe_fill_input(scope.locator(pw_first_sel), pw_try)
                        page.wait_for_timeout(350)
                        self._click_auth_submit_button(scope, page, is_sign_in=True)
                        page.wait_for_timeout(4000)
                        if self._is_authenticated(page):
                            self._save_working_credential_to_vault(page.url, create_email, pw_try, company=company)
                            report["fields_filled"].append({
                                "field": "workday_auth",
                                "label": "Workday Portal Authentication (Signed In after Account Exists)",
                                "value": f"{create_email} ({self._pw_hint(pw_try)})",
                                "type": "auth"
                            })
                            return
                        if self._check_and_handle_email_verification(page, report):
                            if _complete_sign_in_after_verification(create_email, [pw_try]):
                                return

        # Final check: if a verification banner appeared late (e.g. user manually submitted Create Account in the window),
        # poll Gmail and complete Sign In rather than exiting with auth_failed.
        if not self._is_authenticated(page) and self._has_verification_prompt(page):
            final_pws: List[str] = []
            for _, v_pw in candidate_logins:
                if v_pw and v_pw not in final_pws:
                    final_pws.append(v_pw)
            for d_pw in (self.workday_fallback_password, self.workday_password):
                if d_pw and d_pw not in final_pws:
                    final_pws.append(d_pw)
            if self._check_and_handle_email_verification(page, report, force_poll=True):
                if _complete_sign_in_after_verification(preferred_email, final_pws):
                    return

        if not self._is_authenticated(page) and self._on_signed_in_home(page):
            report["fields_filled"].append({
                "field": "workday_auth",
                "label": "Workday Portal Authentication (signed in; on Candidate Home)",
                "value": f"{preferred_email}",
                "type": "auth"
            })
            return
        if not self._is_authenticated(page):
            try:
                from ollama_helper import diagnose_blocking_error_with_vision
                diagnose_blocking_error_with_vision(page, "Workday", "Workday Auth", "workday", report)
            except Exception:
                pass
            report["errors"].append("Workday authentication could not be completed.")
            report["status"] = "auth_failed"
        else:
            report["fields_filled"].append({
                "field": "workday_auth",
                "label": "Workday Portal Authentication",
                "value": f"{preferred_email} ({self._pw_hint(self.workday_password)})",
                "type": "auth"
            })

    def _fill_step_my_info(self, page: Page, company: str, job_title: str, report: Dict[str, Any]) -> None:
        ident = self.qe.profile["identity"]
        contact = self.qe.profile["contact"]
        self._simulate_human_reading(page)

        # 0. Candidate Contact Email (fill if empty or invalid; if already populated with a signed-in account email, keep it valid)
        email_val = contact.get("resume_email") or contact.get("email", "")
        for esel in [
            "input#email--email",
            "input#contactInformation--email",
            "input[data-automation-id='email']",
            "input#email",
            "[data-automation-id='formField-email'] input",
            "input[type='email']",
            "input[name*='email' i]",
            "input[id*='email' i]",
        ]:
            try:
                eloc = page.locator(esel).first
                if eloc.count() > 0 and eloc.is_visible():
                    curr_em = (eloc.input_value() or "").strip()
                    if not curr_em or "@" not in curr_em:
                        self._human_type(page, eloc, email_val)
                        report["fields_filled"].append({
                            "field": "email",
                            "label": "Email Address",
                            "value": email_val,
                            "type": "input"
                        })
                    break
            except Exception:
                pass

        # 1. Source multiselect prompt / dropdown ("How Did You Hear About Us?*")
        try:
            selected_source = page.locator("[data-automation-id='formField-source'] [data-automation-id='selectedItem'], [data-automation-id='source'] [data-automation-id='selectedItem']")
            if selected_source.count() == 0:
                # 1a. Input-based prompt
                src_inp = page.locator("input#source--source, [data-automation-id='formField-source'] input").first
                if src_inp.count() > 0 and src_inp.is_visible():
                    self._human_type(page, src_inp, "LinkedIn")
                    src_inp.press("Enter")
                    # Poll up to 2000ms for activeListContainer options to render
                    for _ in range(8):
                        page.wait_for_timeout(250)
                        if page.locator("[data-automation-id='activeListContainer'] [data-automation-id='promptOption'], [data-automation-id='promptLeafNode'], li[role='option']").count() > 0:
                            break
                    active_opt = page.locator(
                        "[data-automation-id='activeListContainer'] [data-automation-id='promptOption']:has-text('LinkedIn'), "
                        "[data-automation-id='activeListContainer'] [data-automation-id='promptOption'], "
                        "[data-automation-id='promptLeafNode'], li[role='option']"
                    ).first
                    if active_opt.count() > 0 and active_opt.is_visible():
                        active_opt.click()
                        page.wait_for_timeout(450)
                    # Fallback if 'LinkedIn' is nested inside a category (e.g. 'Job Board') or didn't match
                    if selected_source.count() == 0:
                        src_inp.fill("")
                        src_inp.click()
                        page.wait_for_timeout(500)
                        cat_opt = page.locator(
                            "[data-automation-id='activeListContainer'] [data-automation-id='promptOption']:has-text('LinkedIn'), "
                            "[data-automation-id='activeListContainer'] [data-automation-id='promptOption']:has-text('Job Board'), "
                            "[data-automation-id='activeListContainer'] [data-automation-id='promptOption']"
                        ).first
                        if cat_opt.count() > 0 and cat_opt.is_visible():
                            cat_opt.click()
                            page.wait_for_timeout(500)
                            if selected_source.count() == 0:
                                sub_opt = page.locator(
                                    "[data-automation-id='activeListContainer'] [data-automation-id='promptOption']:has-text('LinkedIn'), "
                                    "[data-automation-id='activeListContainer'] [data-automation-id='promptOption'], "
                                    "[data-automation-id='promptLeafNode']"
                                ).first
                                if sub_opt.count() > 0 and sub_opt.is_visible():
                                    sub_opt.click()
                                    page.wait_for_timeout(400)
                    page.keyboard.press("Escape")
                    report["fields_filled"].append({"field": "source", "label": "How Did You Hear About Us?", "value": "LinkedIn", "type": "prompt"})
                else:
                    # 1b. Button dropdown
                    src_btn = page.locator("button#source--source, button[data-automation-id='source'], [data-automation-id='formField-source'] button, button[id*='source']").first
                    if src_btn.count() > 0 and src_btn.is_visible():
                        txt = (src_btn.inner_text() or "").strip()
                        if "select" in txt.lower() or not txt:
                            self._human_click(page, src_btn)
                            page.wait_for_timeout(500)
                            opt = page.locator("li[role='option']:has-text('LinkedIn'), [data-automation-id='promptOption']:has-text('LinkedIn')").first
                            if opt.count() == 0:
                                opt = page.locator("li[role='option']:has-text('Job Board'), [data-automation-id='promptOption']:has-text('Job Board')").first
                            if opt.count() == 0:
                                opt = page.locator("li[role='option']:not([aria-disabled='true']), [data-automation-id='promptOption'], [data-automation-id='promptLeafNode']").first
                            if opt.count() > 0:
                                opt.click()
                                page.wait_for_timeout(400)
                                report["fields_filled"].append({"field": "source", "label": "How Did You Hear About Us?", "value": "LinkedIn/Job Board", "type": "select"})
                            else:
                                page.keyboard.press("ArrowDown")
                                page.keyboard.press("Enter")
                            page.wait_for_timeout(400)
        except Exception:
            pass

        # 2. Previous worker = Yes ONLY for the candidate's prior employers (persona.prior_employers()); No for all other companies
        try:
            comp_low = (company or "").strip().lower()
            is_prior = company_matches(comp_low)
            target_idx = 0 if is_prior else 1
            r_btn = page.locator("input[name='candidateIsPreviousWorker']").nth(target_idx)
            if r_btn.count() > 0:
                if not r_btn.is_checked():
                    r_btn.click(force=True)
                    report["fields_filled"].append({
                        "field": "candidateIsPreviousWorker",
                        "label": "Previous Worker",
                        "value": "Yes" if is_prior else "No",
                        "type": "radio"
                    })
        except Exception:
            pass

        # 3. Country dropdown (fill BEFORE Address/State so changing Country never resets Address!)
        try:
            cntry_btn = page.locator("button#address--country, button[data-automation-id='country'], button[data-automation-id='addressSection_country']").first
            if cntry_btn.count() > 0 and "select" in (cntry_btn.inner_text() or "").lower():
                self._human_click(page, cntry_btn)
                page.wait_for_timeout(400)
                us_opt = page.locator("li[role='option']:has-text('United States')").first
                if us_opt.count() > 0 and us_opt.is_visible():
                    us_opt.click()
                else:
                    page.keyboard.type("United States")
                    page.keyboard.press("Enter")
                page.wait_for_timeout(400)
        except Exception:
            pass

        # 4. Name & Address
        addr_line = (contact.get("address_line") or "").strip()
        fields_to_fill = [
            ("input#name--legalName--firstName, input[data-automation-id='legalNameSection_firstName'], input[id*='firstName']", "First Name", ident["first_name"]),
            ("input#name--legalName--lastName, input[data-automation-id='legalNameSection_lastName'], input[id*='lastName']", "Last Name", ident["last_name"]),
            ("input#address--addressLine1, input[data-automation-id='addressSection_addressLine1'], [data-automation-id='formField-addressLine1'] input, input[id*='addressLine1'], input[name='addressLine1']", "Address Line 1", addr_line),
            ("input#address--city, input[data-automation-id='addressSection_city'], [data-automation-id='formField-city'] input, input[id*='--city']", "City", contact["city"]),
            ("input#address--postalCode, input[data-automation-id='addressSection_postalCode'], [data-automation-id='formField-postalCode'] input, input[id*='postalCode']", "Postal Code", contact["postal_code"]),
        ]

        for sel, lbl, val in fields_to_fill:
            try:
                loc = page.locator(sel).first
                if loc.count() > 0 and loc.is_visible():
                    curr = (loc.input_value() or "").strip()
                    if curr != val:
                        self._human_type(page, loc, val)
                        report["fields_filled"].append({"field": sel.split(",")[0], "label": lbl, "value": val, "type": "input"})
            except Exception:
                pass

        # 5. State dropdown
        try:
            st_btn = page.locator("button#address--countryRegion, button[data-automation-id='countryRegion'], button[data-automation-id='addressSection_countryRegion'], [data-automation-id='formField-countryRegion'] button").first
            if st_btn.count() > 0 and "select" in (st_btn.inner_text() or "").lower():
                self._human_click(page, st_btn)
                page.wait_for_timeout(450)
                tx_opt = page.locator("li[role='option']:not([aria-disabled='true'])").filter(has_text=contact['state_full']).first
                if tx_opt.count() > 0 and tx_opt.is_visible():
                    tx_opt.click()
                else:
                    page.keyboard.type(contact["state_full"], delay=random.randint(45, 85))
                    page.keyboard.press("Enter")
                page.wait_for_timeout(400)
                report["fields_filled"].append({"field": "countryRegion", "label": "State", "value": contact["state_full"], "type": "select"})
        except Exception:
            pass

        # 6. Phone Device Type dropdown
        try:
            pt_btn = page.locator("button#phoneNumber--phoneType, button[data-automation-id='phoneType'], [data-automation-id='formField-phoneType'] button").first
            if pt_btn.count() > 0 and "select" in (pt_btn.inner_text() or "").lower():
                self._human_click(page, pt_btn)
                page.wait_for_timeout(400)
                mob = page.locator("li[role='option']:not([aria-disabled='true']):has-text('Mobile'), li[role='option']:not([aria-disabled='true'])").first
                if mob.count() > 0:
                    mob.click()
                else:
                    page.keyboard.press("ArrowDown")
                    page.keyboard.press("Enter")
                page.wait_for_timeout(400)
        except Exception:
            pass

        # 6b. Country Phone Code (if empty)
        try:
            cpc_pills = page.locator("[data-automation-id='formField-countryPhoneCode'] [data-automation-id='selectedItem'], [data-automation-id='countryPhoneCode'] [data-automation-id='selectedItem']")
            if cpc_pills.count() == 0:
                cpc_inp = page.locator("input#phoneNumber--countryPhoneCode, [data-automation-id='formField-countryPhoneCode'] input").first
                if cpc_inp.count() > 0 and cpc_inp.is_visible():
                    self._human_type(page, cpc_inp, "United States")
                    cpc_inp.press("Enter")
                    page.wait_for_timeout(800)
                    cpc_opt = page.locator("[data-automation-id='activeListContainer'] [data-automation-id='promptOption']:has-text('United States'), [data-automation-id='activeListContainer'] [data-automation-id='promptOption']").first
                    if cpc_opt.count() > 0 and cpc_opt.is_visible():
                        cpc_opt.click()
                        page.wait_for_timeout(350)
                    page.keyboard.press("Escape")
        except Exception:
            pass

        # 7. Phone Number
        try:
            ph_loc = page.locator("input#phoneNumber--phoneNumber, input[data-automation-id='phone-number'], [data-automation-id='formField-phoneNumber'] input").first
            if ph_loc.count() > 0 and ph_loc.is_visible():
                curr_ph = re.sub(r"\D", "", (ph_loc.input_value() or ""))
                if curr_ph != contact["phone_digits"]:
                    self._human_type(page, ph_loc, contact["phone_digits"])
                    report["fields_filled"].append({"field": "phoneNumber", "label": "Phone Number", "value": contact["phone_digits"], "type": "input"})
        except Exception:
            pass

        # 8. Email Verification Pass: ensure any visible email field on Step 1 is filled
        try:
            for inp in page.locator("input[type='email'], input[name*='email' i], input[id*='email' i]").all():
                if inp.is_visible():
                    c_val = (inp.input_value() or "").strip()
                    if not c_val or "@" not in c_val:
                        self._human_type(page, inp, email_val)
                        report["fields_filled"].append({"field": "email_verification_pass", "label": "Email Address", "value": email_val, "type": "input"})
        except Exception:
            pass

        # 9. URL / Website Pass: ensure any visible URL field on Step 1 is filled
        try:
            li_url = self.qe.profile.get("links", {}).get("linkedin", "")
            for inp in page.locator("input[data-automation-id='url'], input[id*='--url'], input[id*='url'], input[id*='webAddress'], input[name*='url'], input[name*='website'], input[name='linkedInAccount'], input[id*='linkedIn']").all():
                if inp.is_visible():
                    c_val = (inp.input_value() or "").strip()
                    if not c_val:
                        self._human_type(page, inp, li_url)
                        report["fields_filled"].append({"field": "step1_url", "label": "LinkedIn / Website URL", "value": li_url, "type": "input"})
        except Exception:
            pass

    def _fill_step_my_experience(
        self,
        page: Page,
        company: str,
        job_title: str,
        resume_path: str,
        phase7_roles: Dict[str, str],
        report: Dict[str, Any]
    ) -> None:
        roles = self.qe.profile.get("chronological_history", [])[:4]
        self._simulate_human_reading(page)
        jt_selector = "input[name='jobTitle'], input[data-automation-id='jobTitle'], input[id*='workExperience-'][id$='--jobTitle']"

        # 0. On legacy Workday Vault accounts (2022-2024), remove any extra (>4) pre-populated Work Experience blocks
        try:
            for _ in range(6):
                jt_cnt = page.locator(jt_selector).count()
                if jt_cnt <= len(roles):
                    break
                del_btns = page.locator(
                    "[data-automation-id='workExperienceSection'] button[data-automation-id='panel-set-delete-button'], "
                    "[aria-labelledby*='Work-Experience' i] button[data-automation-id='panel-set-delete-button']"
                )
                if del_btns.count() > len(roles):
                    del_btns.last.scroll_into_view_if_needed()
                    del_btns.last.click()
                    page.wait_for_timeout(600)
                else:
                    break
        except Exception:
            pass

        for idx, role in enumerate(roles):
            cur_jt_cnt = page.locator(jt_selector).count()
            if cur_jt_cnt <= idx:
                # Locate the exact Add / Add Another button inside the Work Experience section (never Education or Websites!)
                found_we_add = page.evaluate("""() => {
                    document.querySelectorAll('[data-agy-we-add]').forEach(el => el.removeAttribute('data-agy-we-add'));
                    let sec = document.querySelector('[data-automation-id="workExperienceSection"], [aria-labelledby*="Work-Experience" i], [aria-label*="Work Experience" i]');
                    if (!sec) {
                        const existingJt = document.querySelector('input[name="jobTitle"], input[data-automation-id="jobTitle"], input[id*="workExperience-"][id$="--jobTitle"]');
                        if (existingJt) {
                            let cur = existingJt.parentElement;
                            while (cur && cur !== document.body) {
                                if (cur.querySelector('button[data-automation-id="add-button"]') && !cur.querySelector('[data-automation-id="educationSection"], [data-automation-id="websiteSection"]')) {
                                    sec = cur;
                                    break;
                                }
                                cur = cur.parentElement;
                            }
                        }
                    }
                    if (!sec) {
                        const headings = Array.from(document.querySelectorAll('h2, h3, h4, [id*="Work-Experience" i]'));
                        const weHeading = headings.find(h => (h.innerText || '').trim().toLowerCase() === 'work experience');
                        if (weHeading) {
                            let cur = weHeading.parentElement;
                            while (cur && cur !== document.body) {
                                if (cur.querySelector('button[data-automation-id="add-button"]') && !cur.querySelector('[data-automation-id="educationSection"], [data-automation-id="websiteSection"]')) {
                                    sec = cur;
                                    break;
                                }
                                cur = cur.parentElement;
                            }
                        }
                    }
                    if (sec) {
                        const btn = sec.querySelector('button[data-automation-id="add-button"]') ||
                                    Array.from(sec.querySelectorAll('button')).find(b => /add/i.test(b.innerText || ''));
                        if (btn) {
                            btn.setAttribute('data-agy-we-add', '1');
                            return true;
                        }
                    }
                    return false;
                }""")
                add_btn = page.locator("[data-agy-we-add='1']").first if found_we_add else page.locator(
                    "[data-automation-id='workExperienceSection'] button[data-automation-id='add-button'], "
                    "[aria-labelledby*='Work-Experience' i] button[data-automation-id='add-button'], "
                    "[data-automation-id='workExperienceSection'] button:has-text('Add'), "
                    "[aria-labelledby*='Work-Experience' i] button:has-text('Add')"
                ).first
                if add_btn.count() > 0 and add_btn.is_visible():
                    self._human_click(page, add_btn)
                    for _ in range(8):
                        page.wait_for_timeout(250)
                        if page.locator(jt_selector).count() > cur_jt_cnt:
                            break

            jt_loc = page.locator(jt_selector).nth(idx)
            if jt_loc.count() == 0:
                continue
            prefix = (jt_loc.get_attribute("id") or "").split("--")[0]
            if not prefix:
                continue

            co_name = self._sanitize_workday_text(role.get("company", ""))
            target_title = self._sanitize_workday_text(role.get("title", ""))
            if (jt_loc.input_value() or "").strip() != target_title:
                self._human_type(page, jt_loc, target_title)
            co_loc = page.locator(f"input#{prefix}--companyName, input#{prefix}--company").first
            if co_loc.count() > 0:
                if (co_loc.input_value() or "").strip() != co_name:
                    self._human_type(page, co_loc, co_name)
            loc_inp = page.locator(f"input#{prefix}--location").first
            if loc_inp.count() > 0 and loc_inp.is_visible():
                target_loc = self._sanitize_workday_text(role.get("location", "Austin, TX"))
                if (loc_inp.input_value() or "").strip() != target_loc:
                    self._human_type(page, loc_inp, target_loc)

            is_curr = bool(role.get("is_current"))
            cw_cb = page.locator(f"input#{prefix}--currentlyWorkHere").first
            if cw_cb.count() > 0:
                if is_curr and not cw_cb.is_checked():
                    cw_cb.click(force=True)
                    page.wait_for_timeout(400)
                elif (not is_curr) and cw_cb.is_checked():
                    # Uncheck legacy "I currently work here" on older roles so End Date input appears!
                    cw_cb.click(force=True)
                    page.wait_for_timeout(400)

            sm = role.get("start_month", "04")
            sy = role.get("start_year", "2023")
            sm_disp = page.locator(f"div#{prefix}--startDate-dateSectionMonth-display").first
            if sm_disp.count() > 0:
                self._human_click(page, sm_disp)
                page.keyboard.type(sm + sy, delay=random.randint(50, 90))
                page.wait_for_timeout(250)

            if not is_curr:
                em = role.get("end_month", "04")
                ey = role.get("end_year", "2025")
                em_disp = page.locator(f"div#{prefix}--endDate-dateSectionMonth-display").first
                if em_disp.count() > 0:
                    self._human_click(page, em_disp)
                    page.keyboard.type(em + ey, delay=random.randint(50, 90))
                    page.wait_for_timeout(250)

            # Match tailored PDF / Phase 7 description if present, else canonical default_description boilerplate
            desc_text = role.get("default_description", "")
            for p7_co, p7_bullets in phase7_roles.items():
                if co_name.lower() in p7_co.lower() or p7_co.lower() in co_name.lower():
                    if p7_bullets:
                        desc_text = p7_bullets
                        break
            desc_text = self._sanitize_workday_text(desc_text)

            desc_area = page.locator(f"textarea#{prefix}--roleDescription").first
            if desc_area.count() > 0:
                cur_desc = (desc_area.input_value() or "").strip()
                if desc_text and (cur_desc != desc_text.strip() or re.search(r'[<>\[\]"{}\\“”]', cur_desc)):
                    self._human_type(page, desc_area, desc_text)
                elif cur_desc and re.search(r'[<>\[\]"{}\\“”]', cur_desc):
                    self._human_type(page, desc_area, self._sanitize_workday_text(cur_desc))

            exp_key = f"{prefix}_{co_name}"
            if not any(x.get("field") == exp_key for x in report["fields_filled"]):
                report["fields_filled"].append({
                    "field": exp_key,
                    "label": f"Work Experience: {co_name}",
                    "value": f"{target_title} ({sm}/{sy})",
                    "type": "workday_experience"
                })

        # Replace any stale 2022-2024 resume PDF attached on legacy Workday Vault accounts, then upload fresh tailored PDF
        target_fname = os.path.basename(resume_path) if resume_path else ""
        try:
            del_files = page.locator("button[data-automation-id='delete-file']")
            if del_files.count() > 0:
                body_txt = page.locator("[data-automation-id='resumeSection'], body").first.inner_text() or ""
                if not target_fname or target_fname not in body_txt or del_files.count() > 1:
                    for _ in range(del_files.count()):
                        btn_df = page.locator("button[data-automation-id='delete-file']").first
                        if btn_df.count() > 0 and btn_df.is_visible():
                            self._human_click(page, btn_df)
                            page.wait_for_timeout(600)
        except Exception:
            pass

        if page.locator("button[data-automation-id='delete-file']").count() == 0:
            file_inp = page.locator("input[data-automation-id='file-upload-input-ref'], input[type='file']").first
            if file_inp.count() > 0 and resume_path and os.path.exists(resume_path):
                self._human_upload_file(page, file_inp, resume_path)
                page.wait_for_timeout(1500)
                report["fields_filled"].append({
                    "field": "workday_resume",
                    "label": "Resume Upload",
                    "value": os.path.basename(resume_path),
                    "type": "file"
                })

        # Fill Education, JD-Tailored Skills (6-8), and LinkedIn on Step 2
        self._fill_workday_education_and_links(page, company, job_title, report)

    def _extract_jd_tailored_skills(self, company: str, job_title: str) -> List[str]:
        """
        Extracts 6 to 8 high-signal Workday skills directly matching the job's Basic & Preferred
        Qualifications in career_radar_v4.db (and job title), aligned with the candidate's profile.
        """
        import sqlite3
        db_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "career_radar_v4.db")
        jd_text = ""
        if os.path.exists(db_path):
            try:
                with sqlite3.connect(db_path) as conn:
                    row = conn.execute(
                        "SELECT description, matched_skills FROM jobs WHERE LOWER(company) LIKE ? AND LOWER(title) LIKE ? LIMIT 1",
                        (f"%{company.lower()[:12]}%", f"%{job_title.lower()[:15]}%")
                    ).fetchone()
                    if row:
                        jd_text = f"{row[0] or ''}\n{row[1] or ''}"
            except Exception:
                pass

        blob = f"{job_title}\n{jd_text}".lower()
        # Focus extra weight on Qualifications / Requirements section if present
        quals_match = re.search(r"(?:qualifications|requirements|what you.ll bring|what we look for)(.*)", blob, re.S)
        quals_blob = quals_match.group(1) if quals_match else blob

        # Ordered dictionary of (regex_pattern, Workday_Standard_Skill_Query) grounded 100% in the candidate's canonical profile
        skill_candidates = [
            (r"\bprogram management\b", "Program Management"),
            (r"\bprocess improvement\b", "Process Improvement"),
            (r"\bcontinuous improvement\b", "Continuous Improvement"),
            (r"\blean six sigma\b|\bsix sigma\b|\blean\b", "Lean Six Sigma"),
            (r"\boperational excellence\b", "Operational Excellence"),
            (r"\bcross-functional\b|\bcross functional\b", "Cross-Functional Team Leadership"),
            (r"\bstakeholder\b", "Stakeholder Management"),
            (r"\bbusiness operations\b|\bbizops\b", "Business Operations"),
            (r"\bgo-to-market\b|\bgtm\b", "Go-to-Market Strategy"),
            (r"\brevenue operations\b|\brevops\b", "Revenue Operations"),
            (r"\bstrategic planning\b|\bstrategy\b", "Strategic Planning"),
            (r"\bchange management\b", "Change Management"),
            (r"\bproject management\b|\bpmo\b|\bpmp\b", "Project Management"),
            (r"\bagile\b", "Agile Methodologies"),
            (r"\bscrum\b", "Scrum"),
            (r"\bkpi\b|\bmetrics\b|\bokr\b", "Key Performance Indicators"),
            (r"\btableau\b|\bpower bi\b|\bdashboard", "Tableau"),
            (r"\bdata analysis\b|\banalytics\b|\bdata-driven\b", "Data Analysis"),
            (r"\bjira\b|\bconfluence\b", "Jira"),
            (r"\broot cause\b|\bkaizen\b", "Root Cause Analysis"),
            (r"\bvalue stream\b", "Value Stream Mapping"),
            (r"\brisk management\b|\brisk mitigation\b", "Risk Management"),
            (r"\bresource\b|\bcapacity planning\b", "Resource Management"),
            (r"\bbudget\b|\bp&l\b|\bfinancial\b", "Budget Management"),
            (r"\bautomation\b|\bworkflow\b", "Process Automation"),
            (r"\bgovernance\b|\bcompliance\b|\biso\b", "Program Governance"),
            (r"\bexecutive\b|\bc-suite\b", "Executive Presentation"),
            (r"\bvendor\b|\bpartner\b|\balliance\b", "Vendor Management"),
            (r"\bproduct operations\b", "Product Operations"),
            (r"\broadmap\b", "Product Roadmapping"),
        ]

        scored: List[Tuple[int, str]] = []
        for idx, (pat, skill_name) in enumerate(skill_candidates):
            score = 0
            if re.search(pat, quals_blob):
                score += 20
            if re.search(pat, blob):
                score += 10
            if score > 0:
                scored.append((score * 100 - idx, skill_name))

        scored.sort(reverse=True)
        selected = [s for _, s in scored[:7]]

        # Ensure at least 6 core skills if JD was short
        defaults = [
            "Program Management",
            "Process Improvement",
            "Cross-Functional Team Leadership",
            "Stakeholder Management",
            "Business Operations",
            "Strategic Planning",
            "Agile Methodologies",
        ]
        for d in defaults:
            if len(selected) >= 7:
                break
            if d not in selected:
                selected.append(d)

        return selected[:7]

    def _fill_workday_education_and_links(self, page: Page, company: str, job_title: str, report: Dict[str, Any]) -> None:
        """Populates Workday Education (profile school/degree), 6-8 JD-Tailored Skills, and LinkedIn URL on Step 2."""
        try:
            # Always ensure at least 1 Education block is open so the profile education is populated
            edu_sec = page.locator("[data-automation-id='educationSection'], [aria-labelledby*='Education' i]").first
            if edu_sec.count() > 0:
                sch_loc = page.locator("input[name='schoolName'], input[id*='education-'][id$='--schoolName'], input[id*='education-'][id$='--school']").first
                if sch_loc.count() == 0:
                    add_edu = edu_sec.locator("button[data-automation-id='add-button'], button:has-text('Add')").first
                    if add_edu.count() > 0 and add_edu.is_visible():
                        self._human_click(page, add_edu)
                        page.wait_for_timeout(900)

            # 1. School or University (either standard text input or multiselect prompt)
            school = persona.school_name()
            campus_sel = json.dumps(persona.text("school_campus_hint"))
            sch_inp = page.locator("input[name='schoolName'], input[id*='education-'][id$='--schoolName']").first
            if sch_inp.count() > 0 and sch_inp.is_visible():
                if (sch_inp.input_value() or "").strip() != school:
                    self._human_type(page, sch_inp, school)
                report["fields_filled"].append({"field": "education_school", "label": "School or University", "value": school, "type": "input"})
            else:
                sch_prompt = page.locator("input[id*='education-'][id$='--school']").first
                if sch_prompt.count() > 0 and page.locator("[data-automation-id='formField-school'] [data-automation-id='selectedItem'], [data-automation-id='formField-schoolItem'] [data-automation-id='selectedItem']").count() == 0:
                    self._human_type(page, sch_prompt, school)
                    sch_prompt.press("Enter")
                    for _ in range(6):
                        page.wait_for_timeout(250)
                        if page.locator("[data-automation-id='activeListContainer'] [data-automation-id='promptOption'], [data-automation-id='promptLeafNode']").count() > 0:
                            break
                    opt = page.locator(f"[data-automation-id='activeListContainer'] [data-automation-id='promptOption']:has-text({campus_sel}), [data-automation-id='activeListContainer'] [data-automation-id='promptOption'], [data-automation-id='promptLeafNode']").first
                    if opt.count() > 0 and opt.is_visible():
                        opt.click()
                        page.wait_for_timeout(400)
                    else:
                        sch_prompt.fill("")
                    page.keyboard.press("Escape")
                    report["fields_filled"].append({"field": "education_school", "label": "School or University", "value": school, "type": "prompt"})

            # 2. Degree dropdown (Master of Business Administration / Master's — never pick 'Partial Master's')
            deg_btn = page.locator("button[id*='education-'][id$='--degree']").first
            if deg_btn.count() > 0 and deg_btn.is_visible():
                cur_deg = (deg_btn.inner_text() or "").strip()
                if "Select One" in cur_deg or cur_deg in ("GED", "High School") or "Partial" in cur_deg:
                    self._human_click(page, deg_btn)
                    page.wait_for_timeout(500)
                    # Check MBA / Business Administration first before generic 'Master', excluding 'Partial' / 'Incomplete'
                    all_deg_opts = page.locator("li[role='option']:not([aria-disabled='true'])")
                    chosen_deg_loc = None
                    chosen_deg_txt = ""
                    for kw_group in (("mba", "m.b.a", "business administration"), ("master's degree", "masters degree", "master's", "masters", "master"), ("bachelor",)):
                        for d_i in range(all_deg_opts.count()):
                            d_loc = all_deg_opts.nth(d_i)
                            d_txt = (d_loc.inner_text() or "").strip()
                            d_low = d_txt.lower()
                            if any(bad in d_low for bad in ("partial", "incomplete", "some ", "in progress", "uncompleted", "select one")):
                                continue
                            if any(k in d_low for k in kw_group):
                                chosen_deg_loc = d_loc
                                chosen_deg_txt = d_txt
                                break
                        if chosen_deg_loc is not None:
                            break
                    if chosen_deg_loc is not None:
                        chosen_deg_loc.click()
                        page.wait_for_timeout(400)
                        report["fields_filled"].append({"field": "education_degree", "label": "Degree", "value": chosen_deg_txt or "Master's", "type": "select"})
                    else:
                        page.keyboard.press("Escape")

            # 3. Field of Study multiselect prompt
            fos_inp = page.locator("input[id*='education-'][id$='--fieldOfStudy']").first
            fos_pills = page.locator("[data-automation-id='formField-fieldOfStudy'] [data-automation-id='selectedItem']")
            if fos_inp.count() > 0 and fos_pills.count() == 0:
                for fos_query in ("Business Administration", "Business"):
                    self._human_type(page, fos_inp, fos_query)
                    fos_inp.press("Enter")
                    for _ in range(7):
                        page.wait_for_timeout(250)
                        if page.locator("[data-automation-id='activeListContainer'] [data-automation-id='promptOption'], [data-automation-id='promptLeafNode']").count() > 0:
                            break
                    f_opt = page.locator(
                        "[data-automation-id='activeListContainer'] [data-automation-id='promptOption']:has-text('Business'), "
                        "[data-automation-id='activeListContainer'] [data-automation-id='promptOption'], "
                        "[data-automation-id='promptLeafNode']"
                    ).first
                    if f_opt.count() > 0 and f_opt.is_visible():
                        f_opt.click()
                        page.wait_for_timeout(450)
                    else:
                        fos_inp.fill("")
                    page.keyboard.press("Escape")
                    if fos_pills.count() > 0:
                        report["fields_filled"].append({"field": "education_fos", "label": "Field of Study", "value": "Business Administration", "type": "prompt"})
                        break

            # 4. Overall Result (GPA)
            gpa_inp = page.locator("input[name='gradeAverage'], input[id*='education-'][id$='--gradeAverage']").first
            if gpa_inp.count() > 0 and gpa_inp.is_visible():
                if (gpa_inp.input_value() or "").strip() != "4.0":
                    self._human_type(page, gpa_inp, "4.0")

            # 5. Education From / To Years (2020 -> 2022)
            from_yr = page.locator("div[id*='education-'][id*='firstYearAttended-dateSectionYear-display'], div[id*='education-'][id*='startDate-dateSectionYear-display']").first
            if from_yr.count() > 0 and from_yr.is_visible():
                self._human_click(page, from_yr)
                page.keyboard.type("2020", delay=random.randint(50, 90))
                page.wait_for_timeout(200)
            to_yr = page.locator("div[id*='education-'][id*='lastYearAttended-dateSectionYear-display'], div[id*='education-'][id*='endDate-dateSectionYear-display']").first
            if to_yr.count() > 0 and to_yr.is_visible():
                self._human_click(page, to_yr)
                page.keyboard.type("2022", delay=random.randint(50, 90))
                page.wait_for_timeout(200)

            # 6. Skills and Strengths (Optional) — Populate 6 to 8 JD-Tailored Skills without duplicates or irrelevant matches
            skills_inp = page.locator(
                "[data-automation-id='skillsSection'] input, "
                "[data-automation-id='formField-skillsPrompt'] input, "
                "[data-automation-id*='skill' i] input, "
                "input[id*='skills']"
            ).first
            if skills_inp.count() > 0 and skills_inp.is_visible():
                self._deduplicate_workday_skill_pills(page)
                pill_sel = (
                    "[data-automation-id='skillsSection'] [data-automation-id='selectedItem'], "
                    "[data-automation-id*='skill' i] [data-automation-id='selectedItem'], "
                    "[id*='skill' i] [data-automation-id='selectedItem'], "
                    "[aria-labelledby*='Skill' i] [data-automation-id='selectedItem']"
                )
                existing_norm_set = set()
                try:
                    existing_pills = page.locator(pill_sel)
                    for p_i in range(existing_pills.count()):
                        pt = (existing_pills.nth(p_i).inner_text() or "").strip()
                        pn = re.sub(r"[^a-z0-9]+", " ", pt.lower()).strip()
                        if pn:
                            existing_norm_set.add(pn)
                except Exception:
                    pass

                target_skills = self._extract_jd_tailored_skills(company, job_title)
                added_skills: List[str] = []
                if len(existing_norm_set) < 5:
                    for sk in target_skills[:7]:
                        sk_norm = re.sub(r"[^a-z0-9]+", " ", sk.lower()).strip()
                        if not sk_norm or sk_norm in existing_norm_set:
                            continue
                        try:
                            self._human_type(page, skills_inp, sk)
                            skills_inp.press("Enter")
                            page.wait_for_timeout(1100)
                            cand_opts = page.locator(
                                "[data-automation-id='activeListContainer'] [data-automation-id='promptOption'], "
                                "[data-automation-id='promptLeafNode']"
                            )
                            picked_opt = False
                            for o_i in range(min(cand_opts.count(), 6)):
                                opt_loc = cand_opts.nth(o_i)
                                if not opt_loc.is_visible():
                                    continue
                                sk_txt = (opt_loc.inner_text() or "").strip()
                                opt_norm = re.sub(r"[^a-z0-9]+", " ", sk_txt.lower()).strip()
                                if not opt_norm or opt_norm in existing_norm_set:
                                    continue
                                if self._is_skill_option_relevant(sk, sk_txt):
                                    opt_loc.click()
                                    existing_norm_set.add(opt_norm)
                                    existing_norm_set.add(sk_norm)
                                    added_skills.append(sk_txt)
                                    picked_opt = True
                                    page.wait_for_timeout(350)
                                    break
                            if not picked_opt:
                                # Explicitly clear unselected text so it never concatenates or blocks Save & Continue
                                skills_inp.fill("")
                                page.keyboard.press("Meta+A")
                                page.keyboard.press("Backspace")
                            page.keyboard.press("Escape")
                            page.wait_for_timeout(200)
                        except Exception:
                            try:
                                skills_inp.fill("")
                            except Exception:
                                pass
                self._deduplicate_workday_skill_pills(page)
                if added_skills and not any(x.get("field") == "workday_skills" for x in report["fields_filled"]):
                    report["fields_filled"].append({
                        "field": "workday_skills",
                        "label": "JD-Tailored Skills (6-8)",
                        "value": ", ".join(added_skills),
                        "type": "skills"
                    })

            # 7. URLs / Websites / LinkedIn / Portfolio
            links = self.qe.profile.get("links", {})
            li_url = links.get("linkedin", "")
            gh_url = links.get("github", "https://github.com/Jspaun-00")
            portfolio_url = links.get("portfolio", "https://github.com/Jspaun-00")
            url_pool = [li_url, gh_url, portfolio_url]

            # 7a. Fill LinkedIn specific input if present
            li_inp = page.locator("input[name='linkedInAccount'], input[id*='linkedIn'], input[data-automation-id='linkedInAccount']").first
            if li_inp.count() > 0 and li_inp.is_visible():
                if not (li_inp.input_value() or "").strip():
                    self._human_type(page, li_inp, li_url)
                    report["fields_filled"].append({"field": "linkedin", "label": "LinkedIn URL", "value": li_url, "type": "input"})

            # 7b. Delete any superfluous/unwanted empty website blocks that Workday may have spawned (> 2)
            try:
                del_web_btns = page.locator("[data-automation-id='websiteSection'] button[data-automation-id='panel-set-delete-button'], [data-automation-id*='website'] button[data-automation-id='panel-set-delete-button']")
                while del_web_btns.count() > 2:
                    btn = del_web_btns.last
                    if btn.is_visible():
                        btn.click()
                        page.wait_for_timeout(350)
                    else:
                        break
            except Exception:
                pass

            # 7c. If Website section has 0 URL inputs and no LinkedIn input, click Add once to populate LinkedIn URL
            gen_url_sel = (
                "input[data-automation-id='url'], "
                "input[id*='--url'], "
                "input[id*='url'], "
                "input[id*='webAddress'], "
                "input[name*='url'], "
                "input[name*='website'], "
                "input[data-automation-id*='website'], "
                "input[data-automation-id*='webAddress']"
            )
            if li_inp.count() == 0 and page.locator(gen_url_sel).count() == 0:
                web_add = page.locator("[data-automation-id='websiteSection'] button[data-automation-id='add-button'], [aria-labelledby*='Websites' i] button[data-automation-id='add-button']").first
                if web_add.count() > 0 and web_add.is_visible():
                    self._human_click(page, web_add)
                    page.wait_for_timeout(700)

            # 7d. Populate ALL visible URL / Website / WebAddress inputs on the page so Workday never throws 'URL is required'
            gen_url_inps = page.locator(gen_url_sel)
            for u_idx in range(gen_url_inps.count()):
                u_inp = gen_url_inps.nth(u_idx)
                if u_inp.is_visible():
                    curr_val = (u_inp.input_value() or "").strip()
                    if not curr_val:
                        chosen_u = url_pool[u_idx] if u_idx < len(url_pool) else gh_url
                        self._human_type(page, u_inp, chosen_u)
                        report["fields_filled"].append({
                            "field": f"workday_url_{u_idx}",
                            "label": "Website / Portfolio URL",
                            "value": chosen_u,
                            "type": "input"
                        })
        except Exception:
            pass

    def _fill_generic_questionnaire_step(self, page: Page, company: str, job_title: str, report: Dict[str, Any]) -> None:
        """
        Handles Step 3 (Application Questions), Step 4 (Voluntary Disclosures), and Step 5 (Self Identify).
        """
        today = datetime.now()
        future_start = today + timedelta(days=14)
        if future_start.weekday() == 5:
            future_start += timedelta(days=2)
        elif future_start.weekday() == 6:
            future_start += timedelta(days=1)

        for _pass in range(2):
            containers = page.evaluate("""() => {
                return Array.from(document.querySelectorAll('[data-automation-id^="formField-"]')).map((f, idx) => {
                    f.setAttribute('data-agy-wd-idx', String(idx));
                    const aid = f.getAttribute('data-automation-id') || '';
                    const text = (f.innerText || '').replace(/\\s+/g, ' ').trim();
                    const hasSelectBtn = Boolean(
                        f.querySelector('button[aria-haspopup], button[data-automation-id*="select" i], button[id*="questionnaire" i], button[id*="personalInfo" i], button[id*="selfIdentify" i], button[id*="voluntary" i], button[id*="veteran" i], button[id*="military" i]')
                        || Array.from(f.querySelectorAll('button')).some(b => /select one/i.test(b.innerText || ''))
                    );
                    const hasDateMonth = Boolean(f.querySelector('[data-automation-id="dateSectionMonth-display"]'));
                    const hasDateDay = Boolean(f.querySelector('[data-automation-id="dateSectionDay-input"]'));
                    const hasCheckbox = Boolean(f.querySelector('input[type="checkbox"]'));
                    const hasRadio = Boolean(f.querySelector('input[type="radio"], [role="radio"]'));
                    const hasText = Boolean(f.querySelector('input[type="text"]:not([data-automation-id*="dateSection"]):not([data-automation-id="beecatcher"]), textarea'));
                    return { idx, aid, text, hasSelectBtn, hasDateMonth, hasDateDay, hasCheckbox, hasRadio, hasText };
                });
            }""")

            made_change_in_pass = False

            for c in containers:
                c_sel = f"[data-automation-id='{c['aid']}']" if c.get("aid") else f"[data-agy-wd-idx='{c['idx']}']"
                raw_lbl = c["text"].split("Select One")[0].split("Error:")[0].strip()

                # 1. Date Widget (e.g. Available Start Date OR Self-Identify Signature Date)
                if c["hasDateMonth"] and _pass == 0:
                    try:
                        lbl_low_date = raw_lbl.lower()
                        # Never auto-fill conditional military/government separation, leave, or 'if applicable' date fields
                        is_conditional_skip_date = any(
                            skip_k in lbl_low_date
                            for skip_k in (
                                "if applicable", "separation", "retirement", "terminal leave",
                                "transition leave", "military", "government civilian", "discharge",
                                "visa expiration", "work permit", "formerly employed", "previous employment",
                            )
                        )
                        is_known_required_date = (
                            ("*" in c["text"] or "required" in c["text"].lower())
                            or any(k in lbl_low_date for k in ("date signed", "signature", "today", "start", "available", "begin", "graduation"))
                        )
                        if not is_conditional_skip_date and is_known_required_date:
                            m_disp = page.locator(f"{c_sel} [data-automation-id='dateSectionMonth-display']").first
                            if m_disp.count() > 0 and "mm" in (m_disp.inner_text() or "").lower():
                                m_disp.scroll_into_view_if_needed()
                                m_disp.click()
                                if "graduation" in lbl_low_date:
                                    dt = datetime(2022, 5, 15)
                                elif "begin" in lbl_low_date or "start" in lbl_low_date or "available" in lbl_low_date:
                                    dt = future_start
                                else:
                                    dt = today
                                date_digits = dt.strftime("%m%d%Y") if c["hasDateDay"] else dt.strftime("%m%Y")
                                page.keyboard.type(date_digits, delay=45)
                                page.wait_for_timeout(300)
                                made_change_in_pass = True
                                report["fields_filled"].append({"field": c["aid"], "label": raw_lbl[:80], "value": date_digits, "type": "workday_date"})
                    except Exception:
                        pass
                    continue

                # 2. Workday Listbox Button ("Select One" or correcting a mismatched Yes/No draft)
                if c["hasSelectBtn"]:
                    try:
                        btn = page.locator(f"{c_sel} button:has-text('Select One'), {c_sel} button[aria-haspopup], {c_sel} button").first
                        if btn.count() > 0 and btn.is_visible():
                            cur_btn_txt = (btn.inner_text() or "").strip()
                            needs_open = "select one" in cur_btn_txt.lower()
                            if not needs_open and _pass == 0 and cur_btn_txt.lower() in ("yes", "no"):
                                clean_q = re.sub(r"\b(Yes|No)\s*$", "", raw_lbl).strip()
                                expected_yn = self.qe.answer_question(clean_q, "select", ["Yes", "No"], company, job_title, required=True, field_name=c.get("aid", ""))
                                if expected_yn and expected_yn.strip().lower() != cur_btn_txt.lower():
                                    needs_open = True
                                    raw_lbl = clean_q

                            if needs_open:
                                btn.scroll_into_view_if_needed()
                                btn.click()
                                page.wait_for_timeout(450)
                                opts = page.evaluate("""() => {
                                    return Array.from(document.querySelectorAll('li[role="option"]:not([aria-disabled="true"])')).map(o => (o.innerText || '').trim()).filter(Boolean);
                                }""")
                                valid_opts = [o for o in opts if o.strip().lower() not in ("select one", "select an option", "--", "choose one")]
                                is_req_select = ("*" in c["text"]) or ("required" in c["text"].lower()) or any(
                                    k in (c.get("aid") or "").lower() for k in ("gender", "ethnic", "veteran", "disability", "hispanic")
                                )
                                ans = self.qe.answer_question(raw_lbl, "select", valid_opts or opts, company, job_title, required=is_req_select, field_name=c.get("aid", ""))
                                clicked_opt = False
                                if ans and opts:
                                    # No confident match: leave it empty rather than take the first option. If the field is
                                    # required, Workday flags it and the error pass answers it (rules, then the local model).
                                    best_idx = self.healer._pick_best_option_index(opts, ans)
                                    if best_idx is not None:
                                        opt_loc = page.locator("li[role='option']:not([aria-disabled='true'])").nth(best_idx)
                                        if opt_loc.count() > 0:
                                            chosen = opts[best_idx]
                                            opt_loc.click()
                                            clicked_opt = True
                                            made_change_in_pass = True
                                            page.wait_for_timeout(350)
                                            report["fields_filled"].append({"field": c["aid"], "label": raw_lbl[:80], "value": chosen, "type": "workday_select"})
                                if not clicked_opt:
                                    page.keyboard.press("Escape")
                                    page.wait_for_timeout(200)
                    except Exception:
                        try:
                            page.keyboard.press("Escape")
                        except Exception:
                            pass
                    continue

                # 2b. Workday Radio Button Group (e.g. Legal Age 18+, Work Authorization, Sponsorship, Previous Employee)
                if c["hasRadio"] and _pass == 0:
                    try:
                        radio_data = page.evaluate(f"""() => {{
                            const container = document.querySelector("{c_sel}");
                            if (!container) return [];
                            const radios = Array.from(container.querySelectorAll('input[type="radio"], [role="radio"]'));
                            return radios.map((r, i) => {{
                                let lblText = '';
                                if (r.id) {{
                                    const l = container.querySelector(`label[for="${{r.id}}"]`);
                                    if (l) lblText = l.innerText || '';
                                }}
                                if (!lblText) {{
                                    const parentLbl = r.closest('label');
                                    if (parentLbl) lblText = parentLbl.innerText || '';
                                }}
                                if (!lblText && r.parentElement) {{
                                    lblText = r.parentElement.innerText || '';
                                }}
                                return {{
                                    idx: i,
                                    value: r.value || '',
                                    text: (lblText || r.value || '').trim(),
                                    checked: r.checked
                                }};
                            }}).filter(item => item.text.length > 0);
                        }}""")

                        if radio_data:
                            opts = [item["text"] for item in radio_data]
                            ans = self.qe.answer_question(raw_lbl, "radio", opts, company, job_title, required=True)
                            if ans:
                                best_idx = self.healer._pick_best_option_index(opts, ans)
                                if best_idx is None:
                                    for idx, opt in enumerate(opts):
                                        if opt.strip().lower() == ans.strip().lower() or ans.strip().lower() in opt.strip().lower():
                                            best_idx = idx
                                            break
                                if best_idx is not None and best_idx < len(radio_data) and not radio_data[best_idx].get("checked"):
                                    target_lbl = page.locator(f"{c_sel} label").nth(best_idx)
                                    target_radio = page.locator(f"{c_sel} input[type='radio'], {c_sel} [role='radio']").nth(best_idx)
                                    if target_lbl.count() > 0 and target_lbl.is_visible():
                                        target_lbl.scroll_into_view_if_needed()
                                        target_lbl.click()
                                    elif target_radio.count() > 0:
                                        target_radio.scroll_into_view_if_needed()
                                        target_radio.click(force=True)
                                    made_change_in_pass = True
                                    page.wait_for_timeout(250)
                                    report["fields_filled"].append({
                                        "field": c["aid"],
                                        "label": raw_lbl[:80],
                                        "value": opts[best_idx],
                                        "type": "workday_radio"
                                    })
                    except Exception:
                        pass
                    continue

                # 3. Checkbox (e.g. Terms & Conditions, Disability status checkboxes, or Multi-checkbox questions like Relocation)
                if c["hasCheckbox"]:
                    try:
                        cbs = page.locator(f"{c_sel} input[type='checkbox']")
                        if cbs.count() == 1 and _pass == 0:
                            cb = cbs.first
                            if not cb.is_checked():
                                cb.check(force=True)
                                made_change_in_pass = True
                                page.wait_for_timeout(250)
                                report["fields_filled"].append({"field": c["aid"], "label": raw_lbl[:80], "value": "Checked", "type": "checkbox"})
                        elif cbs.count() > 1:
                            any_checked = page.evaluate(f"""() => {{
                                const container = document.querySelector("{c_sel}");
                                if (!container) return false;
                                return Array.from(container.querySelectorAll('input[type="checkbox"]')).some(cb => cb.checked);
                            }}""")
                            if not any_checked:
                                # 3a. Disability multi-checkbox: pick the "I have a disability" option only when the profile says so
                                yes_cb = page.locator(f"{c_sel} label:has-text('Yes, I have a disability'), {c_sel} label:has-text('I have a disability')").first
                                if persona.has_disability() and yes_cb.count() > 0:
                                    yes_cb.scroll_into_view_if_needed()
                                    yes_cb.click()
                                    made_change_in_pass = True
                                    page.wait_for_timeout(250)
                                    report["fields_filled"].append({"field": c["aid"], "label": "Disability Status", "value": str((self.qe.profile.get("eeo_demographics") or {}).get("disability_status") or ""), "type": "checkbox_group"})
                                else:
                                    # 3b. General multi-checkbox group (e.g. "Are you interested in relocating? If so, where?*")
                                    cb_data = page.evaluate(f"""() => {{
                                        const container = document.querySelector("{c_sel}");
                                        if (!container) return [];
                                        const inputs = Array.from(container.querySelectorAll('input[type="checkbox"]'));
                                        return inputs.map((inp, i) => {{
                                            let lbl = '';
                                            if (inp.id) {{
                                                const l = container.querySelector(`label[for="${{inp.id}}"]`);
                                                if (l) lbl = l.innerText || '';
                                            }}
                                            if (!lbl) {{
                                                const p = inp.closest('label');
                                                if (p) lbl = p.innerText || '';
                                            }}
                                            if (!lbl && inp.parentElement) {{
                                                lbl = inp.parentElement.innerText || '';
                                            }}
                                            return {{ idx: i, text: (lbl || '').trim() }};
                                        }}).filter(x => x.text.length > 0);
                                    }}""")
                                    if cb_data:
                                        cb_opts = [x["text"] for x in cb_data]
                                        clean_q = raw_lbl
                                        for o_t in cb_opts:
                                            clean_q = clean_q.replace(o_t, "").strip()
                                        ans = self.qe.answer_question(clean_q or raw_lbl, "checkbox", cb_opts, company, job_title, required=True)
                                        if ans:
                                            best_idx = self.healer._pick_best_option_index(cb_opts, ans)
                                            if best_idx is None:
                                                best_idx = 0
                                            chosen_cb_txt = cb_opts[best_idx]
                                            target_lbl = page.locator(f"{c_sel} label").filter(has_text=chosen_cb_txt).first
                                            target_cb = cbs.nth(cb_data[best_idx]["idx"])
                                            if target_lbl.count() > 0 and target_lbl.is_visible():
                                                target_lbl.scroll_into_view_if_needed()
                                                target_lbl.click()
                                                page.wait_for_timeout(200)
                                            if target_cb.count() > 0 and not target_cb.is_checked():
                                                target_cb.scroll_into_view_if_needed()
                                                target_cb.check(force=True)
                                            made_change_in_pass = True
                                            page.wait_for_timeout(250)
                                            report["fields_filled"].append({
                                                "field": c["aid"],
                                                "label": (clean_q or raw_lbl)[:80],
                                                "value": chosen_cb_txt,
                                                "type": "checkbox_group"
                                            })
                    except Exception:
                        pass
                    continue

                # 4. Text / Textarea (e.g. Self-Identify Full Name signature or open essay question)
                if c["hasText"]:
                    try:
                        if "employee id" in raw_lbl.lower():
                            continue
                        inp = page.locator(f"{c_sel} input[type='text']:not([data-automation-id='beecatcher']), {c_sel} textarea").first
                        if inp.count() > 0 and inp.is_visible():
                            curr_v = (inp.input_value() or "").strip()
                            if curr_v and re.search(r'[<>\[\]"{}\\“”]', curr_v):
                                clean_curr = self._sanitize_workday_text(curr_v)
                                self._human_type(page, inp, clean_curr)
                                made_change_in_pass = True
                            elif not curr_v:
                                tag_name = (inp.evaluate("el => el.tagName.toLowerCase()") or "input").strip()
                                is_ta = tag_name == "textarea"
                                is_req_field = ("*" in c["text"]) or ("required" in c["text"].lower()) or raw_lbl.lower().startswith("name") or is_ta
                                ans = (
                                    self.qe.profile["identity"]["full_name"]
                                    if raw_lbl.lower().startswith("name")
                                    else self.qe.answer_question(raw_lbl, "textarea" if is_ta else "text", [], company, job_title, required=is_req_field)
                                )
                                if ans:
                                    ans = self._sanitize_workday_text(ans)
                                    self._human_type(page, inp, ans)
                                    made_change_in_pass = True
                                    report["fields_filled"].append({"field": c["aid"], "label": raw_lbl[:80], "value": ans[:80], "type": "input"})
                    except Exception:
                        pass

            if not made_change_in_pass:
                break

    @staticmethod
    def _is_skill_option_relevant(query_skill: str, option_text: str) -> bool:
        """
        Ensures a Workday skill prompt option is genuinely relevant to the queried skill
        (e.g., prevents 'Tableau' from clicking 'Tabular Form' or 'Strategic Planning' from clicking 'Strace').
        """
        q_norm = re.sub(r"[^a-z0-9]+", " ", (query_skill or "").lower()).strip()
        o_norm = re.sub(r"[^a-z0-9]+", " ", (option_text or "").lower()).strip()
        if not q_norm or not o_norm:
            return False
        if q_norm in o_norm or o_norm in q_norm:
            return True
        q_tokens = [w for w in q_norm.split() if len(w) >= 3 and w not in ("and", "the", "for", "with")]
        o_tokens = set(o_norm.split())
        for qt in q_tokens:
            if qt in o_tokens:
                return True
            if len(qt) >= 5 and any(ot.startswith(qt[:5]) for ot in o_tokens if len(ot) >= 5):
                return True
        return False

    @staticmethod
    def _deduplicate_workday_skill_pills(page: Page) -> int:
        """
        Inspects all selected skill pills inside the Workday Skills field and removes
        any duplicate skill pills so Workday never blocks with 'You cannot enter duplicate skills.'
        Uses in-browser DOM query + native dispatch, falling back to Playwright locators.
        """
        removed = 0
        try:
            # 1. Native DOM-level deduplication script
            dom_removed = page.evaluate("""() => {
                let deletedCount = 0;
                const skillContainers = Array.from(document.querySelectorAll(
                    "[data-automation-id='skillsSection'], [data-automation-id*='skill' i], [id*='skill' i], [aria-labelledby*='Skill' i], div[data-uxi-widget-type='selectinput']"
                ));
                const targetContainers = skillContainers.length > 0 ? skillContainers : [document.body];
                targetContainers.forEach(container => {
                    const pills = Array.from(container.querySelectorAll(
                        "[data-automation-id='selectedItem'], [data-automation-id='promptOption'], ul[role='listbox'] li"
                    ));
                    const seen = new Set();
                    for (let i = pills.length - 1; i >= 0; i--) {
                        const pill = pills[i];
                        const text = (pill.innerText || pill.getAttribute('title') || pill.textContent || '').trim();
                        const norm = text.toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
                        if (!norm) continue;
                        if (seen.has(norm)) {
                            const delBtn = pill.querySelector(
                                "[data-automation-id='DELETE_charm'], [data-uxi-element-id*='delete' i], button[aria-label*='Remove' i], button, svg, [role='button']"
                            );
                            if (delBtn) {
                                delBtn.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true }));
                                delBtn.dispatchEvent(new MouseEvent('mouseup', { bubbles: true, cancelable: true }));
                                delBtn.click();
                                deletedCount++;
                            } else {
                                pill.click();
                                const ev = new KeyboardEvent('keydown', { key: 'Backspace', code: 'Backspace', keyCode: 8, which: 8, bubbles: true });
                                pill.dispatchEvent(ev);
                                deletedCount++;
                            }
                        } else {
                            seen.add(norm);
                        }
                    }
                });
                return deletedCount;
            }""")
            if isinstance(dom_removed, int) and dom_removed > 0:
                removed += dom_removed
                page.wait_for_timeout(300)

            # 2. Secondary Playwright locator pass to catch any remaining duplicates
            pill_sel = (
                "[data-automation-id='skillsSection'] [data-automation-id='selectedItem'], "
                "[data-automation-id*='skill' i] [data-automation-id='selectedItem'], "
                "[id*='skill' i] [data-automation-id='selectedItem'], "
                "[aria-labelledby*='Skill' i] [data-automation-id='selectedItem']"
            )
            seen = set()
            pills = page.locator(pill_sel)
            # Iterate backwards so deleting a duplicate pill doesn't shift earlier indices
            for idx in range(pills.count() - 1, -1, -1):
                pill = pills.nth(idx)
                txt = (pill.inner_text() or pill.get_attribute("title") or "").strip()
                norm = re.sub(r"[^a-z0-9]+", " ", txt.lower()).strip()
                if not norm:
                    continue
                if norm in seen:
                    del_hit = pill.locator("[data-automation-id='DELETE_charm'], button, svg, [role='button']").last
                    if del_hit.count() > 0 and del_hit.is_visible():
                        del_hit.click()
                    else:
                        pill.click()
                        page.keyboard.press("Backspace")
                    page.wait_for_timeout(250)
                    removed += 1
                else:
                    seen.add(norm)
        except Exception:
            pass
        return removed

    @staticmethod
    def _load_phase7_roles(resume_path: str) -> Dict[str, str]:
        """
        Extracts the exact tailored role descriptions created by the AI persona for each role listed in
        persona_private "resume_role_headers" ([company, header_regex] pairs).
        Checks in order:
        1. `<resume>_workday_phase7.txt` (if explicitly saved)
        2. `<resume>.md` (the Phase 6 markdown saved during PDF compilation)
        3. The compiled PDF itself (`resume_path` via `pypdf.PdfReader`)
        """
        if not resume_path or not os.path.exists(resume_path):
            return {}

        # 1. Prefer clean .md companion file first when present, then fall back to pypdf PDF text extraction
        raw_source = ""
        md_path = resume_path[:-4] + ".md"
        if os.path.exists(md_path):
            try:
                with open(md_path, "r", encoding="utf-8") as mf:
                    raw_source = mf.read()
            except Exception:
                raw_source = ""

        if not raw_source:
            try:
                import pypdf
                reader = pypdf.PdfReader(resume_path)
                raw_source = "\n".join((p.extract_text() or "") for p in reader.pages)
            except Exception:
                raw_source = ""

        if raw_source:
            try:
                clean_txt = (
                    raw_source.replace("\ufb01", "fi")
                    .replace("\ufb02", "fl")
                    .replace("\uf0b7", "•")
                    .replace("\u2013", "-")
                    .replace("\u2014", "-")
                    .replace("**", "")
                    .replace("###", "")
                )
                # Unwrap mid-sentence PDF line wraps cleanly into single spaces
                flat = re.sub(r"\s+", " ", clean_txt)
                headers = [tuple(h) for h in persona.private("resume_role_headers", [])]
                end_marker = persona.text("resume_section_end_regex", r"(?:EDUCATION\b|CORE\s+COMPETENCIES|TECHNICAL\s+SKILLS|SKILLS\s*&)")
                spans = []
                for name, pat in headers:
                    m = re.search(pat, flat, flags=re.I)
                    if m:
                        spans.append((name, m.start(), m.end()))

                extracted: Dict[str, str] = {}
                for i, (name, _s_idx, e_idx) in enumerate(spans):
                    if i + 1 < len(spans):
                        next_start = spans[i + 1][1]
                        chunk = flat[e_idx:next_start].strip()
                    else:
                        m_end = re.search(end_marker, flat[e_idx:], flags=re.I)
                        chunk = flat[e_idx:e_idx + m_end.start()].strip() if m_end else flat[e_idx:].strip()

                    bullets = [b.strip() for b in re.split(r"(?:^|\s+)(?:[-•\*])\s+(?=[A-Z])", chunk) if b.strip()]
                    if bullets:
                        extracted[name] = WorkdayFiller._sanitize_workday_text("\n".join(f"• {b}" for b in bullets))
                    elif chunk:
                        extracted[name] = WorkdayFiller._sanitize_workday_text(chunk)
                if extracted:
                    return extracted
            except Exception:
                pass

        # 2. Fallback to explicit Phase 7 text file if PDF text extraction was unavailable
        wd_path = resume_path[:-4] + "_workday_phase7.txt"
        if os.path.exists(wd_path):
            try:
                with open(wd_path, "r", encoding="utf-8") as f:
                    raw_txt = f.read()
                parsed = QuestionEngine.parse_career_xpert_v4_2_output(f"```text\n{raw_txt}\n```")
                roles_dict = parsed.get("parsed_workday_roles", {})
                return {k: WorkdayFiller._sanitize_workday_text(v) for k, v in roles_dict.items()}
            except Exception:
                pass

        return {}

    @staticmethod
    def _is_workday_submitted(page: Page, url: str = "", job_title: str = "") -> bool:
        try:
            body_txt = (page.locator("body").inner_text() or "").lower()
            if page.locator(
                "[data-automation-id='thankYouMessage'], "
                "[data-automation-id='applicationSubmitted'], "
                "[data-automation-id='alreadyApplied'], "
                "[data-automation-id='appliedBadge'], "
                "button:has-text('View My Submitted Application'), "
                "a:has-text('View My Submitted Application')"
            ).count() > 0:
                return True
            if any(k in body_txt for k in (
                "congratulations",
                "thank you for your application",
                "application has been submitted",
                "you've applied",
                "you have already applied",
                "already applied for this job",
                "already applied to this job",
                "already applied for this position",
                "already submitted an application",
                "you have an active application",
                "application submitted"
            )):
                return True
            # On Workday Candidate Home ('My Applications'), ONLY return True if this specific requisition or job title is listed!
            if (
                "my applications" in body_txt
                and any(st in body_txt for st in ("application received", "under consideration", "under review", "submitted", "in progress"))
                and page.locator("[data-automation-id='progressBarActiveStep']").count() == 0
            ):
                req_match = re.search(r"_([A-Za-z0-9\-]+?)(?:/apply.*|/login.*|$)", (url or "").strip())
                req_id = req_match.group(1).lower() if req_match else ""
                title_clean = (job_title or "").strip().lower()
                if (req_id and len(req_id) >= 4 and req_id in body_txt) or (title_clean and len(title_clean) >= 6 and title_clean in body_txt):
                    return True
            return False
        except Exception:
            return False
