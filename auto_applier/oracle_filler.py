"""Oracle Recruiting Cloud ("Candidate Experience") applications: JPMorgan (via contacthr.com), Oracle, Con Edison,
Honeywell, Quest Diagnostics, Tallgrass, Hub Group and every other *.fa.*.oraclecloud.com site.

Flow: /job/<id>/apply/email -> email + the required "I agree with the terms and conditions" box -> NEXT. A returning
profile gets an emailed one-time code (read with the read-only fetch_portal_code); a new one goes straight to the form.
The form is 3-6 steps. Each step is filled by the shared guest-form filler plus three Oracle-specific pieces: yes/no
"pill" button groups, the ZIP-driven address lookup, and the resume slot (never the "Import your profile" upload).
Only "Next" is clicked between steps; the final "Submit" is left to _attempt_live_submit via submit_button(), so a
stage run never submits. The honeypot field is never touched. A visible CAPTCHA stops the run.
"""
import re
import time
from typing import Any, Dict, List, Optional

ORACLE_RX = re.compile(r"^https?://[a-z0-9-]+\.fa\.(?:[a-z0-9-]+\.)*oraclecloud\.com(?::443)?/hcmUI/CandidateExperience/", re.I)
JOB_RX = re.compile(r"(/hcmUI/CandidateExperience/[a-z]{2}(?:-[A-Z]{2})?)(?:/sites/([^/?#]+))?/(?:job|requisitions/preview)/(\d+)", re.I)
NEXT_NAME = re.compile(r"^\s*next\s*$", re.I)
SUBMIT_NAME = re.compile(r"^\s*submit\s*$", re.I)
CODE_SENDERS = ["oraclecloud", "oracle", "no-reply", "noreply", "careers", "recruiting", "talent", "human resources"]
_GENERIC_WORDS = {"the", "and", "inc", "llc", "corp", "company", "group", "services", "of", "co", "usa", "us", "health"}


def code_senders(company: str) -> List[str]:
    """Oracle code emails come from the employer's own name/domain ('Human Resources' @honeywellaerospace.com,
    'ConEdison Careers'), so the company's distinctive words are added to the generic hints."""
    words = [w for w in re.findall(r"[a-z0-9]+", (company or "").lower()) if len(w) > 3 and w not in _GENERIC_WORDS]
    return CODE_SENDERS + words[:3] + (["".join(words[:2])] if len(words) > 1 else [])
MAX_STEPS = 8
# Each email entry makes the employer send a code email. At most one sign-in per site per day, ever.
import json as _json
import os as _os
SIGNIN_LOG = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "logs", "oracle_signins.json")
SIGNIN_MIN_GAP_SEC = 24 * 3600


def _signin_allowed(host: str, now: Optional[float] = None, path: str = "") -> bool:
    try:
        with open(path or SIGNIN_LOG, "r", encoding="utf-8") as f:
            last = (_json.load(f) or {}).get(host)
    except (OSError, ValueError):
        last = None
    return last is None or ((now or time.time()) - float(last)) >= SIGNIN_MIN_GAP_SEC


def _record_signin(host: str, now: Optional[float] = None, path: str = "") -> None:
    path = path or SIGNIN_LOG
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = _json.load(f) or {}
    except (OSError, ValueError):
        data = {}
    data[host] = now or time.time()
    _os.makedirs(_os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        _json.dump(data, f, indent=1)
    _os.replace(tmp, path)


def is_oracle_url(url: str) -> bool:
    return bool(ORACLE_RX.match(url or ""))


def apply_url(url: str) -> str:
    """Job link (job/<id>, requisitions/preview/<id>, with or without a site) -> the application's email screen."""
    u = (url or "").split("#")[0].split("?")[0].replace(":443/", "/")
    m = JOB_RX.search(u)
    if not m:
        return u
    host = u[: u.index("/hcmUI/")]
    site = m.group(2) or "CX_1"
    return f"{host}{m.group(1)}/sites/{site}/job/{m.group(3)}/apply/email"


def _visible_button(page, name_rx):
    """First visible button whose accessible name matches (Oracle keeps hidden copies of Next / Submit)."""
    loc = page.get_by_role("button", name=name_rx)
    for i in range(loc.count()):
        b = loc.nth(i)
        try:
            if b.is_visible():
                return b
        except Exception:
            continue
    return None


def submit_button(page):
    """The form's own final Submit button (visible, text exactly 'Submit'); an empty locator when absent."""
    return _visible_button(page, SUBMIT_NAME) or page.locator("button[data-orc-no-submit]")


def _visible_captcha(page) -> bool:
    try:
        return bool(page.evaluate("""() => [...document.querySelectorAll('iframe')].some(f =>
            /recaptcha\\/api2\\/bframe|hcaptcha\\.com\\/captcha|challenges\\.cloudflare/.test(f.src || '') &&
            f.getBoundingClientRect().width > 50 && f.getBoundingClientRect().height > 50)""", isolated_context=False))
    except Exception:
        return False


def _closed(page) -> bool:
    try:
        t = (page.locator("body").inner_text(timeout=3000) or "")[:3000].lower()
    except Exception:
        return False
    return any(p in t for p in ("job is no longer available", "no longer accepting", "this job has expired",
                                "requisition is no longer", "job not found", "position has been filled"))


def _step_marker(page) -> str:
    """'step 2 of 4' text (or the URL) so we can tell whether Next actually moved on."""
    try:
        m = re.search(r"step \d+ of \d+", page.locator("body").inner_text(timeout=3000), re.I)
        return (m.group(0).lower() if m else "") + "|" + page.url
    except Exception:
        return page.url


def _tick_required_ack(page) -> None:
    """The sign-in screen's single required acknowledgement box. Oracle hides the input behind its label, so the
    label is clicked. Only boxes on the email screen (inside the verification form) are touched."""
    page.evaluate("""() => {
      const form = document.querySelector('quick-email-verification-form, .apply-flow-dialog__form') || document;
      form.querySelectorAll('input[type=checkbox]').forEach(cb => {
        if (cb.checked) return;
        const lab = (cb.id && document.querySelector('label[for="' + cb.id + '"]')) || cb.closest('label');
        (lab || cb).click();
      });
    }""", isolated_context=False)
    page.wait_for_timeout(500)


def _authenticate(page, email: str, report: Dict[str, Any], company: str = "") -> bool:
    em = page.locator("input[name=primary-email], input[type=email]").first
    if not em.count():
        return True   # already signed in (session cookie) - the form is showing
    host = re.sub(r"^https?://", "", page.url).split("/")[0].lower()
    if not _signin_allowed(host):
        report["status"] = "auth_rate_limited"
        report["errors"].append(f"Already signed in to {host} in the last 24 h; not sending another code email today.")
        return False
    _record_signin(host)
    em.fill(email)
    _tick_required_ack(page)   # "I agree with the terms and conditions" / "I have read the Important Privacy Information"
    t0 = time.time() - 5
    page.get_by_role("button", name=NEXT_NAME).first.click(timeout=8000)
    try:   # either the code boxes (returning profile) or the first form step (new profile)
        page.wait_for_selector("input[id^=pin-code], .apply-flow-block, [class*=apply-flow-pagination]", timeout=20000)
    except Exception:
        pass
    page.wait_for_timeout(2500)
    if _visible_captcha(page):
        report["status"] = "staged_captcha_gate"
        report["errors"].append("Oracle sign-in shows a CAPTCHA; left for you.")
        return False
    pins = page.locator("input[id^=pin-code], input[autocomplete=one-time-code], input[aria-label*='digit' i], input[name*=pin i]")
    if pins.count():
        from email_code_fetcher import fetch_portal_code
        code = fetch_portal_code(code_senders(company), t0, max_wait_seconds=120)
        if not code:
            report["status"] = "auth_failed"
            report["errors"].append("Oracle emailed a sign-in code that did not arrive in 2 minutes.")
            return False
        if pins.count() >= len(code):
            for i, ch in enumerate(code):
                pins.nth(i).fill(ch)
        else:
            pins.first.fill(code)
        page.wait_for_timeout(1200)
        v = page.get_by_role("button", name=re.compile(r"^\s*(verify|next|continue)\s*$", re.I))
        if v.count():
            v.first.click()
        page.wait_for_timeout(8000)
        if pins.count() and pins.first.is_visible():
            report["status"] = "auth_failed"
            report["errors"].append("Oracle did not accept the emailed code.")
            return False
    return True


def _fill_pill_groups(page, qe, company: str, job_title: str, report: Dict[str, Any]) -> None:
    """Yes/No and other single-choice questions drawn as a row of buttons inside [role=radiogroup] (no inputs)."""
    groups = page.evaluate("""() => {
      const vis = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
      const out = [];
      document.querySelectorAll('[role=radiogroup]').forEach((g, gi) => {
        if (!vis(g) || g.querySelector('input[type=radio]')) return;
        const btns = [...g.querySelectorAll('button,[role=radio]')].filter(vis);
        if (!btns.length) return;
        const picked = btns.some(b => b.getAttribute('aria-pressed') === 'true' || b.getAttribute('aria-checked') === 'true' || /selected|active/.test(b.className || ''));
        let label = '';
        const lb = g.getAttribute('aria-labelledby');
        if (lb) { const l = document.getElementById(lb.split(' ')[0]); if (l) label = l.innerText; }
        if (!label) label = g.getAttribute('aria-label') || '';
        if (!label) { const wrap = g.closest('.input-row, .apply-flow-block, fieldset, div'); const l = wrap && wrap.querySelector('label, legend, .input-row__label'); if (l) label = l.innerText; }
        g.setAttribute('data-orc-pill', String(gi));
const row = g.closest('.input-row'); const req = !!(g.getAttribute('aria-required') === 'true' || (row && row.querySelector('.input-row__label--required, .input-row__label--required-star')));
        out.push({gi, label: label.replace(/\\s+/g, ' ').trim(), options: btns.map(b => (b.innerText || b.getAttribute('aria-label') || '').trim()), picked, req});
      });
      return out;
    }""", isolated_context=False)
    for g in groups or []:
        if g["picked"] or not g["label"]:
            continue
        if re.match(r"^\s*title\b", g["label"], re.I) and not g["req"]:
            continue   # Mr./Ms. title: optional, left blank
        ans = qe.answer_question(label=g["label"], field_type="radio", options=g["options"], company=company,
                                 job_title=job_title, required=bool(g["req"]))
        if not ans:
            continue
        target = str(ans).strip().lower()
        opts = [o for o in g["options"] if o]
        pick = next((o for o in opts if o.lower() == target), None) or next((o for o in opts if o.lower().startswith(target) or target.startswith(o.lower())), None)
        if not pick:
            continue
        try:
            page.locator(f"[data-orc-pill='{g['gi']}']").locator("button, [role=radio]").filter(
                has_text=re.compile(r"^\s*" + re.escape(pick) + r"\s*$", re.I)).first.click(timeout=3000)
            report["fields_filled"].append({"field": f"pill_{g['gi']}", "label": g["label"][:80], "value": pick, "type": "radio"})
            page.wait_for_timeout(300)
        except Exception:
            pass


def _lookup_options(page, inp):
    """Suggestions of an Oracle cx-select lookup (rendered as grid cells, sometimes as options)."""
    ctl = inp.get_attribute("aria-controls") or inp.get_attribute("aria-owns") or ""
    if not ctl:
        return None
    return page.locator(f"[id='{ctl}'] [role=gridcell], [id='{ctl}'] [role=option], [id='{ctl}'] .cx-select__list-item")


def _fill_address(page, qe, report: Dict[str, Any]) -> None:
    """Oracle's address block (address-form-v2). City / State / County are lookups filtered by each other, so the ZIP
    goes first: clear stale lookups, type the ZIP, pick the suggestion for the profile city (that fills City, State
    and County). Address Line 1 is a suggestion box that keeps typed text."""
    z = page.locator("input[name=postalCode]").first
    try:
        if not z.count() or not z.is_visible():
            return
    except Exception:
        return
    try:
        if not z.input_value():
            zip_code = str(qe.answer_question(label="ZIP Code", field_type="text") or "").strip()[:5]
            city = str(qe.answer_question(label="City", field_type="text") or "").strip().lower()
            if zip_code:
                for nm in ("region1", "city", "region2"):
                    f = page.locator(f"input[name={nm}]").first
                    if f.count() and f.is_visible() and f.input_value():
                        f.click(); f.press("Meta+a"); f.press("Backspace"); f.press("Escape")
                        page.wait_for_timeout(400)
                z.click()
                z.press_sequentially(zip_code, delay=120)
                page.wait_for_timeout(3500)
                opts = _lookup_options(page, z)
                if opts is not None and opts.count():
                    texts = [t.lower() for t in opts.all_inner_texts()]
                    pick = next((k for k, t in enumerate(texts) if city and city in t), 0)
                    opts.nth(pick).click(timeout=3000)
                    page.wait_for_timeout(2000)
                    report["fields_filled"].append({"field": "postalCode", "label": "ZIP Code", "value": "(lookup)", "type": "lookup"})
                else:
                    z.press("Escape")
        a = page.locator("input[name=addressLine1]").first
        if a.count() and a.is_visible() and not a.input_value():
            street = str(qe.answer_question(label="Address Line 1", field_type="text") or "").strip()
            if street:
                a.click()
                a.press_sequentially(street, delay=40)
                page.wait_for_timeout(1500)
                a.press("Tab")
                page.wait_for_timeout(800)
                report["fields_filled"].append({"field": "addressLine1", "label": "Address Line 1", "value": "(street)", "type": "text"})
    except Exception as e:
        report.setdefault("warnings", []).append(f"Oracle address lookup: {type(e).__name__}")


_PROFILE_LOOKUP = re.compile(r"\b(gender|sex|veteran|disability|ethnicity|race|hispanic)\b", re.I)
_ADDRESS_LOOKUPS = {"postalCode", "city", "region1", "region2", "region3", "country", "addressLine1", "phoneNumber"}


def _fill_lookups(page, qe, healer, company: str, job_title: str, report: Dict[str, Any]) -> None:
    """Oracle single-choice lookups (cx-select: input[role=combobox] whose list renders as grid cells). Typed text
    does not count; an option has to be picked from the list. Address and phone lookups are handled elsewhere."""
    inputs = page.locator("input[role=combobox][aria-autocomplete=list]")
    for i in range(inputs.count()):
        inp = inputs.nth(i)
        try:
            if not inp.is_visible():
                continue
            current = inp.input_value().strip()
            name = (inp.get_attribute("name") or "").strip()
            if name in _ADDRESS_LOOKUPS or (inp.get_attribute("id") or "").startswith("country-codes"):
                continue
            label = inp.evaluate("e => ((e.labels && e.labels[0] && e.labels[0].innerText) || e.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim()")
            if not label:
                continue
            # Filled lookups are left alone, except demographic answers: a saved draft may hold a wrong one
            recheck = bool(current) and bool(_PROFILE_LOOKUP.search(label))
            if current and not recheck:
                continue
            inp.click()
            if recheck:
                inp.press("Meta+a")
                inp.press("Backspace")
            page.wait_for_timeout(1500)
            opts = _lookup_options(page, inp)
            texts = [t.strip() for t in (opts.all_inner_texts() if opts is not None else [])][:80]
            if not texts or (len(texts) == 1 and "no results" in texts[0].lower()):
                inp.press("Escape")
                continue
            ans = qe.answer_question(label=label, field_type="select", options=texts, company=company, job_title=job_title,
                                     required="*" in label or inp.get_attribute("aria-required") == "true")
            best = healer.find_best_select_option(ans, texts, question_label=label) if ans else None
            if best is None or (recheck and best.strip().lower() == current.lower()):
                inp.press("Escape")
                if recheck and best is not None:   # unchanged: put the same choice back
                    opts.nth(texts.index(best)).click(timeout=3000)
                continue
            opts.nth(texts.index(best)).click(timeout=3000)
            page.wait_for_timeout(700)
            report["fields_filled"].append({"field": name or f"lookup_{i}", "label": label[:80], "value": best, "type": "lookup"})
        except Exception:
            try:
                inp.press("Escape")
            except Exception:
                pass


def _fill_link(page, report: Dict[str, Any]) -> None:
    """'Link 1' (siteLink-1) takes a full web address: the LinkedIn profile."""
    import persona
    url = (persona.linkedin_url() or "").strip()
    if not url:
        return
    if not url.startswith("http"):
        url = "https://" + url.lstrip("/")
    f = page.locator("input[name='siteLink-1'], input[id^='siteLink-1']").first
    try:
        if f.count() and f.is_visible() and not f.input_value().startswith("http"):
            f.fill(url)
            f.press("Tab")
            report["fields_filled"].append({"field": "siteLink-1", "label": "Link 1", "value": "LinkedIn", "type": "url"})
    except Exception:
        pass


_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]


def _pick_lookup(page, inp, candidates: List[str]) -> bool:
    """Type each candidate into an Oracle lookup and click the option that equals / starts with it."""
    for cand in [c for c in candidates if c]:
        try:
            inp.click()
            inp.press("Meta+a")
            inp.press("Backspace")
            inp.press_sequentially(cand, delay=60)
            page.wait_for_timeout(1300)
            opts = _lookup_options(page, inp)
            if opts is None or not opts.count():
                continue
            texts = [t.strip().lower() for t in opts.all_inner_texts()]
            c = cand.strip().lower()
            k = next((i for i, t in enumerate(texts) if t == c), None)
            if k is None:
                k = next((i for i, t in enumerate(texts) if t.startswith(c)), None)
            if k is not None:
                opts.nth(k).click(timeout=3000)
                page.wait_for_timeout(500)
                return True
        except Exception:
            continue
    try:
        inp.press("Meta+a"); inp.press("Backspace"); inp.press("Escape")
    except Exception:
        pass
    return False


def _month_candidates(mm: str) -> List[str]:
    try:
        n = int(str(mm).strip())
    except (TypeError, ValueError):
        return [str(mm)] if mm else []
    return [_MONTHS[n - 1], _MONTHS[n - 1][:3], f"{n:02d}", str(n)] if 1 <= n <= 12 else []


def _item_count(page, add_rx) -> Optional[int]:
    """Saved entries in the section that owns an 'Add Experience' / 'Add Education' button (None: no such section)."""
    btn = _visible_button(page, add_rx)
    if btn is None:
        return None
    return btn.evaluate("""b => { const blk = b.closest('.apply-flow-block') || b.parentElement;
        return blk ? blk.querySelectorAll('[aria-label="Edit"], .apply-flow-profile-item-tile__edit-item').length : 0; }""")


def _save_item_dialog(page, save_rx, report: Dict[str, Any], what: str) -> bool:
    save = page.locator(".app-dialog__footer-button").filter(has_text=save_rx)
    if not save.count():
        save = page.get_by_role("button", name=save_rx)
    try:
        save.last.click(timeout=4000)
        page.wait_for_timeout(2500)
    except Exception:
        pass
    still_open = page.locator(".app-dialog__footer-button").filter(has_text=save_rx)
    if still_open.count() and still_open.last.is_visible():
        report.setdefault("warnings", []).append(f"Oracle {what} entry did not save: " + "; ".join(_visible_errors(page)[:3]))
        try:
            page.locator(".app-dialog__footer-button").filter(has_text=re.compile(r"^\s*cancel\s*$", re.I)).last.click(timeout=3000)
            page.wait_for_timeout(1000)
        except Exception:
            pass
        return False
    return True


def _fill_profile_items(page, healer, report: Dict[str, Any]) -> None:
    """Experience / Education sections that start empty: add the profile's 3 most recent roles and highest degree."""
    import persona
    prof = persona.profile()
    exp_rx = re.compile(r"^\s*add experience\s*$", re.I)
    if _item_count(page, exp_rx) == 0:
        for role in (prof.get("chronological_history") or [])[:3]:
            try:
                _visible_button(page, exp_rx).click(timeout=4000)
                page.wait_for_selector("input[name=employerName]", timeout=8000)
                page.locator("input[name=employerName]").fill(role.get("company", ""))
                page.locator("input[name=jobTitle]").fill(role.get("title", ""))
                _pick_lookup(page, page.locator("input[id^=month-startDate]").first, _month_candidates(role.get("start_month")))
                _pick_lookup(page, page.locator("input[id^=year-startDate]").first, [str(role.get("start_year") or "")])
                if role.get("is_current"):
                    page.evaluate("""() => { const cb = [...document.querySelectorAll('input[type=checkbox]')].find(c =>
                        /current job|currently work/i.test((c.labels && c.labels[0] && c.labels[0].innerText) || ''));
                        if (cb && !cb.checked) { const l = cb.labels[0]; (l || cb).click(); } }""", isolated_context=False)
                else:
                    _pick_lookup(page, page.locator("input[id^=month-endDate]").first, _month_candidates(role.get("end_month")))
                    _pick_lookup(page, page.locator("input[id^=year-endDate]").first, [str(role.get("end_year") or "")])
                cc = page.locator("input[name=countryCode]").first
                if cc.count() and cc.is_visible():
                    _pick_lookup(page, cc, ["United States"])
                city = page.locator("input[name=employerCity]").first
                if city.count() and city.is_visible():
                    city.fill((role.get("location") or "").split(",")[0].strip())
                resp = page.locator("textarea[name=responsibilities]").first
                if resp.count() and resp.is_visible():
                    resp.fill((role.get("default_description") or "")[:1900])
                if _save_item_dialog(page, exp_rx, report, "experience"):
                    report["fields_filled"].append({"field": "experience", "label": "Experience", "value": role.get("company", ""), "type": "item"})
                else:
                    break
            except Exception as e:
                report.setdefault("warnings", []).append(f"Oracle experience entry: {type(e).__name__}")
                break
    edu_rx = re.compile(r"^\s*add education\s*$", re.I)
    edu = (prof.get("education") or [])[:1]
    if edu and _item_count(page, edu_rx) == 0:
        e = edu[0]
        try:
            _visible_button(page, edu_rx).click(timeout=4000)
            page.wait_for_selector("input[name=contentItemId]", timeout=8000)
            deg = page.locator("input[name=contentItemId]").first
            deg.click()
            page.wait_for_timeout(1300)
            opts = _lookup_options(page, deg)
            texts = [t.strip() for t in (opts.all_inner_texts() if opts is not None else [])]
            best = healer.find_best_select_option(e.get("degree", ""), texts, question_label="Degree") if texts else None
            if best:
                opts.nth(texts.index(best)).click(timeout=3000)
                page.wait_for_timeout(500)
            else:
                deg.press("Escape")
            major = page.locator("input[name=major]").first
            if major.count() and major.is_visible():
                major.fill(e.get("discipline", ""))
            school = page.locator("input[name=educationalEstablishment]").first
            if school.count() and school.is_visible():
                _pick_lookup(page, school, [e.get("school", "")])
            if _save_item_dialog(page, edu_rx, report, "education"):
                report["fields_filled"].append({"field": "education", "label": "Education", "value": best or e.get("degree", ""), "type": "item"})
        except Exception as ex:
            report.setdefault("warnings", []).append(f"Oracle education entry: {type(ex).__name__}")


def _upload_resume(page, resume_path: str, report: Dict[str, Any]) -> None:
    """Resume / CV slot in the documents step. Skips the 'Import your profile from resume' parser on step 1."""
    if not resume_path:
        return
    idx = page.evaluate("""() => {
      const files = [...document.querySelectorAll('input[type=file]')];
      for (let i = 0; i < files.length; i++) {
        const f = files[i];
        if (f.closest('.apply-flow-profile-import, [class*=profile-import]')) continue;
        const block = f.closest('.apply-flow-block, section, fieldset, .file-upload, div');
        const txt = ((block && block.innerText) || f.getAttribute('aria-label') || '').toLowerCase();
        if (/import your profile|import from/.test(txt)) continue;
        if (/cover letter/.test(txt) && !/resume|cv/.test(txt)) continue;
        if (/resume|cv|curriculum/.test(txt)) return i;
      }
      return -1;
    }""", isolated_context=False)
    if idx is None or idx < 0:
        return
    if any(f.get("field") == "resume" for f in report.get("fields_filled", [])):
        return
    try:
        page.locator("input[type=file]").nth(idx).set_input_files(resume_path, timeout=8000)
        page.wait_for_timeout(5000)
        report["fields_filled"].append({"field": "resume", "label": "Resume", "value": resume_path.split("/")[-1], "type": "file"})
    except Exception as e:
        report.setdefault("warnings", []).append(f"Resume upload failed: {type(e).__name__}")


def _visible_errors(page) -> List[str]:
    try:
        return page.evaluate("""() => [...document.querySelectorAll('.input-row__validation, [role=alert], .oj-message-error, [class*=error-message i], [aria-invalid=true]')]
            .filter(e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; })
            .map(e => (e.innerText || e.getAttribute('aria-label') || e.getAttribute('name') || '').trim()).filter(Boolean).slice(0, 8)""", isolated_context=False) or []
    except Exception:
        return []


def fill_oracle(page, url: str, company: str, job_title: str, resume_path: str, report: Dict[str, Any], qe, universal) -> None:
    target = apply_url(url)
    report["final_url"] = target
    page.goto(target, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(7000)
    if _closed(page):
        report["status"] = "closed_or_expired"
        report["errors"].append("Oracle posting is closed.")
        return
    if not _authenticate(page, qe.portal_email(), report, company):
        return
    if _closed(page):
        report["status"] = "closed_or_expired"
        return
    # A returning profile resumes its saved draft at the last step; start from step 1 so every step is checked
    m = re.search(r"(/apply/section/)(\d+)", page.url)
    if m and m.group(2) != "1":
        page.goto(page.url[: m.start(2)] + "1", wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(6000)

    for step in range(MAX_STEPS):
        page.wait_for_timeout(1500)
        if _visible_captcha(page):
            report["status"] = "staged_captcha_gate"
            report["errors"].append("CAPTCHA on the Oracle form; left for you.")
            return
        _fill_address(page, qe, report)
        _fill_profile_items(page, universal.healer, report)
        _upload_resume(page, resume_path, report)
        _fill_link(page, report)
        for _ in range(2):   # second pass for questions that appear after an answer
            _fill_lookups(page, qe, universal.healer, company, job_title, report)   # before text fill: typing doesn't commit a lookup
            universal._fill_standard_dom_fields(page, company, job_title, report)
            universal._fill_custom_comboboxes(page, company, job_title, report)
            universal._fill_radio_groups(page, company, job_title, report)
            _fill_pill_groups(page, qe, company, job_title, report)
            universal._check_consent_boxes(page, company, job_title, report)
            page.wait_for_timeout(600)

        nxt = _visible_button(page, NEXT_NAME)
        sub = _visible_button(page, SUBMIT_NAME)
        if sub is not None and nxt is None:
            errs = _visible_errors(page)
            report["oracle_steps"] = step + 1
            if errs:
                report["status"] = "validation_blocked"
                report["errors"].extend(errs)
            else:
                report["status"] = "staged_ready"
            return
        if nxt is None:
            report["status"] = "validation_blocked"
            report["errors"].append("Oracle form: neither Next nor Submit found.")
            return
        before = _step_marker(page)
        nxt.click(timeout=8000)
        page.wait_for_timeout(4000)
        if _step_marker(page) == before:
            report["status"] = "validation_blocked"
            report["errors"].extend(_visible_errors(page) or [f"Oracle step {step + 1} did not advance."])
            return
    report["status"] = "validation_blocked"
    report["errors"].append("Oracle form had more steps than expected.")
