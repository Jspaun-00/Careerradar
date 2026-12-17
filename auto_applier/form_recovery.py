"""
Notices when a person has filled the fields an application form flagged, on any ATS.

blocked_field_keys(page) tags every flagged field that is still empty and returns the tags;
blocked_fields_filled(page, keys) is True once all of those fields have a value.
Fields flagged for a bad format (already holding a value) are not tracked: a value appearing is the
only signal that a person has acted, and those fields already have one.
"""
from typing import Any, List

SUBMIT_BUTTON_SELECTOR = (
    "button.ashby-application-form-submit-button, button#submit_app, [data-test='footer-submit'], "
    "button:has-text('Submit Application'), button:has-text('Submit application'), input[type='submit'], "
    "button[type='submit']:not(:has-text('Upload')):not(:has-text('Yes')):not(:has-text('No'))"
)

_FIELD_JS = r"""
    const PLACEHOLDERS = ['select one', 'select an option', 'select...', 'select', 'choose one', 'please select', '--', ''];
    const WRAP = '[data-automation-id^="formField"], [data-testid="field"], .application-question, '
        + '.ashby-application-form-field-entry, .field, .form-group, fieldset';
    const ERR = '[data-automation-id="errorMessage"], [aria-invalid="true"], .field-error-msg, '
        + '.ashby-application-form-field-error, [class*="error-message"], [class*="form-error"], .has-error, '
        + '.error, [class*="helper-text--error"], [id$="-error"]';
    const visible = (el) => el && el.offsetParent !== null;
    const labelOf = (wrap) => {
        const l = wrap.querySelector('[data-automation-id="formLabel"], label, legend');
        return ((l && l.innerText) || '').replace(/\*/g, '').replace(/\s+/g, ' ').trim().slice(0, 160);
    };
    const filled = (wrap) => {
        if (wrap.querySelector('[data-automation-id="selectedItem"], [class*="singleValue"], [class*="multiValue"], '
            + '[class*="single-value"], [class*="multi-value"]')) return true;
        // search-and-pick boxes: typed search text alone is not an answer
        if (wrap.querySelector('[data-automation-id="multiSelectContainer"], [data-automation-id="promptIcon"], '
            + '[data-automation-id="promptSearchButton"], [role="combobox"]')) return false;
        const btn = wrap.querySelector('button[aria-haspopup="listbox"]');
        if (btn) return !PLACEHOLDERS.includes((btn.innerText || '').trim().toLowerCase());
        const choices = wrap.querySelectorAll('input[type="radio"], input[type="checkbox"]');
        if (choices.length) return Array.from(choices).some(c => c.checked);
        const sel = wrap.querySelector('select');
        if (sel) {
            const opt = sel.selectedOptions && sel.selectedOptions[0];
            return Boolean(sel.value) && !PLACEHOLDERS.includes(((opt && opt.text) || '').trim().toLowerCase());
        }
        const inp = wrap.querySelector('textarea, input:not([type="hidden"]):not([type="file"]):not([type="submit"]):not([type="button"])');
        if (inp) return (inp.value || '').trim().length > 0;
        const file = wrap.querySelector('input[type="file"]');
        if (file) return file.files && file.files.length > 0;
        return false;
    };
"""


def blocked_field_keys(page: Any) -> List[str]:
    """Tags each visible, flagged, still-empty field and returns the tags."""
    try:
        return page.evaluate("() => {" + _FIELD_JS + r"""
            document.querySelectorAll('[data-cr-blocked]').forEach(w => w.removeAttribute('data-cr-blocked'));
            const wraps = [];
            document.querySelectorAll(ERR).forEach(e => {
                if (!visible(e)) return;
                const w = e.closest(WRAP);
                if (w && visible(w) && !wraps.includes(w)) wraps.push(w);
            });
            // innermost wrappers only, so a whole-form fieldset never counts as one field
            const leaves = wraps.filter(w => !wraps.some(o => o !== w && w.contains(o)));
            return leaves.filter(w => !filled(w)).slice(0, 25).map((w, i) => {
                const key = 'b' + i;
                w.setAttribute('data-cr-blocked', key);
                w.setAttribute('data-cr-blocked-label', labelOf(w));
                return key;
            });
        }""") or []
    except Exception:
        return []


def blocked_fields_state(page: Any, keys: List[str]) -> dict:
    """filled: every tagged field has a value; editing: the cursor is still in a text box among them;
    sig: the current values, so the caller can wait until they stop changing (no half-typed submits)."""
    if not keys:
        return {}
    try:
        return page.evaluate("(keys) => {" + _FIELD_JS + r"""
            const wraps = keys.map(k => document.querySelector(`[data-cr-blocked="${k}"]`));
            const a = document.activeElement;
            const editing = Boolean(a && (a.tagName === 'TEXTAREA' || (a.tagName === 'INPUT'
                && !['radio', 'checkbox', 'button', 'submit', 'file'].includes(a.type)))
                && wraps.some(w => w && w.contains(a)));
            const sig = wraps.map(w => !w ? '' : Array.from(w.querySelectorAll('input, textarea, select'))
                .map(e => (e.type === 'radio' || e.type === 'checkbox') ? String(e.checked) : (e.value || '')).join('|')
                + '#' + (w.innerText || '').length).join('||');
            return {filled: wraps.every(w => Boolean(w) && filled(w)), editing, sig};
        }""", keys) or {}
    except Exception:
        return {}


def blocked_fields_filled(page: Any, keys: List[str]) -> bool:
    """True when every tagged field now has a value. A tag the page dropped counts as not filled."""
    if not keys:
        return False
    try:
        return bool(page.evaluate("(keys) => {" + _FIELD_JS + r"""
            return keys.every(k => {
                const w = document.querySelector(`[data-cr-blocked="${k}"]`);
                return Boolean(w) && filled(w);
            });
        }""", keys))
    except Exception:
        return False


def clear_tags(page: Any) -> None:
    """Removes the tracking attributes this module and the Workday answerer put on the page."""
    try:
        page.evaluate("""() => document.querySelectorAll('[data-cr-blocked], [data-cr-blocked-label], [data-cr-fix]').forEach(w => {
            w.removeAttribute('data-cr-blocked'); w.removeAttribute('data-cr-blocked-label'); w.removeAttribute('data-cr-fix');
        })""")
    except Exception:
        pass
