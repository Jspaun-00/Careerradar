import re
import time
from typing import Any, Dict, List, Optional, Tuple

try:
    from patchright.sync_api import Page
except ImportError:
    from playwright.sync_api import Page

from question_engine import QuestionEngine
from recon_custom_portals import is_enterprise_auth_wall_url, normalize_boutique_apply_url
from self_healer import SelfHealer


def _word_contains(hay: str, needle: str) -> bool:
    """needle appears in hay as whole words: 'male' is in 'male (he/him)' but not in 'female'."""
    return bool(needle) and re.search(r"(?<![a-z0-9])" + re.escape(needle) + r"(?![a-z0-9])", hay) is not None


def _self_id_label(options: List[str]) -> str:
    """'Disability Status' / 'Veteran Status' / 'Gender' when the options are that standard self-ID set, else ''."""
    low = " | ".join(o.lower() for o in options)
    if "have a disability" in low or "had a disability" in low:
        return "Disability Status"
    if "protected veteran" in low or "not a veteran" in low or "i am a veteran" in low:
        return "Veteran Status"
    if re.search(r"(?<![a-z])female(?![a-z])", low) and re.search(r"(?<![a-z])male(?![a-z])", low):
        return "Gender"
    return ""


def is_honeypot_field(meta: Dict[str, Any]) -> bool:
    """
    Detects bot-trap / honeypot inputs across Boutique & Custom ATS forms,
    including BreezyHR's visible `name="hp_7f2b"` (`/^hp_[0-9a-f]{3,8}$/i`).
    """
    name = (meta.get("name") or "").strip()
    fid = (meta.get("id") or "").strip()
    cls = (meta.get("className") or "").strip().lower()
    lbl = (meta.get("raw_label") or meta.get("label") or "").strip().lower()
    placeholder = (meta.get("placeholder") or "").strip().lower()

    # 1. BreezyHR visible hex honeypot: name="hp_7f2b" or id="hp_..."
    if re.match(r"^hp_[0-9a-f]{3,8}$", name, re.I) or re.match(r"^hp_[0-9a-f]{3,8}$", fid, re.I):
        return True

    # 2. Explicit honeypot / bot-trap identifiers
    combined_id = f"{name} {fid} {cls}".lower()
    if any(
        trap in combined_id
        for trap in (
            "honeypot",
            "honey_pot",
            "beecatcher",
            "bot-field",
            "bot_field",
            "trap_field",
            "website_url_hp",
            "confirm_email_hp",
            "fax_number_hp",
        )
    ):
        return True

    # 3. Trap instructions in label or placeholder
    trap_phrases = (
        "leave this field blank",
        "do not fill",
        "don't fill this out",
        "if you are human",
        "bot check",
    )
    if any(p in lbl or p in placeholder for p in trap_phrases):
        return True

    # 4. Accessibility / visibility attributes indicating hidden trap
    if str(meta.get("tabindex") or "") == "-1" and not name.startswith("react-select"):
        if not lbl:
            return True
    if str(meta.get("aria_hidden") or "").lower() == "true":
        return True
    if meta.get("is_hidden") is True:
        return True

    return False


def resolve_disambiguated_label(meta: Dict[str, Any]) -> str:
    """
    Resolves the semantic question label for an input/select/textarea when multiple
    fields share a single wrapper `<label>` (e.g. JazzHR's shared `<label>Address*</label>`
    over street, city, state, and postal inputs) or use compact/Rails attribute names
    (BreezyHR `cName`/`cLocation`, Pinpoint `application_form[application][first_name]`,
    Paylocity `public-site-address-*`).
    """
    fid = (meta.get("id") or "").strip()
    name = (meta.get("name") or "").strip()
    placeholder = (meta.get("placeholder") or "").strip()
    aria_label = (meta.get("aria_label") or "").strip()
    raw_label = (meta.get("raw_label") or meta.get("label") or "").strip()

    ident = f"{fid} {name}".lower()

    # 1. JazzHR / Resumator & Paylocity shared Address* container disambiguation
    if "resumator-address-value" in ident or re.search(r"\b(street_address|address_line_1|address1|addressline1)\b", ident):
        return "Street Address"
    if "resumator-city-value" in ident or re.search(r"\b(city|locality|town)\b", ident) or placeholder.lower() in ("city", "town"):
        if not raw_label or re.match(r"^address\s*\*?$", raw_label, re.I) or raw_label.lower() in ("location", "city"):
            return "City"
    if "resumator-state-value" in ident or re.search(r"\b(state|province|region)\b", ident) or placeholder.lower() in ("state", "state/province", "state / province"):
        if not raw_label or re.match(r"^address\s*\*?$", raw_label, re.I) or raw_label.lower() in ("location", "state"):
            return "State"
    if "resumator-postal-value" in ident or re.search(r"\b(postal|postcode|zip|zipcode|zip_code|postal_code)\b", ident) or placeholder.lower() in ("zip", "zip code", "postal code", "postcode"):
        if not raw_label or re.match(r"^address\s*\*?$", raw_label, re.I) or raw_label.lower() in ("location", "zip", "postal code"):
            return "Postal / Zip Code"

    # 2. BreezyHR compact c* field names
    breezy_map = {
        "cname": "Full Name",
        "cemail": "Email Address",
        "cphonenumber": "Phone Number",
        "clocation": "Current Location (City, State)",
        "csalary": "Desired Salary",
        "csummary": "Summary",
        "ccoverletter": "Cover Letter",
    }
    if name.lower() in breezy_map:
        if not raw_label or len(raw_label) < 2 or re.match(r"^address\s*\*?$", raw_label, re.I):
            return breezy_map[name.lower()]
        # Even if raw_label exists, if it's cLocation or cPhoneNumber make sure it's clear
        if name.lower() == "clocation" and "location" not in raw_label.lower() and "address" not in raw_label.lower():
            return breezy_map[name.lower()]

    # 3. Pinpoint HQ Rails bracketed attribute names: application_form[application][first_name]
    m_rails = re.findall(r"\[([a-zA-Z0-9_]+)\]", name)
    if m_rails:
        last_key = m_rails[-1].lower()
        rails_map = {
            "first_name": "First Name",
            "last_name": "Last Name",
            "preferred_name": "Preferred Name",
            "email": "Email Address",
            "phone": "Phone Number",
            "phone_number": "Phone Number",
            "linkedin_profile_url": "LinkedIn URL",
            "address_1": "Street Address",
            "address_2": "Address Line 2",
            "town": "City",
            "city": "City",
            "county": "State",
            "state": "State",
            "postcode": "Postal / Zip Code",
            "country": "Country",
            "channel": "How did you hear about this job?",
        }
        if last_key in rails_map and (not raw_label or re.match(r"^address\s*\*?$", raw_label, re.I)):
            return rails_map[last_key]

    # 4. Fallback priority: raw_label -> aria_label -> placeholder -> humanized name/id
    if raw_label and not re.match(r"^(?:yes|no|select|choose|\*)+$", raw_label, re.I):
        return raw_label
    if aria_label:
        return aria_label
    if placeholder:
        return placeholder
    return re.sub(r"[_\-\[\]]+", " ", name or fid).strip()


def select_best_resume_input_index(file_inputs_meta: List[Dict[str, Any]]) -> Tuple[Optional[int], bool]:
    """
    Given metadata for all `<input type="file">` elements on a page, returns:
      (best_resume_input_index, is_cover_letter_required)
    Protects against Paylocity's `#btn-forceResume` auto-parser trap by strictly preferring
    `#btn-resume` (or manual resume upload inputs) and skipping cover letter / photo inputs.
    """
    best_idx: Optional[int] = None
    best_score = -999
    cover_letter_required = False

    for idx, meta in enumerate(file_inputs_meta):
        fid = (meta.get("id") or "").strip()
        name = (meta.get("name") or "").strip()
        lbl = (meta.get("label") or "").strip()
        req = bool(meta.get("required"))
        ident_low = f"{fid} {name} {lbl}".lower()

        # Check if this is a cover letter upload input
        if any(k in ident_low for k in ("cover_letter", "coverletter", "cover letter", "btn-coverletter")):
            if req or "*" in lbl:
                cover_letter_required = True
            continue

        # Explicitly skip Paylocity's auto-parse trap input (#btn-forceResume)
        if fid.lower() == "btn-forceresume" or "forceresume" in ident_low:
            continue

        # Skip avatar / photo / portfolio / transcript inputs
        if any(k in ident_low for k in ("avatar", "photo", "headshot", "picture", "transcript", "portfolio", "work_sample")):
            continue

        score = 0
        if fid.lower() == "btn-resume":
            score += 100
        if "application_form[application][cv]" in name.lower() or "resumator-resume-value" in fid.lower() or name.lower() == "cresume":
            score += 90
        if any(k in ident_low for k in ("resume", "cv", "curriculum")):
            score += 50
        if meta.get("is_visible"):
            score += 10
        if score > best_score:
            best_score = score
            best_idx = idx

    return best_idx, cover_letter_required


class UniversalGuestFiller:
    """
    Umbrella 2: Sandboxed Universal Guest-Form Filler.
    Handles Boutique No-Login ATS platforms (Pinpoint, BreezyHR, JazzHR, Paylocity, Dover,
    Recruitee, Personio, Rippling) and clean corporate guest HTML forms without touching
    any Umbrella 1 native filler code.
    """

    def __init__(self, qe: QuestionEngine, healer: SelfHealer):
        self.qe = qe
        self.healer = healer

    def fill_universal(
        self,
        page: Page,
        url: str,
        ats: str,
        company: str,
        job_title: str,
        resume_path: str,
        report: Dict[str, Any],
        dry_run: bool = False,
    ) -> None:
        # Normalize URL if it's a boutique ATS detail link
        target_url, norm_label = normalize_boutique_apply_url(url)
        if norm_label:
            report["ats"] = norm_label

        page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(2500)
        report["final_url"] = page.url

        # 1. Check 404 / Closed Job
        if self._is_dead_or_closed_page(page):
            report["status"] = "closed_or_expired"
            report["errors"].append("Job posting is 404 or no longer accepting applications.")
            return

        # 2. If no file input is on screen yet, try clicking an Apply / Apply Now button or link
        if page.locator("input[type='file']").count() == 0:
            self._click_or_follow_apply_entry(page, report)

        # 3. Check 404 or Auth Wall after navigation/click
        if self._is_dead_or_closed_page(page):
            report["status"] = "closed_or_expired"
            report["errors"].append("Job posting is 404 or no longer accepting applications.")
            return

        if self._is_auth_wall_blocking(page):
            report["status"] = "custom_auth_wall"
            report["errors"].append("Skipped: Portal requires account registration or password login (custom_auth_wall).")
            return

        # 4. Dismiss cookie banners or floating chat widgets that might block clicks
        self._dismiss_overlays_and_cookies(page)

        # 5. Paylocity Guard: Uncheck 'useAttachedResumeToFillOutApplication' BEFORE uploading resume!
        try:
            pl_auto_cb = page.locator(
                "input[name='useAttachedResumeToFillOutApplication'], input#useAttachedResumeToFillOutApplication"
            ).first
            if pl_auto_cb.count() > 0 and pl_auto_cb.is_checked():
                pl_auto_cb.uncheck(force=True)
                page.wait_for_timeout(300)
        except Exception:
            pass

        # 6. Smart Resume Upload + Required Cover Letter Check
        cl_required = self._upload_resume_safely(page, resume_path, report)
        if cl_required:
            report["status"] = "skipped_cover_letter_required"
            msg = "Skipped: Portal requires a mandatory Cover Letter file upload."
            report.setdefault("warnings", []).append(msg)
            report["errors"].append(msg)
            return

        # 7. Fill all visible text, email, tel, url, number, textarea, and native select fields
        self._fill_standard_dom_fields(page, company, job_title, report)

        # 8. Fill custom ARIA comboboxes / Select2 / React-Select dropdowns
        self._fill_custom_comboboxes(page, company, job_title, report)

        # 9. Fill radio groups (both [role='radiogroup']/fieldset and native input[type='radio'] groups)
        self._fill_radio_groups(page, company, job_title, report)

        # 10. Check mandatory consent / privacy / terms checkboxes
        self._check_consent_boxes(page, company, job_title, report)

        # 11. Second-pass scan for conditional fields that appeared after selecting radios/dropdowns
        page.wait_for_timeout(600)
        self._fill_standard_dom_fields(page, company, job_title, report)
        self._fill_custom_comboboxes(page, company, job_title, report)
        self._fill_radio_groups(page, company, job_title, report)

        report["status"] = "staged_ready"

    @staticmethod
    def _is_dead_or_closed_page(page: Page) -> bool:
        try:
            u = (page.url or "").lower()
            if "/404/" in u or u.endswith("/404"):
                return True
            body = (page.locator("body").inner_text(timeout=2000) or "").lower()
            if len(body.strip()) < 250 and any(
                k in body
                for k in (
                    "404 not found",
                    "page not found",
                    "job no longer exists",
                    "this job is no longer available",
                    "position has been filled",
                    "no longer accepting applications",
                )
            ):
                return True
        except Exception:
            pass
        return False

    @staticmethod
    def _is_auth_wall_blocking(page: Page) -> bool:
        try:
            u = (page.url or "").lower()
            if is_enterprise_auth_wall_url(u):
                return True
            state = page.evaluate(
                """() => {
                const isVis = (el) => {
                    if (!el) return false;
                    const s = window.getComputedStyle(el);
                    if (s.display === 'none' || s.visibility === 'hidden' || parseFloat(s.opacity) === 0) return false;
                    const r = el.getBoundingClientRect();
                    return r.width > 5 && r.height > 5;
                };
                const pwInputs = Array.from(document.querySelectorAll('input[type="password"]')).filter(isVis);
                const fileInputs = Array.from(document.querySelectorAll('input[type="file"]'));
                const textInputs = Array.from(document.querySelectorAll('input[type="text"], input[type="email"], textarea')).filter(isVis);
                const bodyText = (document.body.innerText || '').toLowerCase();
                return {
                    pwCount: pwInputs.length,
                    fileCount: fileInputs.length,
                    textCount: textInputs.length,
                    hasAuthText: (
                        bodyText.includes('sign in to apply') ||
                        bodyText.includes('create an account to apply') ||
                        bodyText.includes('log in to your account') ||
                        bodyText.includes('forgot your password')
                    )
                };
            }"""
            )
            if state.get("pwCount", 0) > 0 and state.get("fileCount", 0) == 0:
                return True
            if state.get("hasAuthText") and state.get("fileCount", 0) == 0 and state.get("textCount", 0) <= 2:
                return True
        except Exception:
            pass
        return False

    def _click_or_follow_apply_entry(self, page: Page, report: Dict[str, Any]) -> None:
        try:
            apply_href = page.evaluate(
                """() => {
                const links = Array.from(document.querySelectorAll('a[href]'));
                for (const a of links) {
                    const txt = (a.innerText || a.getAttribute('aria-label') || '').trim().toLowerCase();
                    const href = a.href || '';
                    if (!href || href.startsWith('javascript:') || href.startsWith('mailto:')) continue;
                    if (
                        /^apply(\\s+now|\\s+for\\s+this\\s+job|\\s+online|\\s+here)?$/i.test(txt) ||
                        href.includes('/applications/new') ||
                        href.includes('recruiting.paylocity.com/recruiting/jobs/Apply') ||
                        (href.includes('.breezy.hr/p/') && href.endsWith('/apply')) ||
                        href.includes('.applytojob.com/apply/')
                    ) {
                        return href;
                    }
                }
                return null;
            }"""
            )
            if apply_href:
                norm_href, norm_lbl = normalize_boutique_apply_url(apply_href)
                if norm_lbl:
                    report["ats"] = norm_lbl
                page.goto(norm_href, wait_until="domcontentloaded", timeout=25000)
                page.wait_for_timeout(2500)
                report["final_url"] = page.url
                return

            btn = page.locator(
                "button:has-text('Apply Now'), button:has-text('Apply for this job'), "
                "button:has-text('Apply Online'), a:has-text('Apply Now'), "
                "a:has-text('Apply for this job'), button:has-text('Apply')"
            ).first
            if btn.count() > 0 and btn.is_visible():
                btn.click(timeout=5000)
                page.wait_for_timeout(2500)
                report["final_url"] = page.url
        except Exception:
            pass

    @staticmethod
    def _dismiss_overlays_and_cookies(page: Page) -> None:
        try:
            page.evaluate(
                """() => {
                const hideSelectors = [
                    '#joveo-web-widget-container',
                    '#onetrust-banner-sdk',
                    '.cc-window',
                    '[id*="cookie-banner"]',
                    '[class*="cookie-banner"]',
                    'iframe[title*="chat" i]',
                    '#hubspot-messages-iframe-container'
                ];
                for (const sel of hideSelectors) {
                    document.querySelectorAll(sel).forEach(el => { el.style.display = 'none'; });
                }
            }"""
            )
        except Exception:
            pass

    def _upload_resume_safely(self, page: Page, resume_path: str, report: Dict[str, Any]) -> bool:
        """
        Inspects all `<input type="file">` elements, selects the safe resume input
        (avoiding `#btn-forceResume` and cover letter inputs), uploads `resume_path`,
        and returns `True` if a required cover letter file input blocks the application.
        """
        try:
            file_metas = page.evaluate(
                """() => {
                const inputs = Array.from(document.querySelectorAll('input[type="file"]'));
                return inputs.map((el, idx) => {
                    el.setAttribute('data-agy-file-idx', String(idx));
                    const wrap = el.closest('.form-group, .field, .question, fieldset, div') || el.parentElement;
                    const lblEl = (el.id ? document.querySelector(`label[for="${CSS.escape(el.id)}"]`) : null) ||
                                  el.closest('label') ||
                                  (wrap ? wrap.querySelector('label, .control-label, .field-label') : null);
                    const lbl = (lblEl ? lblEl.innerText : (el.getAttribute('aria-label') || '')).replace(/\\s+/g, ' ').trim();
                    const r = el.getBoundingClientRect();
                    return {
                        idx,
                        id: el.id || '',
                        name: el.name || '',
                        label: lbl,
                        required: Boolean(el.required || el.getAttribute('aria-required') === 'true' || lbl.includes('*')),
                        is_visible: r.width > 0 && r.height > 0
                    };
                });
            }"""
            )
            best_idx, cl_req = select_best_resume_input_index(file_metas or [])
            if best_idx is not None:
                f_loc = page.locator(f"input[type='file'][data-agy-file-idx='{best_idx}']").first
                if f_loc.count() > 0:
                    f_loc.set_input_files(resume_path)
                    page.wait_for_timeout(2000)
                    chosen = file_metas[best_idx]
                    report["fields_filled"].append(
                        {
                            "field": chosen.get("name") or chosen.get("id") or "resume_file",
                            "label": chosen.get("label") or "Resume / CV",
                            "value": resume_path.split("/")[-1],
                            "type": "file",
                        }
                    )
            return cl_req
        except Exception as e:
            report["errors"].append(f"Resume upload warning: {e}")
            return False

    def _fill_standard_dom_fields(self, page: Page, company: str, job_title: str, report: Dict[str, Any]) -> None:
        try:
            fields_meta = page.evaluate(
                """() => {
                const isVis = (el) => {
                    if (!el) return false;
                    const s = window.getComputedStyle(el);
                    if (s.display === 'none' || s.visibility === 'hidden' || parseFloat(s.opacity) === 0) return false;
                    const r = el.getBoundingClientRect();
                    return r.width >= 5 && r.height >= 5;
                };
                const nodes = Array.from(document.querySelectorAll(
                    'input:not([type="hidden"]):not([type="file"]):not([type="submit"]):not([type="button"]):not([type="reset"]):not([type="checkbox"]):not([type="radio"]):not([type="password"]), textarea, select'
                ));
                return nodes.map((el, idx) => {
                    el.setAttribute('data-agy-univ-idx', String(idx));
                    const vis = isVis(el);
                    let rawLabel = '';
                    if (el.id) {
                        try {
                            const lFor = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                            if (lFor) rawLabel = lFor.innerText || '';
                        } catch (e) {}
                    }
                    if (!rawLabel) {
                        const parentLbl = el.closest('label');
                        if (parentLbl) rawLabel = parentLbl.innerText || '';
                    }
                    if (!rawLabel) {
                        const wrap = el.closest('.form-group, .field, .question, .resumator-field-wrapper, .application-question, fieldset, li') || el.parentElement;
                        if (wrap) {
                            const lCand = wrap.querySelector('label, legend, .control-label, .field-label, h4, h5, strong');
                            if (lCand) rawLabel = lCand.innerText || '';
                        }
                    }
                    rawLabel = rawLabel.replace(/\\s+/g, ' ').trim();
                    const opts = el.tagName === 'SELECT'
                        ? Array.from(el.options).map(o => (o.text || '').trim()).filter(Boolean)
                        : [];
                    return {
                        idx,
                        tag: el.tagName.toLowerCase(),
                        type: (el.getAttribute('type') || (el.tagName === 'SELECT' ? 'select' : 'text')).toLowerCase(),
                        id: el.id || '',
                        name: el.name || '',
                        className: typeof el.className === 'string' ? el.className : '',
                        placeholder: el.getAttribute('placeholder') || '',
                        aria_label: el.getAttribute('aria-label') || '',
                        raw_label: rawLabel,
                        tabindex: el.getAttribute('tabindex') || '',
                        aria_hidden: el.getAttribute('aria-hidden') || '',
                        is_hidden: !vis,
                        required: Boolean(el.required || el.getAttribute('aria-required') === 'true' || rawLabel.includes('*')),
                        currentValue: (el.value || '').trim(),
                        currentText: el.tagName === 'SELECT' ? ((el.selectedOptions && el.selectedOptions[0] && el.selectedOptions[0].text) || '').trim() : '',
                        options: opts
                    };
                });
            }"""
            )
        except Exception:
            return

        already_filled_keys = {f.get("field") for f in report.get("fields_filled", [])}

        for meta in fields_meta or []:
            if is_honeypot_field(meta):
                continue

            idx = meta["idx"]
            fid = meta.get("id") or ""
            name = meta.get("name") or ""
            fkey = name or fid or f"univ_field_{idx}"
            if fkey in already_filled_keys:
                continue

            cur_val = meta.get("currentValue") or ""
            tag = meta.get("tag")
            # Skip already populated text inputs unless it's a select still sitting on a placeholder
            saved_choice = tag == "select" and cur_val and not re.search(r"^(?:|-+|select\b.*|choose\b.*|please select.*|--.*)$", (meta.get("currentText") or "").strip().lower())
            if (cur_val and tag != "select") or (getattr(self, "keep_saved_answers", False) and saved_choice):
                continue  # (Amazon keeps its saved profile: a chosen select value is not re-answered either)

            label = resolve_disambiguated_label(meta)
            if not label:
                continue

            # Required cover letter text check: if a textarea explicitly asks for a cover letter and is optional, leave blank
            lbl_low = label.lower()
            if "cover letter" in lbl_low and not meta.get("required"):
                continue

            loc = page.locator(f"[data-agy-univ-idx='{idx}']").first
            if loc.count() == 0 or not loc.is_visible():
                continue

            if tag == "select":
                opts = meta.get("options") or []
                ans = self.qe.answer_question(
                    label=label,
                    field_type="select",
                    options=opts,
                    company=company,
                    job_title=job_title,
                    required=bool(meta.get("required")),
                    field_name=name or fid,
                )
                if not ans:
                    continue
                matched_opt = self.healer.find_best_select_option(ans, opts, question_label=label) or ans
                try:
                    loc.select_option(label=matched_opt, timeout=2500)
                    report["fields_filled"].append({"field": fkey, "label": label[:80], "value": matched_opt, "type": "select"})
                    already_filled_keys.add(fkey)
                except Exception:
                    try:
                        # Fallback: match option value or partial text via JS
                        picked = page.evaluate(
                            """([idx, target]) => {
                            const sel = document.querySelector(`[data-agy-univ-idx="${idx}"]`);
                            if (!sel || !sel.options) return null;
                            const tLow = target.toLowerCase().trim();
                            // exact first, then whole-word containment only ("Male" never picks "Female")
                            const word = (hay, nd) => { if (!nd) return false; let i = hay.indexOf(nd); while (i >= 0) { const e = i + nd.length; if ((i === 0 || !/[a-z0-9]/.test(hay[i - 1])) && (e >= hay.length || !/[a-z0-9]/.test(hay[e]))) return true; i = hay.indexOf(nd, i + 1); } return false; };
                            const opts = Array.from(sel.options).filter(o => {
                                const tl = (o.text || '').trim().toLowerCase();
                                return tl && !tl.startsWith('select') && !tl.startsWith('choose') && tl !== '--';
                            });
                            const o = opts.find(o => (o.text || '').trim().toLowerCase() === tLow) ||
                                      opts.find(o => { const tl = (o.text || '').trim().toLowerCase(); return word(tl, tLow) || word(tLow, tl); });
                            if (!o) return null;
                            sel.value = o.value;
                            sel.dispatchEvent(new Event('change', { bubbles: true }));
                            return (o.text || '').trim();
                        }""",
                            [idx, str(matched_opt)],
                        )
                        if picked:
                            report["fields_filled"].append({"field": fkey, "label": label[:80], "value": picked, "type": "select"})
                            already_filled_keys.add(fkey)
                    except Exception:
                        pass
            else:
                ans = self.qe.answer_question(
                    label=label,
                    field_type=meta.get("type") or "text",
                    options=None,
                    company=company,
                    job_title=job_title,
                    required=bool(meta.get("required")),
                    field_name=name or fid,
                )
                if ans is None or str(ans).strip() == "":
                    continue
                try:
                    loc.fill(str(ans).strip(), timeout=2500)
                    loc.dispatch_event("change")
                    loc.dispatch_event("blur")
                    report["fields_filled"].append({"field": fkey, "label": label[:80], "value": str(ans).strip(), "type": meta.get("type") or "text"})
                    already_filled_keys.add(fkey)
                except Exception:
                    pass

    def _fill_custom_comboboxes(self, page: Page, company: str, job_title: str, report: Dict[str, Any]) -> None:
        """
        Handles custom ARIA comboboxes, Select2 dropdowns (Pinpoint HQ), and button[aria-haspopup='listbox']
        controls (Paylocity).
        """
        try:
            combos = page.evaluate(
                """() => {
                const isVis = (el) => {
                    if (!el) return false;
                    const s = window.getComputedStyle(el);
                    if (s.display === 'none' || s.visibility === 'hidden' || parseFloat(s.opacity) === 0) return false;
                    const r = el.getBoundingClientRect();
                    return r.width > 10 && r.height > 10;
                };
                const nodes = Array.from(document.querySelectorAll(
                    '[role="combobox"], button[aria-haspopup="listbox"], .select2-selection'
                )).filter(isVis);
                return nodes.map((el, idx) => {
                    el.setAttribute('data-agy-combo-idx', String(idx));
                    const wrap = el.closest('.form-group, .field, .question, fieldset, div[class*="field"], div[class*="select"]') || el.parentElement;
                    const lblEl = (el.id ? document.querySelector(`label[for="${CSS.escape(el.id)}"]`) : null) ||
                                  (wrap ? wrap.querySelector('label, legend, .control-label, .field-label') : null);
                    const rawLabel = (lblEl ? lblEl.innerText : (el.getAttribute('aria-label') || '')).replace(/\\s+/g, ' ').trim();
                    const curText = (el.innerText || el.value || '').replace(/\\s+/g, ' ').trim();
                    return {
                        idx,
                        id: el.id || '',
                        name: el.getAttribute('name') || '',
                        raw_label: rawLabel,
                        curText
                    };
                });
            }"""
            )
        except Exception:
            return

        for cmeta in combos or []:
            idx = cmeta["idx"]
            label = resolve_disambiguated_label(cmeta)
            if not label:
                continue
            cur_txt = (cmeta.get("curText") or "").lower()
            if cur_txt and not any(p in cur_txt for p in ("select", "choose", "search", "type", "--", "none")):
                if len(cur_txt) > 1:
                    continue

            loc = page.locator(f"[data-agy-combo-idx='{idx}']").first
            if loc.count() == 0 or not loc.is_visible():
                continue

            try:
                loc.scroll_into_view_if_needed(timeout=1500)
                loc.click(timeout=2000)
                page.wait_for_timeout(450)
                opts = page.evaluate(
                    """() => {
                    const isVis = (el) => {
                        if (!el) return false;
                        const s = window.getComputedStyle(el);
                        if (s.display === 'none' || s.visibility === 'hidden') return false;
                        const r = el.getBoundingClientRect();
                        return r.width > 5 && r.height > 5;
                    };
                    const items = Array.from(document.querySelectorAll(
                        '[role="option"], .select2-results__option, .select__option, ul[role="listbox"] li'
                    )).filter(isVis);
                    return items.map(el => (el.innerText || '').replace(/\\s+/g, ' ').trim()).filter(Boolean);
                }"""
                )
                ans = self.qe.answer_question(
                    label=label,
                    field_type="select",
                    options=opts if opts else None,
                    company=company,
                    job_title=job_title,
                    required=True,
                )
                if not ans:
                    page.keyboard.press("Escape")
                    continue

                best_opt = self.healer.find_best_select_option(ans, opts, question_label=label) if opts else ans
                target_str = str(best_opt or ans).strip()

                clicked = page.evaluate(
                    """(target) => {
                    const isVis = (el) => {
                        const r = el.getBoundingClientRect();
                        return r.width > 5 && r.height > 5;
                    };
                    const items = Array.from(document.querySelectorAll(
                        '[role="option"], .select2-results__option, .select__option, ul[role="listbox"] li'
                    )).filter(isVis);
                    const tLow = target.toLowerCase().trim();
                    // exact first, then whole-word containment only ("Male" never picks "Female")
                    const word = (hay, nd) => { if (!nd) return false; let i = hay.indexOf(nd); while (i >= 0) { const e = i + nd.length; if ((i === 0 || !/[a-z0-9]/.test(hay[i - 1])) && (e >= hay.length || !/[a-z0-9]/.test(hay[e]))) return true; i = hay.indexOf(nd, i + 1); } return false; };
                    const norm = el => (el.innerText || '').replace(/\\s+/g, ' ').trim();
                    const item = items.find(el => norm(el).toLowerCase() === tLow) ||
                                 items.find(el => { const tl = norm(el).toLowerCase(); return word(tl, tLow) || word(tLow, tl); });
                    if (!item) return null;
                    item.click();
                    return norm(item);
                }""",
                    target_str,
                )
                if clicked:
                    report["fields_filled"].append({"field": f"combo_{idx}", "label": label[:80], "value": clicked, "type": "combobox"})
                else:
                    page.keyboard.press("Escape")
            except Exception:
                try:
                    page.keyboard.press("Escape")
                except Exception:
                    pass

    def _fill_radio_groups(self, page: Page, company: str, job_title: str, report: Dict[str, Any]) -> None:
        """
        Handles native `<input type="radio" name="...">` groups (Pinpoint, BreezyHR, JazzHR)
        and custom `[role="radiogroup"]` containers.
        """
        try:
            groups = page.evaluate(
                """() => {
                const byName = new Map();
                const radios = Array.from(document.querySelectorAll('input[type="radio"]'));
                for (const r of radios) {
                    const nm = r.name || r.id || '';
                    if (!nm) continue;
                    if (!byName.has(nm)) byName.set(nm, []);
                    byName.get(nm).push(r);
                }
                const result = [];
                for (const [name, arr] of byName.entries()) {
                    const checkedIdx = arr.findIndex(r => r.checked);
                    const options = arr.map((r, i) => {
                        r.setAttribute('data-agy-radio-item', `${name}__${i}`);
                        const lFor = r.id ? document.querySelector(`label[for="${CSS.escape(r.id)}"]`) : null;
                        const pLbl = r.closest('label');
                        const txt = ((lFor ? lFor.innerText : (pLbl ? pLbl.innerText : r.value)) || '').replace(/\\s+/g, ' ').trim();
                        return { key: `${name}__${i}`, text: txt || r.value || '' };
                    });
                    const first = arr[0];
                    const container = first.closest('fieldset, .form-group, .field, .question, .resumator-field-wrapper, li, div[class*="question"]') || first.parentElement?.parentElement;
                    let qLabel = '';
                    if (container) {
                        const cands = Array.from(container.querySelectorAll('legend, label, h4, h5, p, strong, .field-label, .control-label'));
                        for (const c of cands) {
                            if (c.querySelector('input[type="radio"]') || c.closest('label')?.querySelector('input[type="radio"]')) continue;
                            const t = (c.innerText || '').replace(/\\s+/g, ' ').trim();
                            if (t && t.length > 3 && !/^(yes|no|true|false)$/i.test(t)) {
                                qLabel = t;
                                break;
                            }
                        }
                    }
                    result.push({ name, label: qLabel || name, options, checked: checkedIdx });
                }
                return result;
            }"""
            )
        except Exception:
            return

        for grp in groups or []:
            gname = grp.get("name") or ""
            glabel = grp.get("label") or gname
            opts_meta = grp.get("options") or []
            opt_texts = [o.get("text") or "" for o in opts_meta if o.get("text")]
            if not opt_texts:
                continue
            # Self-ID option sets are answered from the profile whatever text sits above them (an accommodation
            # preamble above the disability options once made the engine answer "No" to the wrong question)
            self_id = _self_id_label(opt_texts)
            glabel = self_id or glabel
            checked_idx = grp.get("checked", -1)
            if checked_idx is not None and checked_idx >= 0 and (not self_id or getattr(self, "keep_saved_answers", False)):
                continue   # already answered; only self-ID answers are re-checked (never on Amazon: its saved profile wins)

            ans = self.qe.answer_question(
                label=glabel,
                field_type="radio",
                options=opt_texts,
                company=company,
                job_title=job_title,
                required=True,
                field_name=gname,
            )
            if not ans:
                continue

            best_opt = self.healer.find_best_select_option(ans, opt_texts, question_label=glabel) or ans
            target_low = str(best_opt).strip().lower()
            # exact first, then whole-word containment only ("Male" never picks "Female")
            chosen_meta = next((o for o in opts_meta if (o.get("text") or "").strip().lower() == target_low), None)
            if chosen_meta is None:
                chosen_meta = next((o for o in opts_meta if _word_contains((o.get("text") or "").strip().lower(), target_low)
                                    or _word_contains(target_low, (o.get("text") or "").strip().lower())), None)
            if not chosen_meta and opts_meta:
                continue
            if chosen_meta and checked_idx is not None and checked_idx >= 0 and chosen_meta.get("key", "").endswith(f"__{checked_idx}"):
                continue   # the saved answer already matches the profile

            rkey = chosen_meta["key"]
            try:
                clicked = page.evaluate(
                    """(rkey) => {
                    const r = document.querySelector(`input[type="radio"][data-agy-radio-item="${CSS.escape(rkey)}"]`);
                    if (!r) return false;
                    const lFor = r.id ? document.querySelector(`label[for="${CSS.escape(r.id)}"]`) : null;
                    const pLbl = r.closest('label');
                    if (lFor) lFor.click();
                    else if (pLbl) pLbl.click();
                    else r.click();
                    r.checked = true;
                    r.dispatchEvent(new Event('change', { bubbles: true }));
                    return true;
                }""",
                    rkey,
                )
                if clicked:
                    report["fields_filled"].append(
                        {
                            "field": gname,
                            "label": glabel[:80],
                            "value": chosen_meta.get("text"),
                            "type": "radio",
                        }
                    )
            except Exception:
                pass

    @staticmethod
    def _check_consent_boxes(page: Page, company: str, job_title: str, report: Dict[str, Any]) -> None:
        """
        Checks mandatory privacy policy / terms / certification checkboxes while leaving
        Paylocity's `useAttachedResumeToFillOutApplication` unchecked.
        """
        try:
            checked_labels = page.evaluate(
                """() => {
                const boxes = Array.from(document.querySelectorAll('input[type="checkbox"]'));
                const checked = [];
                for (const cb of boxes) {
                    if (cb.name === 'useAttachedResumeToFillOutApplication' || cb.id === 'useAttachedResumeToFillOutApplication') continue;
                    if (cb.checked) continue;
                    const lFor = cb.id ? document.querySelector(`label[for="${CSS.escape(cb.id)}"]`) : null;
                    const pLbl = cb.closest('label');
                    const wrap = cb.closest('.form-group, .field, div') || cb.parentElement;
                    const txt = ((lFor ? lFor.innerText : (pLbl ? pLbl.innerText : (wrap ? wrap.innerText : ''))) || '').replace(/\\s+/g, ' ').trim();
                    const tl = txt.toLowerCase();
                    // Opt-ins are the user's call: never tick marketing / job-alert / talent-community boxes unless required
                    const optIn = /marketing|promotional|newsletter|job alerts?|receive (email )?updates|new job opportunit|future (job )?opportunit|talent (community|network|pool)|keep me (informed|updated)|subscribe/.test(tl);
                    const isRequired = cb.required || cb.getAttribute('aria-required') === 'true';
                    if (optIn && !isRequired) continue;
                    if (
                        (cb.required || tl.includes('privacy') || tl.includes('agree') || tl.includes('consent') || tl.includes('acknowledge') || tl.includes('certify') || tl.includes('terms')) &&
                        !tl.includes('parse') && !tl.includes('populate')
                    ) {
                        if (lFor) lFor.click();
                        else if (pLbl) pLbl.click();
                        else cb.click();
                        cb.checked = true;
                        cb.dispatchEvent(new Event('change', { bubbles: true }));
                        checked.push(txt.slice(0, 80));
                    }
                }
                return checked;
            }"""
            )
            for cl in checked_labels or []:
                report["fields_filled"].append({"field": "consent_checkbox", "label": cl, "value": "Checked", "type": "checkbox"})
        except Exception:
            pass
