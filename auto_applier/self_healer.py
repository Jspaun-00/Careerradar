import json
try:
    from json_store import atomic_write_json, load_json
except ImportError:
    from auto_applier.json_store import atomic_write_json, load_json
try:
    import persona
except ImportError:
    from auto_applier import persona
import os
import random
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
try:
    from patchright.sync_api import Page
except ImportError:
    from playwright.sync_api import Page

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOGS_DIR = os.path.join(BASE_DIR, "logs")
LEDGER_PATH = os.path.join(LOGS_DIR, "healing_ledger.json")
TupleResult = Tuple[bool, str, List[str]]


class SelfHealer:
    """
    Self-Healing DOM Recovery & Telemetry Engine.
    Executes multi-stage fallback strategies when standard selectors or React
    components resist normal Playwright fill/select actions, and logs every
    diagnostic recovery to healing_ledger.json.
    """

    def __init__(self, ledger_path: str = LEDGER_PATH):
        os.makedirs(LOGS_DIR, exist_ok=True)
        self.ledger_path = ledger_path
        self.ledger: Dict[str, Any] = load_json(self.ledger_path, {"events": [], "learned_selectors": {}})

    def save(self) -> None:
        atomic_write_json(self.ledger_path, self.ledger)

    def log_event(
        self,
        ats: str,
        company: str,
        field_label: str,
        strategy_used: str,
        success: bool,
        details: str = ""
    ) -> None:
        self.ledger.setdefault("events", []).append({
            "timestamp": datetime.now().isoformat(),
            "ats": ats,
            "company": company,
            "field_label": field_label,
            "strategy_used": strategy_used,
            "success": success,
            "details": details[:300]
        })
        if len(self.ledger["events"]) > 500:
            self.ledger["events"] = self.ledger["events"][-500:]
        self.save()

    @staticmethod
    def _pick_best_option_index(options_list: List[str], target_text: str) -> Optional[int]:
        if not options_list or not target_text:
            return None
        t_low = target_text.strip().lower()
        clean = [
            (i, opt.strip(), opt.strip().lower())
            for i, opt in enumerate(options_list)
            if opt and opt.strip() and opt.strip().lower() not in ("select one", "select an option", "--", "choose one")
        ]
        if not clean:
            return None

        # 1. Exact match
        for i, raw, low in clean:
            if low == t_low:
                return i

        # 1b. Profile school: prefer the main campus (persona_private "school_campus_hint") over satellite campuses
        school_low = persona.school_name().lower()
        if school_low and school_low in t_low:
            campus = persona.text("school_campus_hint").lower()
            for i, raw, low in clean:
                if (campus and campus in low) or low == school_low:
                    return i

        # 2. MBA / Master of Business Administration priority (never pick 'Partial Master's')
        if "business administration" in t_low or "m.b.a" in t_low or t_low == "mba" or "master" in t_low:
            for i, raw, low in clean:
                if ("business administration" in low or "m.b.a" in low or low == "mba") and not any(b in low for b in ("partial", "incomplete", "some ", "in progress")):
                    return i
            for i, raw, low in clean:
                if low in ("master's degree", "masters degree", "masters", "master's", "master's/advanced degree") and "partial" not in low:
                    return i
            for i, raw, low in clean:
                if "master" in low and not any(b in low for b in ("partial", "incomplete", "some ", "in progress", "uncompleted")):
                    return i

        # 2b. Veteran non-veteran priority (strictly 'I am not a veteran'; never pick 'I identify as a veteran, just not a protected veteran')
        if "not a protected veteran" in t_low or "not a veteran" in t_low:
            def _is_vet_claim(opt_low: str) -> bool:
                return (
                    opt_low.startswith("i identify as a veteran")
                    or opt_low.startswith("i identify as a protected veteran")
                    or opt_low.startswith("i identify as one or more")
                    or opt_low.startswith("i am a veteran")
                    or opt_low.startswith("i am a protected veteran")
                    or "just not a protected veteran" in opt_low
                    or "but not a protected veteran" in opt_low
                    or opt_low.startswith("yes")
                )

            # Tier 1: Explicit non-veteran options ("I am not a veteran", "No, I am not a veteran", "Never served", "No")
            for i, raw, low in clean:
                if (
                    (
                        "not a veteran" in low
                        or "not a military veteran" in low
                        or "do not identify as a veteran" in low
                        or "no, i am not" in low
                        or "never served" in low
                        or "not served" in low
                        or "did not serve" in low
                        or low == "no"
                        or low.startswith("no,")
                        or low.startswith("no ")
                    )
                    and not _is_vet_claim(low)
                ):
                    return i

            # Tier 2: VEVRAA protected veteran form fallback ("I am not a protected veteran")
            for i, raw, low in clean:
                if (
                    (
                        "not a protected veteran" in low
                        or "do not identify as a protected veteran" in low
                        or "no, i do not" in low
                    )
                    and not _is_vet_claim(low)
                ):
                    return i

        # 2c. Disability status
        if ("have a disability" in t_low or "previously had a disability" in t_low or "disabled" in t_low) and "do not" not in t_low and "don't" not in t_low and "don’t" not in t_low:
            for i, raw, low in clean:
                if (
                    ("yes, i have a disability" in low or "i have a disability" in low or "i do have a disability" in low or "previously had a disability" in low or low == "yes")
                    and "do not" not in low
                    and "don't" not in low
                    and "don’t" not in low
                    and not low.startswith("no")
                ):
                    return i
        if "do not have a disability" in t_low or "don't have a disability" in t_low:
            for i, raw, low in clean:
                if "do not have a disability" in low or "no, i don't" in low or "no, i don’t" in low or "no, i do not" in low:
                    return i

        # 2d. Gender options
        if t_low in ("male", "man", "cis-man", "cis man", "cisgender male"):
            for i, raw, low in clean:
                if low in ("male", "man"):
                    return i
            for i, raw, low in clean:
                if low in ("cis-man", "cis man", "cisgender male", "cisgender man", "male (he/him)", "man (he/him)"):
                    return i
            for i, raw, low in clean:
                if ("male" in low or "man" in low) and not any(x in low for x in ("female", "woman", "trans", "non-binary", "nonbinary")):
                    return i

        # 2e. Explicit Yes / No / Agreement priority BEFORE generic substring matching
        # (prevents t_low='no' from matching 'not', 'know', 'acknowledge', or 'technology' inside a 'Yes' option!)
        if t_low in ("n/a", "not applicable", "none"):
            for i, raw, low in clean:
                if low in ("n/a", "not applicable", "none", "not applicable (u.s. citizen)"):
                    return i
            for i, raw, low in clean:
                if "not applicable" in low or low.startswith("n/a") or low in ("united states", "united states of america"):
                    return i
            return None

        if t_low in ("no", "false"):
            for i, raw, low in clean:
                if low == "no":
                    return i
            for i, raw, low in clean:
                if (
                    (
                        low.startswith("no,")
                        or low.startswith("no ")
                        or low.startswith("no -")
                        or low.startswith("no-")
                        or "do not" in low
                        or "don't" in low
                        or "don’t" in low
                        or "does not" in low
                        or "never" in low
                        or "none" in low
                        or low in ("n/a", "not applicable")
                    )
                    and not low.startswith("yes")
                    and not low.startswith("i identify as a veteran")
                ):
                    return i
            return None

        if t_low in ("yes", "i agree", "acknowledge"):
            for i, raw, low in clean:
                if low in ("yes", "i agree", "acknowledge", "i acknowledge"):
                    return i
            for i, raw, low in clean:
                if (low.startswith("yes") or "agree" in low or "acknowledge" in low or "opt-in" in low or "opt in" in low) and not low.startswith("no"):
                    return i
            if len(clean) == 1:
                return clean[0][0]

        # 2f. Race/Ethnicity drawer fallback: prefer the exact single-race option over mixed/multiple options, then 'Not Hispanic or Latino'
        if "white" in t_low or "not hispanic" in t_low:
            for i, raw, low in clean:
                if low == "white" or (low.startswith("white") and not any(m in low for m in ("mixed", "two or more", "multiple"))):
                    return i
            for i, raw, low in clean:
                if "white" in low and not any(m in low for m in ("mixed", "two or more", "multiple", "black", "asian")):
                    return i
            for i, raw, low in clean:
                if "not hispanic" in low or "non-hispanic" in low or "not latino" in low or "non-latino" in low:
                    return i
            for i, raw, low in clean:
                if "white" in low:
                    return i

        # 3. Starts-with match (avoids "Accelerated Master's" or "Partial Master's" when looking for "Master's")
        for i, raw, low in clean:
            if low.startswith(t_low):
                return i

        # 4. Substring containment (only when target is at least 3 chars so 'no' never matches 'not', and never matches 'I identify as a veteran' or 'Partial Master')
        if len(t_low) >= 3:
            for i, raw, low in clean:
                if t_low in low or (len(low) >= 3 and low in t_low):
                    if ("not a protected veteran" in t_low or "not a veteran" in t_low) and (
                        low.startswith("i identify as a veteran") or low.startswith("i am a veteran") or low.startswith("yes")
                    ):
                        continue
                    if ("master" in t_low or "mba" in t_low) and any(
                        b in low for b in ("partial", "incomplete", "some ", "in progress", "uncompleted")
                    ):
                        continue
                    return i

        # 6. Location / State / Country / Region hierarchy fallback when combobox options list countries, states, or hubs
        if any(loc_k in t_low for loc_k in ("austin", "texas", "tx", "united states", "usa", "u.s.")):
            for hub in (
                "austin", "texas", "united states of america", "united states", "usa", "u.s.", "north america",
                "another state in the us", "seattle", "bellevue", "portland", "denver", "boulder", "fort collins",
                "colorado", "los angeles", "costa mesa", "remote", "other"
            ):
                for i, raw, low in clean:
                    if low == hub or hub in low:
                        return i
            if len(clean) <= 6:
                return clean[0][0]

        return None

    def fill_react_combobox(
        self,
        page: Page,
        selector: str,
        target_text: str,
        ats: str = "greenhouse",
        company: str = "",
        field_label: str = "",
        target_is_guess: bool = False,
    ) -> TupleResult:
        """
        Interacts with React-Select, Aria, and Shadow-DOM (SmartRecruiters <spl-select>/<spl-autocomplete>)
        Comboboxes using real Playwright mouse events:
        1. Excludes hidden phone prefix options (li.iti__country).
        2. Clicks the combobox input to open the menu.
        3. Collects all visible options across BOTH Light DOM and open Shadow DOM roots.
        4. If the target option is in the open menu (or resolved via QuestionEngine / Ollama with live options),
           clicks it directly with Playwright's native mouse (or JS click fallback inside shadow roots).
        5. If the menu is an async search box (e.g. School*, Major*, Location), types a clean search query,
           waits for async options to load across Light + Shadow DOM, and clicks the matching option.

        target_text is the caller's resolved value; pass target_is_guess=True when it is itself a guess.
        A non-guess target_text always wins over a live-drawer QuestionEngine/Ollama guess.

        Sets self.last_pick_was_guess = True when the value came from a guess (Ollama pick, first
        non-negative option, first search result, or an unverified ArrowDown+Enter) so callers don't
        save it to qa_memory.json as a learned answer.
        """
        self.last_pick_was_guess = False
        option_selector = (
            ".select__option, [id^='react-select-'][role='option'], "
            "[role='listbox'] [role='option']:not(.iti__country), "
            "[role='option']:not(.iti__country):not([aria-disabled='true']), "
            ".fab-MenuOption, .spl-autocomplete-option, .spl-select-option, "
            "spl-option, spl-select-option"
        )
        collect_opts_js = """(sel) => {
            const collectAll = (root, s) => {
                let found = [];
                try { found = Array.from(root.querySelectorAll(s)); } catch(e) {}
                const allNodes = Array.from(root.querySelectorAll('*'));
                for (const n of allNodes) {
                    if (n.shadowRoot) found.push(...collectAll(n.shadowRoot, s));
                }
                return found;
            };
            const isInPhoneField = (node) => {
                let cur = node;
                for (let d = 0; d < 10 && cur; d++) {
                    if (cur.tagName && (cur.tagName === 'SPL-PHONE-FIELD' || cur.tagName === 'OC-PHONE-NUMBER')) return true;
                    cur = cur.parentElement || (cur.getRootNode && cur.getRootNode().host) || null;
                }
                return false;
            };
            const isVis = (el) => {
                if (!el || isInPhoneField(el)) return false;
                const r = el.getBoundingClientRect();
                if (r.width <= 0 || r.height <= 0) return false;
                const st = window.getComputedStyle(el);
                return st.display !== 'none' && st.visibility !== 'hidden' && st.opacity !== '0';
            };
            const els = collectAll(document, sel).filter(isVis);
            const out = [];
            const seen = new Set();
            for (const el of els) {
                const t = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
                if (!t || t.includes('✕') || t.includes('×') || el.closest('[class*="chip"], [class*="tag"], [class*="pill"], [class*="selected-value"]')) continue;
                if (!seen.has(t)) {
                    seen.add(t);
                    out.push(t);
                }
            }
            return out;
        }"""
        click_opt_js = """({sel, idx, targetText}) => {
            const collectAll = (root, s) => {
                let found = [];
                try { found = Array.from(root.querySelectorAll(s)); } catch(e) {}
                const allNodes = Array.from(root.querySelectorAll('*'));
                for (const n of allNodes) {
                    if (n.shadowRoot) found.push(...collectAll(n.shadowRoot, s));
                }
                return found;
            };
            const isInPhoneField = (node) => {
                let cur = node;
                for (let d = 0; d < 10 && cur; d++) {
                    if (cur.tagName && (cur.tagName === 'SPL-PHONE-FIELD' || cur.tagName === 'OC-PHONE-NUMBER')) return true;
                    cur = cur.parentElement || (cur.getRootNode && cur.getRootNode().host) || null;
                }
                return false;
            };
            const isVis = (el) => {
                if (!el || isInPhoneField(el)) return false;
                const r = el.getBoundingClientRect();
                if (r.width <= 0 || r.height <= 0) return false;
                const st = window.getComputedStyle(el);
                return st.display !== 'none' && st.visibility !== 'hidden' && st.opacity !== '0';
            };
            collectAll(document, '[data-agy-opt-target]').forEach(e => e.removeAttribute('data-agy-opt-target'));
            const els = collectAll(document, sel).filter(isVis);
            const uniq = [];
            const seen = new Set();
            for (const el of els) {
                const t = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
                if (!t || t.includes('✕') || t.includes('×') || el.closest('[class*="chip"], [class*="tag"], [class*="pill"], [class*="selected-value"]')) continue;
                if (!seen.has(t)) {
                    seen.add(t);
                    uniq.push(el);
                }
            }
            let chosenEl = uniq[idx] || null;
            if (!chosenEl && targetText) {
                const tLow = targetText.trim().toLowerCase();
                chosenEl = uniq.find(e => (e.innerText || e.textContent || '').replace(/\\s+/g, ' ').trim().toLowerCase() === tLow) || null;
            }
            if (!chosenEl) return null;
            chosenEl.setAttribute('data-agy-opt-target', '1');
            chosenEl.scrollIntoView({ block: 'nearest' });
            const r = chosenEl.getBoundingClientRect();
            const inShadow = Boolean(chosenEl.getRootNode && chosenEl.getRootNode() !== document);
            if (inShadow) {
                const cb = chosenEl.querySelector('input[type="checkbox"], input[type="radio"]');
                if (cb && !cb.checked) cb.click();
            }
            return { x: r.x + r.width * 0.5, y: r.y + r.height * 0.5, width: r.width, height: r.height, inShadow };
        }"""
        try:
            if target_text == "__NEEDS_LIVE_OPTIONS__":
                target_text = ""

            loc = page.locator(selector).first
            if loc.count() == 0:
                return False, "locator_not_found", []

            loc.scroll_into_view_if_needed(timeout=3000)
            page.wait_for_timeout(random.randint(140, 280))
            # If this is a SmartRecruiters <spl-select> with a stale weak selection (e.g. 'I have not had...'), click its clear button first so all options open
            if ats == "smartrecruiters" and not target_text:
                try:
                    page.evaluate("""(sel) => {
                        const collectAll = (root, s) => {
                            let found = [];
                            try { found = Array.from(root.querySelectorAll(s)); } catch(e) {}
                            const allNodes = Array.from(root.querySelectorAll('*'));
                            for (const n of allNodes) {
                                if (n.shadowRoot) found.push(...collectAll(n.shadowRoot, s));
                            }
                            return found;
                        };
                        const inp = collectAll(document, sel)[0];
                        if (!inp) return;
                        let cur = inp;
                        for (let d = 0; d < 6 && cur; d++) {
                            if (cur.tagName === 'SPL-SELECT' && cur.shadowRoot) {
                                const txt = (cur.shadowRoot.innerText || cur.shadowRoot.textContent || inp.value || '').toLowerCase();
                                if (txt.includes('have not had') || txt.includes('have not led') || txt.includes('no formal')) {
                                    const clr = cur.shadowRoot.querySelector('button[aria-label*="clear" i], [class*="clear"], spl-icon[name*="cross"], spl-icon[name*="close"]');
                                    if (clr) clr.click();
                                }
                                break;
                            }
                            cur = cur.parentElement || (cur.getRootNode && cur.getRootNode().host) || null;
                        }
                    }""", selector)
                    page.wait_for_timeout(150)
                except Exception:
                    pass
            try:
                box = loc.bounding_box(timeout=1500)
                if box:
                    tx = box["x"] + box["width"] * random.uniform(0.3, 0.7)
                    ty = box["y"] + box["height"] * random.uniform(0.3, 0.7)
                    page.mouse.move(tx, ty, steps=random.randint(12, 20))
                    page.wait_for_timeout(random.randint(90, 180))
            except Exception:
                pass
            try:
                loc.click(timeout=2500)
            except Exception:
                loc.click(force=True, timeout=3000)
            page.wait_for_timeout(random.randint(340, 520))

            options_data = page.evaluate(collect_opts_js, option_selector)

            # SmartRecruiters <spl-select> stale-draft recovery: ONLY when unresolved (target_text == "") and the open menu
            # is filtered down to a single stale/weak option (e.g. persisted draft 'I have not had...'), clear via keyboard & re-harvest!
            weak_draft_cues = ("have not had", "haven't had", "have not led", "not led", "no formal", "no significant")
            if (
                ats == "smartrecruiters"
                and not target_text
                and options_data
                and len(options_data) <= 1
                and any(c in options_data[0].lower() for c in weak_draft_cues)
            ):
                try:
                    loc.click(timeout=2000)
                    loc.press("Meta+A")
                    loc.press("Backspace")
                    page.wait_for_timeout(350)
                    re_opts = page.evaluate(collect_opts_js, option_selector)
                    if re_opts and len(re_opts) > len(options_data):
                        options_data = re_opts
                except Exception:
                    pass

            if not options_data:
                loc.press("ArrowDown")
                page.wait_for_timeout(350)
                options_data = page.evaluate(collect_opts_js, option_selector)

            # Step A: Check if target option is ALREADY in the open static menu
            if options_data and field_label:
                # Evaluate deterministic QuestionEngine WITH the newly discovered live options_data from the open drawer FIRST!
                try:
                    from question_engine import QuestionEngine
                except ImportError:
                    from auto_applier.question_engine import QuestionEngine
                try:
                    clean_fl = re.sub(r"^(?:select|choose)\s+", "", (field_label or "").strip(), flags=re.I)
                    _live_qe = QuestionEngine()
                    det_re_ans = _live_qe.answer_question(
                        label=clean_fl,
                        field_type="select",
                        options=options_data,
                        company=company,
                        required=True,
                    )
                    qe_guess = getattr(_live_qe, "_last_answer_source", "") in ("ollama_fallback", "fallback_guess")
                    target_idx = self._pick_best_option_index(options_data, target_text) if target_text else None
                    if qe_guess and target_idx is not None and not target_is_guess:
                        # The caller's resolved (profile/rule) value beats a live-drawer guess.
                        match_idx = target_idx
                    elif det_re_ans and det_re_ans != "__NEEDS_LIVE_OPTIONS__":
                        match_idx = self._pick_best_option_index(options_data, det_re_ans)
                        if qe_guess:
                            self.last_pick_was_guess = True
                    else:
                        match_idx = target_idx
                        if qe_guess or target_is_guess:
                            self.last_pick_was_guess = True
                except Exception:
                    match_idx = self._pick_best_option_index(options_data, target_text) if target_text else None
                    if target_is_guess:
                        self.last_pick_was_guess = True
            else:
                match_idx = self._pick_best_option_index(options_data, target_text) if target_text else None
                if target_is_guess and match_idx is not None:
                    self.last_pick_was_guess = True
            is_country_drawer = bool(options_data and options_data[0].strip().lower() == "afghanistan")
            if match_idx is None and options_data and not is_country_drawer:
                # Live Drawer Fallback: ask local Ollama (qwen2.5:3b) to pick the best option directly from the open drawer!
                try:
                    from ollama_helper import ask_ollama_question_fallback
                except ImportError:
                    from auto_applier.ollama_helper import ask_ollama_question_fallback
                ol_choice = ask_ollama_question_fallback(
                    label=field_label or selector,
                    field_type="select",
                    options=options_data,
                    company=company,
                )
                if ol_choice:
                    match_idx = self._pick_best_option_index(options_data, ol_choice)
                    if match_idx is not None:
                        self.last_pick_was_guess = True
            if match_idx is None and options_data and not is_country_drawer:
                # Safe non-negative option fallback when menu is open on screen (blocks both prefix & mid-sentence negations)
                self.last_pick_was_guess = True
                mid_neg_cues = ("have not", "haven't", "not had", "not led", "no significant", "no formal", "do not agree", "don't agree", "i decline")
                for idx_fb, opt_fb in enumerate(options_data):
                    ol_fb = opt_fb.strip().lower()
                    if not ol_fb.startswith(("no", "none", "never", "0", "decline", "prefer not")) and not any(mn in ol_fb for mn in mid_neg_cues):
                        match_idx = idx_fb
                        break
                if match_idx is None:
                    match_idx = 0

            if match_idx is not None and match_idx < len(options_data):
                chosen_text = options_data[match_idx]
                click_info = page.evaluate(click_opt_js, {"sel": option_selector, "idx": match_idx, "targetText": chosen_text})
                if click_info:
                    if click_info.get("inShadow"):
                        # Click using real Playwright mouse coordinates on the scrolled shadow option so Lit/Stencil web components commit selection!
                        try:
                            cx = float(click_info.get("x", 0))
                            cy = float(click_info.get("y", 0))
                            if cx > 0 and cy > 0:
                                page.mouse.move(cx, cy, steps=random.randint(6, 12))
                                page.wait_for_timeout(80)
                                page.mouse.click(cx, cy)
                        except Exception:
                            pass
                        page.wait_for_timeout(240)
                        if "select all that apply" in (field_label or "").lower():
                            loc.press("Escape")
                    else:
                        target_opt_loc = page.locator("[data-agy-opt-target='1']").first
                        if target_opt_loc.count() > 0:
                            try:
                                target_opt_loc.scroll_into_view_if_needed(timeout=1500)
                                obox = target_opt_loc.bounding_box(timeout=1200)
                                if obox:
                                    page.mouse.move(
                                        obox["x"] + obox["width"] * random.uniform(0.3, 0.7),
                                        obox["y"] + obox["height"] * random.uniform(0.3, 0.7),
                                        steps=random.randint(8, 14)
                                    )
                                    page.wait_for_timeout(random.randint(70, 150))
                            except Exception:
                                pass
                            target_opt_loc.click(timeout=3000)
                page.wait_for_timeout(random.randint(360, 650))
                self.log_event(ats, company, field_label or selector, "playwright_native_option_click", True, f"Selected '{chosen_text}'")
                return True, chosen_text, options_data

            # Step B: Async lookup or filterable combobox (e.g. School*, Major*, Discipline*, Location)
            lbl_low = (field_label or "").lower()
            if not target_text:
                if any(k in lbl_low for k in ("major", "field of study", "discipline")):
                    target_text = "Business Administration"
                elif any(k in lbl_low for k in ("school", "university", "college", "institution")):
                    target_text = persona.school_name()
                elif any(k in lbl_low for k in ("degree", "highest level of education")):
                    target_text = "Master of Business Administration"
                elif any(k in lbl_low for k in ("location", "city")):
                    target_text = "Austin, Texas"

            # Never type literal "Yes" or "No" into a search combobox unless the question is a polar Yes/No question
            if target_text and target_text.strip().lower() in ("yes", "no") and options_data:
                loc.press("Escape")
                return False, "refused_yesno_typeahead_on_non_binary_menu", options_data

            if target_text and len(target_text) <= 65:
                if persona.school_name() and persona.school_name().lower() in target_text.lower():
                    type_queries = list(persona.private("school_type_queries") or [persona.school_name()])
                elif target_text.strip().lower() in ("austin, tx", "austin, texas", "austin"):
                    type_queries = ["Austin, Texas", "Austin, TX", "Austin"]
                elif "business administration" in target_text.lower() or "mba" in target_text.lower():
                    if any(k in lbl_low for k in ("major", "field of study", "discipline")) and "highest level" not in lbl_low:
                        type_queries = ["Business Administration", "Business", "Management"]
                    else:
                        type_queries = [target_text, "Master's Degree", "Master", "MBA", "Business Administration"]
                else:
                    type_queries = [target_text]

                is_async = any(k in (selector + " " + lbl_low) for k in ("school", "discipline", "major", "study", "education", "location", "spl"))
                for t_q in type_queries:
                    if t_q.strip().lower() in ("yes", "no") and not lbl_low.startswith(("do you ", "have you ", "are you ", "will you ", "can you ", "did you ")):
                        continue
                    loc.fill("", timeout=2000)
                    loc.press_sequentially(t_q, delay=random.randint(45, 85))
                    page.wait_for_timeout(1050 if is_async else 450)

                    filtered_opts = page.evaluate(collect_opts_js, option_selector)
                    if not filtered_opts:
                        continue

                    f_idx = self._pick_best_option_index(filtered_opts, t_q)
                    if f_idx is None:
                        f_idx = self._pick_best_option_index(filtered_opts, target_text)
                    if f_idx is None and filtered_opts:
                        if filtered_opts[0].strip().lower() == "afghanistan":
                            for i_c, opt_c in enumerate(filtered_opts):
                                if opt_c.strip().lower() in ("n/a", "not applicable", "none", "united states", "united states of america", "us", "usa"):
                                    f_idx = i_c
                                    break
                        else:
                            f_idx = 0
                            self.last_pick_was_guess = True

                    if f_idx is not None and f_idx < len(filtered_opts):
                        chosen_text = filtered_opts[f_idx]
                        click_info = page.evaluate(click_opt_js, {"sel": option_selector, "idx": f_idx, "targetText": chosen_text})
                        if click_info:
                            if click_info.get("inShadow"):
                                try:
                                    cx = float(click_info.get("x", 0))
                                    cy = float(click_info.get("y", 0))
                                    if cx > 0 and cy > 0:
                                        page.mouse.move(cx, cy, steps=random.randint(6, 12))
                                        page.wait_for_timeout(80)
                                        page.mouse.click(cx, cy)
                                except Exception:
                                    pass
                                page.wait_for_timeout(220)
                                if "select all that apply" in lbl_low:
                                    loc.press("Escape")
                            else:
                                target_opt_loc = page.locator("[data-agy-opt-target='1']").first
                                if target_opt_loc.count() > 0:
                                    try:
                                        obox = target_opt_loc.bounding_box(timeout=1200)
                                        if obox:
                                            page.mouse.move(
                                                obox["x"] + obox["width"] * random.uniform(0.3, 0.7),
                                                obox["y"] + obox["height"] * random.uniform(0.3, 0.7),
                                                steps=random.randint(8, 14)
                                            )
                                            page.wait_for_timeout(random.randint(70, 150))
                                    except Exception:
                                        pass
                                    target_opt_loc.click(timeout=3000)
                        page.wait_for_timeout(random.randint(360, 650))
                        self.log_event(ats, company, field_label or selector, "playwright_async_option_click", True, f"Selected '{chosen_text}'")
                        return True, chosen_text, filtered_opts

                # Final keyboard fallback ONLY if we didn't type a bogus 'Yes'/'No' into a non-binary field
                if target_text.strip().lower() not in ("yes", "no") or lbl_low.startswith(("do you ", "have you ", "are you ", "will you ")):
                    loc.press("ArrowDown")
                    loc.press("Enter")
                    page.wait_for_timeout(150)
                    loc.press("Escape")
                    self.last_pick_was_guess = True  # selection not verified
                    self.log_event(ats, company, field_label or selector, "react_combobox_enter_key", True, f"Typed '{target_text}' + Enter")
                    return True, target_text, options_data

            return False, "no_target_text", options_data
        except Exception as e:
            self.log_event(ats, company, field_label or selector, "react_combobox_failed", False, str(e))
            return False, str(e), []

    def force_react_input_value(
        self,
        page: Page,
        selector: str,
        value: str,
        ats: str = "",
        company: str = "",
        field_label: str = ""
    ) -> bool:
        try:
            ok = page.evaluate("""({sel, val}) => {
                const el = document.querySelector(sel);
                if (!el) return false;
                const proto = el.tagName === 'TEXTAREA'
                    ? window.HTMLTextAreaElement.prototype
                    : window.HTMLInputElement.prototype;
                const nativeSetter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
                if (nativeSetter) {
                    nativeSetter.call(el, val);
                } else {
                    el.value = val;
                }
                el.dispatchEvent(new Event('input', { bubbles: true }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
                el.dispatchEvent(new Event('blur', { bubbles: true }));
                return true;
            }""", {"sel": selector, "val": value})
            self.log_event(ats, company, field_label or selector, "native_react_setter", bool(ok), f"Set '{value[:40]}'")
            return bool(ok)
        except Exception as e:
            self.log_event(ats, company, field_label or selector, "native_react_setter_failed", False, str(e))
            return False
