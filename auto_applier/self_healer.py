import json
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
        if os.path.exists(self.ledger_path):
            try:
                with open(self.ledger_path, "r", encoding="utf-8") as f:
                    self.ledger: Dict[str, Any] = json.load(f)
            except Exception:
                self.ledger = {"events": [], "learned_selectors": {}}
        else:
            self.ledger = {"events": [], "learned_selectors": {}}

    def save(self) -> None:
        with open(self.ledger_path, "w", encoding="utf-8") as f:
            json.dump(self.ledger, f, indent=2)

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

        # 1b. SU Main Campus preference over Alexandria
        if "State University" in t_low:
            for i, raw, low in clean:
                if "Main Campus" in low or low == "State University":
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

        # 2f. Race/Ethnicity drawer fallback: prefer the exact single-race option over mixed options, or 'Not Hispanic or Latino'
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
        field_label: str = ""
    ) -> TupleResult:
        """
        Interacts with React-Select / Aria Comboboxes using real Playwright mouse events:
        1. Excludes hidden phone prefix options (li.iti__country).
        2. Clicks the combobox input to open the menu.
        3. If the target option is already in the static menu, clicks it directly with Playwright's
           native mouse .click() so React-Select fires onMouseDown and commits state with zero errors.
        4. If the menu is an async search box (e.g. School* or Location), types target_text, waits
           for async options to load, and clicks the matching option with Playwright's native mouse.
        """
        option_selector = ".select__option, [id^='react-select-'][role='option'], [role='listbox'] [role='option']:not(.iti__country), [role='option']:not(.iti__country):not([aria-disabled='true']), .fab-MenuOption"
        try:
            loc = page.locator(selector).first
            if loc.count() == 0:
                return False, "locator_not_found", []

            loc.scroll_into_view_if_needed(timeout=3000)
            page.wait_for_timeout(random.randint(140, 280))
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
            page.wait_for_timeout(random.randint(320, 480))

            visible_opts_loc = page.locator(option_selector).filter( visible=True ) if hasattr(page.locator(option_selector), "filter") else page.locator(option_selector)
            options_data = page.evaluate("""(sel) => {
                const els = Array.from(document.querySelectorAll(sel)).filter(el => el.offsetParent !== null);
                return els.map(el => (el.innerText || '').trim());
            }""", option_selector)

            if not options_data:
                loc.press("ArrowDown")
                page.wait_for_timeout(320)
                options_data = page.evaluate("""(sel) => {
                    const els = Array.from(document.querySelectorAll(sel)).filter(el => el.offsetParent !== null);
                    return els.map(el => (el.innerText || '').trim());
                }""", option_selector)

            # Step A: Check if target option is ALREADY in the open static menu
            match_idx = self._pick_best_option_index(options_data, target_text)
            is_fallback_choice = False
            if match_idx is None and options_data and field_label:
                # Re-evaluate deterministic QuestionEngine WITH the newly discovered live options_data from the open drawer!
                try:
                    from question_engine import QuestionEngine
                except ImportError:
                    from auto_applier.question_engine import QuestionEngine
                try:
                    det_re_ans = QuestionEngine().answer_question(
                        label=field_label,
                        field_type="select",
                        options=options_data,
                        company=company,
                        required=True,
                    )
                    if det_re_ans:
                        match_idx = self._pick_best_option_index(options_data, det_re_ans)
                except Exception:
                    pass
            is_country_drawer = bool(options_data and options_data[0].strip().lower() == "afghanistan")
            if match_idx is None and options_data and not is_country_drawer:
                # Live Drawer Fallback: If the static dropdown drawer is open on screen with options_data,
                # ask local Ollama (qwen2.5:3b) to pick the best option directly from the open drawer!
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
                    is_fallback_choice = True
            if match_idx is not None:
                chosen_text = options_data[match_idx]
                # Tag the visible option element at match_idx and click it with real Playwright mouse!
                page.evaluate("""({sel, idx}) => {
                    document.querySelectorAll('[data-agy-opt-target]').forEach(e => e.removeAttribute('data-agy-opt-target'));
                    const els = Array.from(document.querySelectorAll(sel)).filter(el => el.offsetParent !== null);
                    if (els[idx]) els[idx].setAttribute('data-agy-opt-target', '1');
                }""", {"sel": option_selector, "idx": match_idx})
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

            # Step B: Async lookup or filterable combobox (e.g. School*, Discipline*, Location)
            if target_text and len(target_text) <= 65:
                if "State University" in target_text.lower():
                    type_query = "State University"
                elif target_text.strip().lower() in ("austin, tx", "austin, texas", "austin"):
                    type_query = "Austin, Texas"
                else:
                    type_query = target_text
                loc.fill("", timeout=2000)
                loc.press_sequentially(type_query, delay=random.randint(45, 90))
                is_async = any(k in (selector + " " + field_label).lower() for k in ("school", "discipline", "location"))
                page.wait_for_timeout(1150 if is_async else 420)

                filtered_opts = page.evaluate("""(sel) => {
                    const els = Array.from(document.querySelectorAll(sel)).filter(el => el.offsetParent !== null);
                    return els.map(el => (el.innerText || '').trim());
                }""", option_selector)

                f_idx = self._pick_best_option_index(filtered_opts, target_text)
                if f_idx is None and filtered_opts:
                    # Never blindly pick 'Afghanistan' if the dropdown is a country list!
                    if filtered_opts[0].strip().lower() == "afghanistan":
                        for i_c, opt_c in enumerate(filtered_opts):
                            if opt_c.strip().lower() in ("n/a", "not applicable", "none", "united states", "united states of america", "us", "usa"):
                                f_idx = i_c
                                break
                    else:
                        f_idx = 0

                if f_idx is not None and f_idx < len(filtered_opts):
                    chosen_text = filtered_opts[f_idx]
                    page.evaluate("""({sel, idx}) => {
                        document.querySelectorAll('[data-agy-opt-target]').forEach(e => e.removeAttribute('data-agy-opt-target'));
                        const els = Array.from(document.querySelectorAll(sel)).filter(el => el.offsetParent !== null);
                        if (els[idx]) els[idx].setAttribute('data-agy-opt-target', '1');
                    }""", {"sel": option_selector, "idx": f_idx})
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

                # Final keyboard fallback
                loc.press("ArrowDown")
                loc.press("Enter")
                page.wait_for_timeout(150)
                loc.press("Escape")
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
