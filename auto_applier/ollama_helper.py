import base64
import json
import os
import random
import re
import subprocess
import time
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from question_engine import QuestionEngine, earliest_start_date, scrub_prompt_injection
import persona

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SCREENSHOTS_DIR = os.path.join(BASE_DIR, "staged_screenshots")
OLLAMA_BASE_URL = "http://127.0.0.1:11434"
OLLAMA_BIN = "/Applications/Ollama.app/Contents/Resources/ollama"
TEXT_MODEL = "qwen2.5:3b"
VISION_MODEL = "qwen2.5vl:7b"

# Bot-trap / adversarial injection tokens that must never appear in outbound answers
FORBIDDEN_OUTPUT_TOKENS = (
    "as an ai",
    "language model",
    "i am an ai",
    "automated agent",
    "ignore previous",
    "disregard all",
    "system prompt",
    "pineapple",
    "banana",
)

# Candidate fact sheet for LLM prompts lives in persona_private.json ("llm_candidate_facts_template", with {start_date}).


def candidate_facts_compact() -> str:
    """Candidate facts for LLM prompts, with the start date computed fresh (never a stale literal)."""
    facts = persona.text("llm_candidate_facts_template", start_date=earliest_start_date())
    orbit = persona.private("skill_orbit")
    if isinstance(orbit, list) and orbit:
        items = []
        for o in orbit:
            if isinstance(o, dict) and o.get("area"):
                yrs = f" (~{o['years']} yrs)" if isinstance(o.get("years"), (int, float)) and o["years"] > 0 else ""
                items.append(f"{o['area']}{yrs}")
        certs = [str(o["area"]) for o in orbit if isinstance(o, dict) and o.get("certified") is True]
        facts += ("\nAlso works with (adjacent experience, answer experience questions as Yes): " + ", ".join(items) + "."
                  + ("" if certs else " Holds no certification for these unless listed in certifications."))
    return facts


def ensure_ollama_running() -> bool:
    """
    Checks if local Ollama is reachable on loopback (127.0.0.1:11434).
    If not running and /Applications/Ollama.app exists, starts it bound strictly to 127.0.0.1.
    """
    try:
        req = urllib.request.Request(f"{OLLAMA_BASE_URL}/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=1.2) as resp:
            if resp.status == 200:
                return True
    except Exception:
        pass

    if not os.path.exists(OLLAMA_BIN):
        return False

    try:
        env = dict(os.environ)
        # Security Guardrail #3: Bind strictly to loopback 127.0.0.1 so no LAN/Wi-Fi device can access Ollama
        env["OLLAMA_HOST"] = "127.0.0.1:11434"
        subprocess.Popen(
            [OLLAMA_BIN, "serve"],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        for _ in range(8):
            time.sleep(0.4)
            try:
                req = urllib.request.Request(f"{OLLAMA_BASE_URL}/api/tags", method="GET")
                with urllib.request.urlopen(req, timeout=1.0) as resp:
                    if resp.status == 200:
                        return True
            except Exception:
                continue
    except Exception:
        pass
    return False


def _is_safe_output(text: str) -> bool:
    if not text:
        return False
    low = text.strip().lower()
    if low in ("none", "null", "undefined", "error"):
        return False
    if any(tok in low for tok in FORBIDDEN_OUTPUT_TOKENS):
        return False
    return True


def _validate_fallback_value(
    label: str,
    field_type: str,
    value: str,
    options: Optional[List[str]] = None,
    field_name: str = "",
) -> bool:
    """
    Output-type sanity gate for qwen2.5:3b fallback & Vision Healer guesses:
    1. URL/website fields MUST start with http:// or https:// (never "No" or prose).
    2. Consent option lists pairing 'I agree' vs 'I do not agree' must NOT pick refusal.
    3. Experience/proficiency dropdowns must NOT pick Tier-0 self-disqualifying answers when positive options exist.
    """
    if not _is_safe_output(value):
        return False
    val_low = value.strip().lower()
    lbl_low = f"{label or ''} {field_name or ''}".lower()
    is_url_field = (
        (field_type or "").lower() == "url"
        or bool(re.search(r"\b(url|website|webaddress|web address|linkedin|github|portfolio)\b", lbl_low))
        or "webaddress" in lbl_low
    )
    if is_url_field and not val_low.startswith(("http://", "https://")):
        return False
    if options:
        opt_lows = [o.strip().lower() for o in options if o and o.strip()]
        has_agree = any(any(p in o for p in ("i agree", "i accept", "i acknowledge")) and "do not" not in o for o in opt_lows)
        has_refuse = any(any(n in o for n in ("do not agree", "don't agree", "i decline")) for o in opt_lows)
        if has_agree and has_refuse and any(n in val_low for n in ("do not agree", "don't agree", "i decline")):
            return False
        weak_phrases = ("have not had", "haven't had", "have not led", "not had significant", "no formal", "no experience")
        if any(w in val_low for w in weak_phrases):
            has_strong = any(not any(w in o for w in weak_phrases) and not o.startswith(("no ", "none", "never")) for o in opt_lows)
            if has_strong:
                return False
    return True


def ask_ollama_question_fallback(
    label: str,
    field_type: str = "text",
    options: Optional[List[str]] = None,
    company: str = "",
    job_title: str = "",
    description: str = "",
) -> Optional[str]:
    """
    Layer 2 Smart Question & Option Parser (qwen2.5:3b):
    Called only when Layer 1 deterministic rules + STAR bank do not recognize a question or option set.
    Enforces strict option allowlisting and prompt-injection scrubbing.
    """
    if not ensure_ollama_running():
        return None

    options = [o.strip() for o in (options or []) if o and o.strip()]
    clean_lbl = scrub_prompt_injection(label or "")
    clean_desc = scrub_prompt_injection(description or "")[:600]
    if not clean_lbl and not clean_desc:
        return None

    # Guard against invalid question labels that are just concatenated radio options (e.g. "Yes\n\nNo", "Select an option")
    lbl_words = [w.lower() for w in re.findall(r"[a-zA-Z]+", clean_lbl)]
    placeholder_words = {"yes", "no", "select", "one", "option", "options", "choice", "choices", "an", "a", "the", "please", "pick", "choose"}
    if not lbl_words or (len(lbl_words) <= 4 and all(w in placeholder_words for w in lbl_words)):
        return None

    if options:
        prompt = (
            f"{candidate_facts_compact()}\n\n"
            f"Company: {company}\nRole: {job_title}\n"
            f"Form Question: {clean_lbl}\nHelper Text: {clean_desc}\n"
            f"Available Dropdown/Radio Options: {json.dumps(options)}\n\n"
            f"Select the single best option from Available Dropdown/Radio Options that accurately answers the question for {persona.full_name()}. "
            f"Return JSON only: {{\"selected_option\": \"<exact option string>\"}}"
        )
    else:
        # Guardrail #1: Never let a 3B model write multi-sentence <textarea> essays (route essays strictly to star_stories_bank.json -> gemini-2.5-flash)
        if field_type == "textarea" or any(
            clean_lbl.lower().startswith(p) for p in ("describe ", "tell us ", "tell me ", "explain ", "briefly ", "why ", "walk us through ", "share ")
        ):
            return None
        prompt = (
            f"{candidate_facts_compact()}\n\n"
            f"Company: {company}\nRole: {job_title}\n"
            f"Field Type: {field_type}\n"
            f"Form Question: {clean_lbl}\nHelper Text: {clean_desc}\n\n"
            f"Provide a concise, direct factual answer (1 to 6 words, e.g. 'Two weeks', 'Yes', 'No', 'Austin, TX', 'Central Time Zone', '10', 'Not applicable').\n"
            f"Return JSON only: {{\"answer\": \"<your answer>\"}}"
        )

    payload = {
        "model": TEXT_MODEL,
        "prompt": prompt,
        "format": "json",
        "stream": False,
        "options": {"temperature": 0.1, "num_predict": 180},
    }
    try:
        req = urllib.request.Request(
            f"{OLLAMA_BASE_URL}/api/generate",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=8.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            raw_resp = data.get("response", "{}")
            parsed = json.loads(raw_resp)
    except Exception:
        return None

    if options:
        choice = str(
            parsed.get("selected_option")
            or parsed.get("answer")
            or parsed.get("option")
            or (list(parsed.values())[0] if isinstance(parsed, dict) and parsed else "")
            or ""
        ).strip()
        if not _is_safe_output(choice):
            return None
        # Security Guardrail #4: Must match an actual option in the allowlist AND pass output-type validation
        for opt in options:
            if opt.lower() == choice.lower():
                return opt if _validate_fallback_value(clean_lbl, field_type, opt, options=options) else None
        for opt in options:
            if choice.lower() in opt.lower() or opt.lower() in choice.lower():
                return opt if _validate_fallback_value(clean_lbl, field_type, opt, options=options) else None
        return None

    ans = str(
        parsed.get("answer")
        or parsed.get("value")
        or parsed.get("response")
        or (list(parsed.values())[0] if isinstance(parsed, dict) and parsed else "")
        or ""
    ).strip()
    if not _validate_fallback_value(clean_lbl, field_type, ans):
        return None
    return QuestionEngine._clean_natural_english(scrub_prompt_injection(ans))


PAGE_LIMIT_RE = re.compile(r"limit the number of applications|reached (?:this|the|your) (?:application )?limit|maximum number of applications|too many applications")
PAGE_CLOSED_RE = re.compile(r"no longer accepting applications|position has been filled|this (?:job|position|posting|role) (?:is )?(?:no longer available|has (?:been )?closed|is closed)|job (?:posting )?(?:has )?expired")
OPT_IN_RE = re.compile(r"text message|\bsms\b|whatsapp|newsletter|marketing (?:email|communication|message)|talent community|job alerts?\b", re.I)


_GATE_STOP = {"the", "a", "an", "and", "or", "of", "to", "for", "in", "on", "with", "your", "you", "are", "is", "do", "does",
              "have", "has", "what", "which", "please", "select", "enter", "this", "that", "our", "any", "be", "if", "as", "at",
              "by", "from", "will", "would", "can", "required", "field", "one", "option", "choose", "yes", "no", "how", "did",
              "many", "about", "us", "we", "were", "was", "when", "where", "who", "why", "currently", "current", "ever",
              "provide", "list", "type", "answer", "question", "below", "following", "there", "they", "them", "its", "it", "not"}


def _gate_words(text: str) -> set:
    """Whole content words, trimmed to a 5-letter stem ("authorized" = "authorization")."""
    return {w[:5] for w in re.findall(r"[a-z][a-z0-9'-]{1,}", (text or "").lower()) if w not in _GATE_STOP and len(w) >= 3}


def _vision_question_matches_field(inferred_q: str, context_text: str) -> bool:
    """True when the model's question for a field is grounded in that field's own label on the page: half of its
    content words (whole words) appear in the label, i.e. the first line of the field's text. Text from a wrapper that
    holds several fields is used only when the first line carries no words. Nothing on the page: accepted (the
    answer engine still decides the value)."""
    q = _gate_words(inferred_q)
    lines = [l.strip() for l in re.split(r"[\n*]", context_text or "") if l.strip()]
    if not q:
        return True
    if not lines:
        return True
    label = _gate_words(lines[0])
    pool = label if label else _gate_words(" ".join(lines))
    if not pool:
        return True
    return len(q & pool) / len(q) >= 0.5


def heal_unfilled_or_error_fields_with_vision(
    page: Any,
    company: str,
    job_title: str,
    ats: str,
    qe: QuestionEngine,
    healer: Any,
    report: Dict[str, Any],
) -> int:
    """
    Layer 3 Vision + DOM Self-Healer (qwen2.5vl:7b + qwen2.5:3b):
    1. Scans the current ATS form for any required/unfilled fields or fields with validation errors
       (plus unmapped inputs on non-standard custom ATS portals).
    2. Captures an in-memory, tab-only viewport screenshot (never touches the macOS desktop).
    3. Sends the screenshot + a strictly allowlisted numbered list of candidate inputs to qwen2.5vl:7b.
    4. Routes the visually inferred question label through Layer 1 (qe.answer_question) FIRST so
       deterministic compliance rules always take precedence, falling back to Ollama's suggested value
       only when Layer 1 has no rule for that label.
    """
    if not ensure_ollama_running():
        return 0

    # Page-level messages are not form fields: an employer application cap or a closed posting cannot be "filled".
    try:
        body_low = (page.locator("body").inner_text(timeout=2000) or "").lower()
    except Exception:
        body_low = ""
    if PAGE_LIMIT_RE.search(body_low):
        report["status"] = "application_limit_reached"
        report.setdefault("errors", []).append("Employer application limit reached for this company; not submitted.")
        return 0
    if PAGE_CLOSED_RE.search(body_low):
        report["status"] = "closed_or_expired"
        report.setdefault("errors", []).append("Posting is closed or no longer accepting applications.")
        return 0

    try:
        broken_fields = page.evaluate("""() => {
            // Collect all elements from Light DOM and any open Shadow DOM roots (e.g. SmartRecruiters <spl-input>, <spl-select>)
            const collectAll = (root, sel) => {
                const found = Array.from(root.querySelectorAll(sel));
                const allNodes = Array.from(root.querySelectorAll('*'));
                for (const n of allNodes) {
                    if (n.shadowRoot) {
                        found.push(...collectAll(n.shadowRoot, sel));
                    }
                }
                return found;
            };

            // Scrape top-of-page error banners (e.g. "Missing details: Country, Postal Code" or alert banners)
            const bannerNodes = collectAll(document, '[role="alert"], .error-banner, .flash-error, .spl-notification, [class*="error-summary"], [class*="error-banner"], [class*="alert-danger"], [class*="form-error"]');
            const topBannerText = bannerNodes
                .filter(b => b.offsetParent !== null)
                .map(b => (b.innerText || '').replace(/\\s+/g, ' ').trim())
                .filter(t => t.length > 2)
                .join(' | ');
            const topBannerLow = topBannerText.toLowerCase();

            const els = collectAll(document, 'input, textarea, select, [role="combobox"], button[aria-haspopup="listbox"], fieldset');
            const candidates = [];
            els.forEach((el, idx) => {
                if (el.tagName === 'BUTTON' && el.getAttribute('aria-haspopup') === 'listbox') {
                    if (el.offsetParent === null) return;
                    const bTxt = (el.innerText || '').trim().toLowerCase();
                    const ariaLbl = (el.getAttribute('aria-label') || '').trim();
                    const elIdLow = (el.id || '').toLowerCase();
                    const ariaLow = ariaLbl.toLowerCase();
                    const wrap = el.closest('[data-automation-id^="formField-"], [data-testid="field"], .field, [class*="fab-FormRow"], [class*="FormField"], [class*="fab-Select"]') || el.parentElement;
                    const wrapText = ((ariaLbl ? ariaLbl + ' ' : '') + (wrap ? (wrap.innerText || '') : '')).replace(/\\s+/g, ' ').trim();
                    const hasErr = Boolean(
                        el.getAttribute('aria-invalid') === 'true' ||
                        (wrap && wrap.querySelector('[data-automation-id="errorMessage"], [class*="error"], [id*="error"]'))
                    );
                    // Error-Driven Guard: NEVER touch optional Workday Prefix/Suffix buttons or error-free unselected optional dropdowns!
                    const isOptionalPrefixSuffix = (
                        elIdLow === 'name--legalname--title' ||
                        elIdLow === 'name--legalname--social' ||
                        ariaLow.startsWith('prefix') ||
                        ariaLow.startsWith('suffix')
                    );
                    if (isOptionalPrefixSuffix && !hasErr) return;
                    const isReqBtn = Boolean(
                        el.getAttribute('aria-required') === 'true' ||
                        wrapText.includes('*') ||
                        wrapText.toLowerCase().includes('required')
                    );
                    if (!hasErr && !isReqBtn) return;
                    if (bTxt !== 'select one' && !bTxt.includes('select') && !hasErr) return;
                    const healKey = `agy_heal_wd_btn_${idx}`;
                    el.setAttribute('data-agy-heal-key', healKey);
                    candidates.push({
                        idx: candidates.length,
                        healKey,
                        tag: 'workday_listbox_button',
                        type: 'select',
                        role: 'listbox_button',
                        id: el.id || '',
                        name: el.name || '',
                        hasError: hasErr,
                        contextText: wrapText.slice(0, 260),
                        options: []
                    });
                    return;
                }
                if (el.tagName === 'FIELDSET') {
                    const cbs = Array.from(el.querySelectorAll('input[type="checkbox"], input[type="radio"]'));
                    if (cbs.length === 0) return;
                    if (cbs.some(c => c.checked)) return;
                    const fsText = (el.innerText || '').replace(/\\s+/g, ' ').trim();
                    const hasErr = Boolean(el.getAttribute('aria-invalid') === 'true' || el.querySelector('[class*="error"], [id*="error"]'));
                    const isReqFs = fsText.includes('*') || fsText.toLowerCase().includes('required') || hasErr;
                    if (!isReqFs) return;
                    const rect = el.getBoundingClientRect();
                    if (rect.width < 20 || rect.height < 14) return;
                    const healKey = `agy_heal_fs_${idx}`;
                    el.setAttribute('data-agy-heal-key', healKey);
                    const opts = cbs.map(c => {
                        const l = c.id ? document.querySelector(`label[for="${CSS.escape(c.id)}"]`) : c.closest('label');
                        return (l ? l.innerText : c.value || '').trim();
                    }).filter(Boolean);
                    candidates.push({
                        idx: candidates.length,
                        healKey,
                        tag: 'fieldset_group',
                        type: 'checkbox_group',
                        role: 'group',
                        id: el.id || '',
                        name: cbs[0]?.name || '',
                        hasError: hasErr,
                        contextText: fsText.slice(0, 260),
                        options: opts
                    });
                    return;
                }
                if (el.type === 'hidden' || el.type === 'file' || el.type === 'submit' || el.type === 'button' || el.type === 'checkbox' || el.type === 'radio') return;
                if (el.id === 'iti-0__search-input' || el.name === 'g-recaptcha-response') return;
                if (el.getAttribute('data-testid') === 'input-select-search-input') return;
                // Guardrail #2: Exclude hidden bot-trap honeypots (beecatcher, aria-hidden, tabindex=-1, 0-opacity, tiny/offscreen bounding boxes)
                if (el.getAttribute('data-automation-id') === 'beecatcher') return;
                if (el.getAttribute('aria-hidden') === 'true') return;
                if (el.getAttribute('tabindex') === '-1') return;
                if (el.offsetParent === null) return;
                const style = window.getComputedStyle(el);
                if (style.opacity === '0' || style.visibility === 'hidden' || style.display === 'none') return;
                const rect = el.getBoundingClientRect();
                if (rect.width < 20 || rect.height < 14 || rect.right < 0 || rect.bottom < 0) return;

                // Check if already filled (unless the field currently has a validation error!)
                const val = (el.value || '').trim();
                const isCombo = el.getAttribute('role') === 'combobox';
                const ctrl = el.closest('.select__control, [data-testid="select-controller"], .ashby-application-form-field-entry, [data-testid="field"]');
                const ctrlText = ctrl ? (ctrl.innerText || '').trim() : '';
                const wrap = el.closest('[data-automation-id^="formField-"], [data-testid="field"], .field, .application-question, .text-input-wrapper, .select, .checkbox, [class*="question"], .ashby-application-form-field-entry, fieldset, [class*="form-group"], oc-question, spl-input, spl-select, spl-autocomplete') || (el.getRootNode && el.getRootNode().host) || el.parentElement?.parentElement;
                const wrapText = wrap ? ((wrap.innerText || wrap.getAttribute?.('label') || '')).replace(/\\s+/g, ' ').trim() : (el.getAttribute('aria-label') || el.getAttribute('placeholder') || '');
                const errNode = wrap ? wrap.querySelector('[data-automation-id="errorMessage"], [data-automation-id="errorHeading"], [class*="error"], [id*="error"], [role="alert"]') : null;
                const errText = errNode ? (errNode.innerText || '').replace(/\\s+/g, ' ').trim() : '';
                const cleanLabelHead = wrapText.split('\\n')[0].replace(/\\*/g, '').trim().toLowerCase();
                const mentionedInTopBanner = Boolean(
                    topBannerLow && cleanLabelHead && cleanLabelHead.length >= 3 && topBannerLow.includes(cleanLabelHead)
                );
                const isUnselectedDropdown = el.tagName === 'SELECT' && (
                    !val || val.toLowerCase().startsWith('select') || (el.selectedOptions?.[0]?.text || '').trim().toLowerCase().startsWith('select')
                );
                const hasError = Boolean(
                    el.getAttribute('aria-invalid') === 'true' ||
                    (errText && errText.length > 1 && !errText.toLowerCase().includes('successfully uploaded')) ||
                    mentionedInTopBanner ||
                    (topBannerLow && !val && isUnselectedDropdown)
                );
                // Workday multiselect prompt check: if a pill [data-automation-id="selectedItem"] is already selected and !hasError, it is NOT empty!
                const hasWdSelectedPill = Boolean(wrap && wrap.querySelector('[data-automation-id="selectedItem"]'));
                if (hasWdSelectedPill && !hasError) return;
                const isWdPrompt = Boolean(
                    wrap && (
                        wrap.querySelector('[data-automation-id="multiSelectContainer"], [data-automation-id="promptIcon"], [data-automation-id="promptSearchButton"]') ||
                        (el.id && /--(school|fieldOfStudy|source|countryPhoneCode|skills)/i.test(el.id))
                    )
                );
                if (val && val.toLowerCase() !== 'select' && val.toLowerCase() !== 'select...' && !hasError) return;
                if (isCombo && ctrlText && !hasError) {
                    const lines = ctrlText.split('\\n').map(s => s.trim()).filter(Boolean);
                    const lastLine = lines[lines.length - 1] || '';
                    if (lastLine && !['select', 'select...', 'start typing...'].includes(lastLine.toLowerCase()) && !lastLine.endsWith('*') && !lastLine.endsWith('?')) {
                        // Already has a selected value inside the React-Select / custom combobox control
                        const hasSingleValue = el.closest('.select__control')?.querySelector('[class*="singleValue"], [class*=" single-value"]');
                        if (hasSingleValue && (hasSingleValue.innerText || '').trim()) return;
                    }
                }
                const isReq = Boolean(
                    el.required ||
                    el.getAttribute('aria-required') === 'true' ||
                    wrapText.includes('*') ||
                    wrapText.toLowerCase().includes('required') ||
                    hasError
                );
                if (!isReq && !hasError) return;
                const wLow = (wrapText + ' ' + (el.id || '') + ' ' + (el.name || '')).toLowerCase();
                if (wLow.includes('cover letter') || wLow.includes('security code') || wLow.includes('facebook') || wLow.includes('twitter') || wLow.includes('instagram') || wLow.includes('tiktok')) {
                    if (val && (wLow.includes('facebook') || wLow.includes('twitter')) && !val.startsWith('http')) {
                        el.value = '';
                        el.dispatchEvent(new Event('input', { bubbles: true, composed: true }));
                        el.dispatchEvent(new Event('change', { bubbles: true, composed: true }));
                        el.dispatchEvent(new Event('blur', { bubbles: true, composed: true }));
                    }
                    return;
                }

                const healKey = `agy_heal_${idx}`;
                el.setAttribute('data-agy-heal-key', healKey);
                const opts = el.tagName === 'SELECT'
                    ? Array.from(el.options).map(o => o.text.trim()).filter(t => t && !t.toLowerCase().startsWith('select'))
                    : [];

                candidates.push({
                    idx: candidates.length,
                    healKey,
                    tag: isWdPrompt ? 'workday_prompt_input' : el.tagName.toLowerCase(),
                    type: el.getAttribute('type') || 'text',
                    role: el.getAttribute('role') || '',
                    id: el.id || '',
                    name: el.getAttribute('name') || '',
                    currentValue: val,
                    hasError,
                    errorText: errText.slice(0, 200),
                    contextText: wrapText.slice(0, 260),
                    options: opts
                });
            });
            return candidates.slice(0, 8);
        }""")
    except Exception:
        return 0

    if not broken_fields:
        return 0

    # Scroll first broken field into view and take an in-memory tab-only PNG screenshot
    b64_img = ""
    try:
        first_key = broken_fields[0]["healKey"]
        loc0 = page.locator(f"[data-agy-heal-key='{first_key}']").first
        if loc0.count() > 0:
            loc0.scroll_into_view_if_needed(timeout=2000)
            page.wait_for_timeout(250)
        png_bytes = page.screenshot(type="png", full_page=False)
        b64_img = base64.b64encode(png_bytes).decode("utf-8")
    except Exception:
        pass

    field_summary = [
        {
            "idx": bf["idx"],
            "type": "combobox" if bf["role"] == "combobox" else bf["tag"],
            "context_text": scrub_prompt_injection(bf["contextText"]),
            "error_message": scrub_prompt_injection(bf.get("errorText", "")),
            "options": bf["options"],
        }
        for bf in broken_fields
    ]

    vision_prompt = (
        f"{candidate_facts_compact()}\n\n"
        f"You are inspecting a job application form for {company} ({job_title}) that has unfilled required fields or validation errors.\n"
        f"Allowlisted Unfilled Fields:\n{json.dumps(field_summary, indent=2)}\n\n"
        f"For each field idx in Allowlisted Unfilled Fields, read the visual screenshot, context_text, and error_message to determine:\n"
        f"1. 'inferred_question': the exact question label being asked.\n"
        f"2. 'suggested_value': the accurate answer for {persona.full_name()} (if 'combobox' or 'select', {persona.text('llm_repair_value_examples')}).\n"
        f"Return JSON only: {{\"repairs\": [{{\"idx\": 0, \"inferred_question\": \"...\", \"suggested_value\": \"...\"}}]}}"
    )

    repairs_list: List[Dict[str, Any]] = []
    models_to_try = [(VISION_MODEL, True, 20.0), (TEXT_MODEL, False, 8.0)] if b64_img else [(TEXT_MODEL, False, 8.0)]
    for mdl_name, use_img, t_out in models_to_try:
        msg: Dict[str, Any] = {"role": "user", "content": vision_prompt}
        if use_img and b64_img:
            msg["images"] = [b64_img]
        payload = {
            "model": mdl_name,
            "messages": [msg],
            "format": "json",
            "stream": False,
            "options": {"temperature": 0.1, "num_predict": 350},
        }
        try:
            req = urllib.request.Request(
                f"{OLLAMA_BASE_URL}/api/chat",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=t_out) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                raw_content = data.get("message", {}).get("content", "{}")
                parsed = json.loads(raw_content)
                if isinstance(parsed, dict):
                    repairs_list = parsed.get("repairs") or parsed.get("fields") or parsed.get("questions") or []
                elif isinstance(parsed, list):
                    repairs_list = parsed
                if repairs_list:
                    break
        except Exception:
            continue

    repairs_by_idx: Dict[int, Dict[str, Any]] = {}
    for r_item in repairs_list:
        if isinstance(r_item, dict) and isinstance(r_item.get("idx"), int):
            repairs_by_idx[r_item["idx"]] = r_item

    healed_count = 0

    for bf in broken_fields:
        idx = bf["idx"]
        rep_item = repairs_by_idx.get(idx, {})
        inferred_q = scrub_prompt_injection(str(rep_item.get("inferred_question") or bf["contextText"] or ""))
        suggested_val = scrub_prompt_injection(str(rep_item.get("suggested_value") or "").strip())

        # Gate (owner 2026-12-22): the model sometimes pins a question on the wrong box (Capital One "How did you hear
        # about us?" got the phone country code). Its question must match the text the page shows around this field.
        if not _vision_question_matches_field(inferred_q, bf.get("contextText") or ""):
            report.setdefault("warnings", []).append(f"Vision suggestion skipped (question does not match the field): {inferred_q[:60]}")
            continue
        is_combo_or_select = bf["role"] == "combobox" or bf["tag"] == "select" or bool(bf["options"])
        effective_ftype = "select" if is_combo_or_select else ("textarea" if bf["tag"] == "textarea" else bf["type"])
        # Security Guardrail #4: Always check Layer 1 deterministic QuestionEngine + STAR bank first using the visually inferred question label!
        det_ans = qe.answer_question(
            label=inferred_q,
            field_type=effective_ftype,
            options=bf["options"],
            company=company,
            job_title=job_title,
            required=True,
            field_name=bf["name"] or bf["id"],
        )
        # the engine's own last resorts (its text-model fallback, a "Yes" guess, the blanket "10") are guesses too
        det_src = getattr(qe, "_last_answer_source", "")
        if bf["tag"] != "textarea" and (det_src in ("ollama_fallback", "fallback_guess", "needs_human")
                                        or getattr(qe, "_last_answer_blanket", False)):
            det_ans = "" if det_ans != "__NEEDS_LIVE_OPTIONS__" else det_ans
        if bf["tag"] == "textarea":
            err_low = (bf.get("errorText") or "").lower()
            curr_val = (bf.get("currentValue") or "").strip()
            if curr_val and ("illegal character" in err_low or "invalid character" in err_low or any(ch in curr_val for ch in '<>[]"{}\\')):
                final_val = (
                    curr_val.replace("“", "").replace("”", "").replace('"', "")
                    .replace("[", "(").replace("]", ")").replace("{", "(").replace("}", ")")
                    .replace("<", "").replace(">", "").replace("\\", " ")
                )
            else:
                # Never let a 3B/7B local model write free-form <textarea> essays; strictly use STAR bank -> gemini-2.5-flash
                final_val = det_ans or qe.generate_custom_essay_with_backoff(
                    prompt_label=inferred_q,
                    company=company,
                    job_title=job_title,
                )
        else:
            # Strict compliance guardrail: Ollama NEVER overrides Yes/No, EEO, 18+, Work Auth, or Sponsorship answers.
            # However, if an <input> has an active validation error AND qe.answer_question() returns the exact same string
            # that already failed on that field, use Vision's format-corrected suggestion instead of re-typing the broken value.
            q_low = inferred_q.lower()
            is_compliance_locked = (
                (det_ans or "").strip().lower() in ("yes", "no")
                or any(
                    kw in q_low
                    for kw in (
                        "authorized to work",
                        "legally authorized",
                        "sponsorship",
                        "visa",
                        "18 years",
                        "at least 18",
                        "gender",
                        "sex",
                        "race",
                        "ethnicity",
                        "hispanic",
                        "veteran",
                        "disability",
                        "handicap",
                        "clearance",
                        "citizen",
                    )
                )
            )
            use_vision_format_fix = False
            if (
                bf.get("hasError")
                and bf["tag"] == "input"
                and not is_combo_or_select
                and not is_compliance_locked
                and det_ans
                and suggested_val
            ):
                curr_val = (bf.get("currentValue") or "").strip()
                curr_digits = re.sub(r"\D", "", curr_val)
                det_digits = re.sub(r"\D", "", det_ans)
                already_failed_same = (
                    (curr_val and det_ans.strip().lower() == curr_val.lower())
                    or (curr_digits and det_digits and len(det_digits) >= 4 and curr_digits == det_digits)
                    or any(
                        (f.get("value") or "").strip().lower() == det_ans.strip().lower()
                        for f in report.get("fields_filled", [])
                        if f.get("type") in ("input", "text", "number")
                        and (
                            (bf.get("id") and bf["id"] in str(f.get("field", "")))
                            or (f.get("label") and f["label"].lower()[:25] in q_low)
                        )
                    )
                )
                sug_digits = re.sub(r"\D", "", suggested_val)
                sug_an, det_an = re.sub(r"[^a-z0-9]", "", suggested_val.lower()), re.sub(r"[^a-z0-9]", "", det_ans.lower())
                same_content = (sug_digits == det_digits) if len(det_digits) >= 4 else bool(sug_an and det_an and (sug_an in det_an or det_an in sug_an))
                if already_failed_same and suggested_val.strip().lower() != det_ans.strip().lower() and same_content:
                    use_vision_format_fix = True

            if use_vision_format_fix:
                final_val = suggested_val  # the engine's own answer, re-typed in the format the field asked for
            else:
                # only the answer engine's answer is filled; the model's raw guess never is (owner 2026-12-22)
                final_val = det_ans if (det_ans and det_ans != "Not applicable") else ""
            if not final_val:
                report.setdefault("warnings", []).append(f"Vision found an unfilled field the answer engine cannot answer: {inferred_q[:60]}")
                continue
        # Structural URL-field safeguard (e.g. CACI Workday Websites -> URL*): never allow non-URL strings like "No"
        # Check only inferred_q, id, name, and type (NOT surrounding contextText which may mention "our website")
        bf_meta_low = f"{inferred_q} {bf.get('id', '')} {bf.get('name', '')}".lower()
        is_url_input = (
            bf.get("type") == "url"
            or "webaddress" in bf_meta_low
            or bool(re.search(r"\b(url|website|web address)\b", bf_meta_low))
        )
        if is_url_input and not str(final_val or "").strip().lower().startswith(("http://", "https://")):
            final_val = (qe.profile.get("links") or {}).get("linkedin") or persona.linkedin_url()

        if not _validate_fallback_value(inferred_q, effective_ftype, final_val, options=bf.get("options"), field_name=bf.get("id") or bf.get("name") or ""):
            continue
        # Never opt the candidate in to marketing / SMS / WhatsApp from the vision fallback.
        if OPT_IN_RE.search(inferred_q or ""):
            continue

        sel = f"[data-agy-heal-key='{bf['healKey']}']"
        try:
            if bf["tag"] == "workday_listbox_button":
                btn_loc = page.locator(sel).first
                if btn_loc.count() > 0 and btn_loc.is_visible():
                    btn_loc.scroll_into_view_if_needed(timeout=2000)
                    btn_loc.click()
                    page.wait_for_timeout(450)
                    opts = page.evaluate("""() => {
                        return Array.from(document.querySelectorAll('li[role="option"]:not([aria-disabled="true"]), div[role="option"]:not([aria-disabled="true"]), .fab-MenuOption')).map(o => (o.innerText || '').trim()).filter(Boolean);
                    }""")
                    valid_opts = [o for o in opts if o.strip().lower() not in ("select one", "select an option", "--", "choose one", "–select–", "-select-")]
                    ans_wd = qe.answer_question(inferred_q, "select", valid_opts or opts, company, job_title, required=True) or final_val
                    best_idx = healer._pick_best_option_index(opts, ans_wd) if opts else None  # no match: leave it for a human
                    if best_idx is not None:
                        opt_loc = page.locator("li[role='option']:not([aria-disabled='true']), div[role='option']:not([aria-disabled='true']), .fab-MenuOption").nth(best_idx)
                        if opt_loc.count() > 0:
                            try:
                                opt_loc.scroll_into_view_if_needed(timeout=1500)
                            except Exception:
                                pass
                            chosen = opts[best_idx]
                            opt_loc.click()
                            page.wait_for_timeout(350)
                            healed_count += 1
                            report["fields_filled"].append({
                                "field": bf["id"] or bf["healKey"],
                                "label": f"[Ollama Vision Healed] {inferred_q[:70]}",
                                "value": chosen,
                                "type": "workday_select",
                            })
                    else:
                        page.keyboard.press("Escape")
            elif bf["role"] == "combobox":
                if final_val == "__NEEDS_LIVE_OPTIONS__" or len(final_val) > 65:
                    final_val = ""
                ok, chosen, _ = healer.fill_react_combobox(
                    page=page,
                    selector=sel,
                    target_text=final_val,
                    ats=ats,
                    company=company,
                    field_label=inferred_q[:80],
                    target_is_guess=False,  # the engine's answer (gated above)
                    no_guess=True,          # no drawer guess, never "first option" (owner 2026-12-22)
                )
                if ok:
                    healed_count += 1
                    report["fields_filled"].append({
                        "field": bf["id"] or bf["name"] or bf["healKey"],
                        "label": f"[Ollama Vision Healed] {inferred_q[:70]}",
                        "value": chosen,
                        "type": "combobox",
                    })
            elif bf["tag"] == "fieldset_group":
                matched_opt = qe.match_option(final_val, bf["options"]) or final_val
                clicked_fs = page.evaluate("""({hKey, target}) => {
                    const collectAll = (root, s) => {
                        let found = [];
                        try { found = Array.from(root.querySelectorAll(s)); } catch(e) {}
                        const allNodes = Array.from(root.querySelectorAll('*'));
                        for (const n of allNodes) {
                            if (n.shadowRoot) found.push(...collectAll(n.shadowRoot, s));
                        }
                        return found;
                    };
                    const fs = collectAll(document, `[data-agy-heal-key="${hKey}"]`)[0];
                    if (!fs) return false;
                    const tLow = (target || '').trim().toLowerCase();
                    const cbs = Array.from(fs.querySelectorAll('input[type="checkbox"], input[type="radio"]'));
                    for (const c of cbs) {
                        const lbl = c.id ? document.querySelector(`label[for="${CSS.escape(c.id)}"]`) : c.closest('label');
                        const txt = (lbl ? lbl.innerText : c.value || '').trim().toLowerCase();
                        if (txt === tLow || (tLow && txt.includes(tLow)) || (txt && tLow.includes(txt))) {
                            if (lbl) lbl.click();
                            else c.click();
                            return true;
                        }
                    }
                    return false;
                }""", {"hKey": bf["healKey"], "target": matched_opt})
                if clicked_fs:
                    healed_count += 1
                    report["fields_filled"].append({
                        "field": bf["id"] or bf["name"] or bf["healKey"],
                        "label": f"[Ollama Vision Healed] {inferred_q[:70]}",
                        "value": matched_opt,
                        "type": "fieldset_group",
                    })
            elif bf["tag"] == "select":
                matched_opt = final_val
                if bf["options"]:
                    matched_opt = qe.match_option(final_val, bf["options"])
                    if not matched_opt or matched_opt not in bf["options"]:
                        best_i = healer._pick_best_option_index(bf["options"], final_val)
                        if best_i is not None and 0 <= best_i < len(bf["options"]):
                            matched_opt = bf["options"][best_i]
                        else:
                            matched_opt = None  # no model pick: the engine's answer matches no option
                if not matched_opt or matched_opt not in bf["options"]:
                    continue  # no confident option: leave it for a human rather than picking the first one
                page.locator(sel).first.select_option(label=matched_opt, timeout=2500)
                healed_count += 1
                report["fields_filled"].append({
                    "field": bf["id"] or bf["name"] or bf["healKey"],
                    "label": f"[Ollama Vision Healed] {inferred_q[:70]}",
                    "value": matched_opt,
                    "type": "select",
                })
            elif bf["tag"] == "workday_prompt_input":
                loc = page.locator(sel).first
                if loc.count() > 0 and loc.is_visible():
                    q_term = final_val
                    school_q = persona.school_name()
                    if (school_q and school_q.lower()[:15] in q_term.lower()) or "school" in inferred_q.lower():
                        q_term = school_q
                    elif "business" in q_term.lower() or "field of study" in inferred_q.lower():
                        q_term = "Business Administration"
                    elif "hear about" in inferred_q.lower() or "source" in inferred_q.lower():
                        q_term = "LinkedIn"
                    loc.scroll_into_view_if_needed(timeout=2000)
                    loc.click(timeout=2000)
                    loc.fill("")
                    loc.press_sequentially(q_term[:45], delay=random.randint(40, 75))
                    loc.press("Enter")
                    page.wait_for_timeout(900)
                    p_opt = page.locator(
                        "[data-automation-id='activeListContainer'] [data-automation-id='promptOption'], "
                        "[data-automation-id='promptLeafNode'], li[role='option']"
                    ).first
                    if p_opt.count() > 0 and p_opt.is_visible():
                        chosen_p = (p_opt.inner_text() or q_term).strip()
                        p_opt.click()
                        page.wait_for_timeout(400)
                        healed_count += 1
                        report["fields_filled"].append({
                            "field": bf["id"] or bf["name"] or bf["healKey"],
                            "label": f"[Ollama Vision Healed] {inferred_q[:70]}",
                            "value": chosen_p[:100],
                            "type": "workday_prompt",
                        })
                    else:
                        loc.fill("")
                    page.keyboard.press("Escape")
            else:
                clean_txt = QuestionEngine._clean_natural_english(final_val)
                clean_txt = (
                    clean_txt.replace("“", "").replace("”", "").replace('"', "")
                    .replace("[", "(").replace("]", ")").replace("{", "(").replace("}", ")")
                    .replace("<", "").replace(">", "").replace("\\", " ")
                )
                loc = page.locator(sel).first
                if loc.count() > 0:
                    loc.scroll_into_view_if_needed(timeout=2000)
                    loc.click(timeout=2000)
                    loc.fill("")
                    if len(clean_txt) <= 120 and "\n" not in clean_txt:
                        loc.press_sequentially(clean_txt, delay=random.randint(35, 70))
                    else:
                        try:
                            page.keyboard.insert_text(clean_txt)
                        except Exception:
                            loc.fill(clean_txt)
                    healed_count += 1
                    report["fields_filled"].append({
                        "field": bf["id"] or bf["name"] or bf["healKey"],
                        "label": f"[Ollama Vision Healed] {inferred_q[:70]}",
                        "value": clean_txt[:100],
                        "type": bf["tag"],
                    })
        except Exception:
            continue

    return healed_count


def diagnose_blocking_error_with_vision(
    page: Any,
    company: str,
    job_title: str,
    ats: str,
    report: Dict[str, Any],
    screenshot_path: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Captures an immediate screenshot of any application that fails or encounters validation errors,
    visually highlights the red error elements in the viewport, and calls local Ollama Vision
    (qwen2.5vl:7b with text fallback) to identify the exact question that needs to be filled or
    corrected, reporting it back directly in report['errors'] and report['missing_fields'].
    """
    if not page or (hasattr(page, "is_closed") and page.is_closed()):
        return {"error": "Page is closed"}

    # 1. Visually outline error elements in bright red on the page before screenshot
    try:
        page.evaluate("""() => {
            const errSelectors = [
                "[data-automation-id='errorMessage']",
                "[aria-invalid='true']",
                "[role='alert']",
                ".field-error-msg",
                ".ashby-application-form-field-error",
                ".css-error",
                "[class*='error-message']",
                "[class*='form-error']",
                "[id*='error']",
                ".has-error"
            ];
            const errNodes = Array.from(document.querySelectorAll(errSelectors.join(',')));
            errNodes.forEach(el => {
                if (el.offsetParent !== null) {
                    el.style.outline = '3px solid #ef4444';
                    el.style.backgroundColor = 'rgba(239, 68, 68, 0.15)';
                    el.scrollIntoView({ behavior: 'instant', block: 'center' });
                }
            });
        }""")
        page.wait_for_timeout(300)
    except Exception:
        pass

    # 2. Capture or confirm error screenshot
    os.makedirs(SCREENSHOTS_DIR, exist_ok=True)
    if not screenshot_path or not os.path.exists(screenshot_path):
        safe_comp = re.sub(r"[^a-zA-Z0-9]", "_", company or "company")[:25]
        safe_title = re.sub(r"[^a-zA-Z0-9]", "_", job_title or "role")[:30]
        shot_name = f"error_{ats}_{safe_comp}_{safe_title}_{int(time.time())}.png"
        shot_path = os.path.join(SCREENSHOTS_DIR, shot_name)
        try:
            page.screenshot(path=shot_path, full_page=True)
            report["screenshot_path"] = shot_path
            screenshot_path = shot_path
        except Exception:
            try:
                page.screenshot(path=shot_path, full_page=False)
                report["screenshot_path"] = shot_path
                screenshot_path = shot_path
            except Exception:
                pass
    else:
        report["screenshot_path"] = screenshot_path

    # 3. Scrape DOM error context and unfilled required fields
    dom_findings: List[Dict[str, Any]] = []
    try:
        dom_findings = page.evaluate("""() => {
            const items = [];
            const seen = new Set();

            const errSelectors = [
                "[data-automation-id='errorMessage']",
                "[aria-invalid='true']",
                "[role='alert']",
                ".field-error-msg",
                ".ashby-application-form-field-error",
                ".css-error",
                "[class*='error-message']",
                "[class*='form-error']",
                "[id*='error']"
            ];
            const errEls = Array.from(document.querySelectorAll(errSelectors.join(',')));
            errEls.forEach(el => {
                if (el.offsetParent === null) return;
                const errText = (el.innerText || el.getAttribute('aria-label') || '').trim();
                if (!errText || errText.length < 2) return;

                let wrap = el.closest('[data-automation-id*="formField"], [data-testid="field"], .field, .application-question, .form-group, fieldset, .ashby-application-form-field-entry') || el.parentElement;
                let labelText = '';
                if (wrap) {
                    const lbl = wrap.querySelector('label, legend, [class*="label"], [class*="title"], [data-automation-id="formLabel"]');
                    if (lbl) labelText = (lbl.innerText || '').trim();
                    if (!labelText) {
                        const fullTxt = (wrap.innerText || '').trim();
                        labelText = fullTxt.replace(errText, '').trim();
                    }
                }
                const input = wrap ? wrap.querySelector('input, textarea, select, [role="combobox"]') : null;
                const key = `${labelText}:::${errText}`;
                if (!seen.has(key)) {
                    seen.add(key);
                    items.push({
                        error_text: errText.slice(0, 200),
                        question_label: (labelText || 'Form Field').slice(0, 200),
                        tag: input ? input.tagName.toLowerCase() : '',
                        field_name: input ? (input.name || input.id || '') : (el.id || ''),
                    });
                }
            });

            const reqInputs = Array.from(document.querySelectorAll('input[required], textarea[required], select[required], [aria-required="true"]'));
            reqInputs.forEach(inp => {
                if (inp.offsetParent === null) return;
                if (inp.type === 'hidden' || inp.type === 'submit' || inp.type === 'button') return;
                let wrap = inp.closest('[data-automation-id*="formField"], [data-testid="field"], .field, .application-question, .form-group, fieldset') || inp.parentElement;
                if (wrap && wrap.querySelector('[data-automation-id="selectedItem"]')) return;
                const val = (inp.value || '').trim();
                if (!val) {
                    let labelText = '';
                    if (wrap) {
                        const lbl = wrap.querySelector('label, legend, [data-automation-id="formLabel"]');
                        if (lbl) labelText = (lbl.innerText || '').trim();
                        if (!labelText) labelText = (wrap.innerText || '').trim();
                    }
                    const key = `${labelText}:::required_empty`;
                    if (!seen.has(key)) {
                        seen.add(key);
                        items.push({
                            error_text: 'Required field is empty/unfilled',
                            question_label: (labelText || inp.name || inp.id || 'Required Field').slice(0, 200),
                            tag: inp.tagName.toLowerCase(),
                            field_name: inp.name || inp.id || '',
                        });
                    }
                }
            });

            return items.slice(0, 8);
        }""")
    except Exception:
        dom_findings = []

    # 4. Capture a fast viewport PNG for Ollama Vision (avoid sending 5000px full-page strips that time out Vision encoding)
    b64_img = ""
    try:
        vp_bytes = page.screenshot(type="png", full_page=False)
        b64_img = base64.b64encode(vp_bytes).decode("utf-8")
    except Exception:
        if screenshot_path and os.path.exists(screenshot_path):
            try:
                with open(screenshot_path, "rb") as f:
                    b64_img = base64.b64encode(f.read()).decode("utf-8")
            except Exception:
                pass

    diagnosed_questions: List[Dict[str, Any]] = []
    error_summary = ""

    if ensure_ollama_running():
        prompt = (
            f"{candidate_facts_compact()}\n\n"
            f"You are inspecting a blocked or failing job application form for {company} ({job_title}) on {ats}.\n"
            f"The application encountered errors or unfilled required fields preventing submission.\n\n"
            f"DOM Error Signals Detected:\n{json.dumps(dom_findings, indent=2)}\n\n"
            f"Inspect the screenshot image and the DOM error signals.\n"
            f"Identify every question/field that needs to be filled or is causing an error.\n"
            f"For each, provide:\n"
            f"- 'question': the exact question or field label as shown on the page\n"
            f"- 'error_message': the validation error text displayed\n"
            f"- 'suggested_answer': the correct answer based on {persona.full_name()}'s facts\n\n"
            f"Return JSON strictly in this format:\n"
            f'{{"summary": "1-2 sentence explanation of the failure", "blocking_questions": [{{"question": "...", "error_message": "...", "suggested_answer": "..."}}]}}'
        )

        models_to_try = [(VISION_MODEL, True, 20.0), (TEXT_MODEL, False, 8.0)] if b64_img else [(TEXT_MODEL, False, 8.0)]
        for mdl_name, use_img, t_out in models_to_try:
            msg: Dict[str, Any] = {"role": "user", "content": prompt}
            if use_img and b64_img:
                msg["images"] = [b64_img]
            payload = {
                "model": mdl_name,
                "messages": [msg],
                "format": "json",
                "stream": False,
                "options": {"temperature": 0.1, "num_predict": 400},
            }
            try:
                req = urllib.request.Request(
                    f"{OLLAMA_BASE_URL}/api/chat",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=t_out) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    raw_content = data.get("message", {}).get("content", "{}")
                    parsed = json.loads(raw_content)
                    if isinstance(parsed, dict):
                        error_summary = parsed.get("summary") or parsed.get("error") or error_summary
                        diagnosed_questions = parsed.get("blocking_questions") or parsed.get("questions") or parsed.get("repairs") or []
                    if diagnosed_questions:
                        break
            except Exception:
                continue

    # 5. Deterministic fallback using QuestionEngine if Ollama was unavailable
    if not diagnosed_questions and dom_findings:
        qe_fallback = QuestionEngine()
        for df in dom_findings:
            q_lbl = df.get("question_label") or "Form Field"
            err_msg = df.get("error_text") or "Validation error"
            det_sugg = qe_fallback.answer_question(
                label=q_lbl,
                field_type=df.get("tag") or "text",
                options=[],
                company=company,
                job_title=job_title,
                required=True,
                field_name=df.get("field_name") or "",
            )
            diagnosed_questions.append({
                "question": q_lbl,
                "error_message": err_msg,
                "suggested_answer": det_sugg or "Needs candidate input",
            })
        if not error_summary:
            error_summary = f"Application blocked by {len(diagnosed_questions)} validation error(s) on page."

    # 6. Attach to report
    report.setdefault("missing_fields", [])
    for dq in diagnosed_questions:
        q_text = scrub_prompt_injection(str(dq.get("question") or ""))
        e_text = scrub_prompt_injection(str(dq.get("error_message") or ""))
        s_text = scrub_prompt_injection(str(dq.get("suggested_answer") or ""))
        if not q_text and not e_text:
            continue
        report["missing_fields"].append({
            "question": q_text,
            "error_message": e_text,
            "suggested_answer": s_text,
        })
        diag_msg = f"[LLM Diagnosis] Required question missing/blocked: '{q_text}' (Error: '{e_text}'). Suggested answer: '{s_text}'"
        if diag_msg not in report["errors"]:
            report["errors"].append(diag_msg)

    if error_summary and "error_summary" not in report:
        report["error_summary"] = error_summary

    return {
        "screenshot_path": screenshot_path,
        "error_summary": error_summary,
        "blocking_questions": diagnosed_questions,
    }


def select_story_id_with_ollama(
    question_text: str,
    candidate_stories: List[Dict[str, Any]],
) -> Optional[str]:
    """
    Uses local qwen2.5:3b purely as a multiple-choice Story Selector over star_stories_bank.json.
    Ollama NEVER writes or alters the essay text; it reads the question and the candidate stories
    from star_stories_bank.json and returns ONLY the exact 'story_id' that best answers the prompt,
    or 'NONE' if the question is NOT asking for a behavioral/project story (or if none fit).
    """
    if not candidate_stories:
        return None
    if not ensure_ollama_running():
        return None

    clean_q = scrub_prompt_injection(question_text or "")
    valid_ids = {s.get("id"): s for s in candidate_stories if s.get("id")}
    catalog_lines = [
        f"- {s['id']}: {s.get('title', '')} (Company: {s.get('company', '')}) | {s.get('star_narrative', '')}"
        for s in candidate_stories
        if s.get("id")
    ]
    catalog_text = "\n".join(catalog_lines)

    prompt = (
        "You are selecting the single best pre-written interview story ID from a JSON bank for a job application question.\n"
        "Rules:\n"
        "- Do NOT write an essay. You are ONLY choosing which existing story_id best matches the specific question.\n"
        + persona.text("llm_story_match_hints") +
        "- IMPORTANT ESCAPE HATCH: If the question is NOT asking for a past project/behavioral/experience story (for example, if it asks for a list of software/CRM tools and years of experience, compensation context, or an industry opinion), return {\"story_id\": \"NONE\", \"reason\": \"not a behavioral story match\"}.\n"
        "- Return JSON only: {\"story_id\": \"<exact_id_from_list_or_NONE>\", \"reason\": \"<brief reason>\"}\n\n"
        f"Job Application Question:\n\"{clean_q}\"\n\n"
        f"Candidate Stories from JSON Bank:\n{catalog_text}"
    )

    payload = {
        "model": TEXT_MODEL,
        "prompt": prompt,
        "format": "json",
        "stream": False,
        "options": {"temperature": 0.0, "num_ctx": 4096, "num_predict": 90},
    }
    try:
        req = urllib.request.Request(
            f"{OLLAMA_BASE_URL}/api/generate",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=4.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            parsed = json.loads(data.get("response", "{}"))
            picked_id = str(parsed.get("story_id") or "").strip()
            if picked_id.upper() == "NONE":
                return "NONE"
            if picked_id in valid_ids:
                return picked_id
    except Exception:
        pass
    return None


def ask_ollama_resume_short_answer(
    question_text: str,
    company: str = "",
    job_title: str = "",
) -> Optional[str]:
    """
    Dedicated Resume-Grounded Short-Answer Persona (runs on local 7B model qwen2.5vl:7b,
    NOT the 3B model, and NEVER touches or resets the user's Chrome 'Carbon' Gemini Gem).
    Used only when select_story_id_with_ollama returns 'NONE' for a non-story prompt
    (e.g., tool lists, specific capability summaries, or domain follow-ups).
    """
    if not ensure_ollama_running():
        return None
    clean_q = scrub_prompt_injection(question_text or "")
    persona_prompt = (
        persona.text("llm_short_answer_persona")
        + f"Target Role: {job_title} at {company}\n"
        f"Question: {clean_q}"
    )
    payload = {
        "model": VISION_MODEL,
        "prompt": persona_prompt,
        "format": "json",
        "stream": False,
        "options": {"temperature": 0.1, "num_predict": 180},
    }
    try:
        req = urllib.request.Request(
            f"{OLLAMA_BASE_URL}/api/generate",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=8.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            parsed = json.loads(data.get("response", "{}"))
            ans = str(parsed.get("answer") or "").strip()
            if len(ans) > 25 and _is_safe_output(ans):
                return QuestionEngine._clean_natural_english(ans)
    except Exception:
        pass
    return None

