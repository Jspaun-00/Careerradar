"""
Browser tests for answering blocking form errors and noticing a human's fix.
Uses a local mock page in a headless Chrome with no network access, so it never touches a real site.
Run: .venv/bin/python -m unittest tests/test_error_answering.py -v
"""
import os
import sys
import unittest
from unittest.mock import patch

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APPLIER_DIR = os.path.join(REPO_ROOT, "auto_applier")
for _p in (REPO_ROOT, APPLIER_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from patchright.sync_api import sync_playwright  # noqa: E402

import ollama_helper  # noqa: E402
from question_engine import QuestionEngine  # noqa: E402
from self_healer import SelfHealer  # noqa: E402
from workday_filler import WorkdayFiller  # noqa: E402

# A Workday-shaped step: listbox dropdown, a text question, a radio question, a consent checkbox.
WD_PAGE = """<!doctype html><html><body>
<div data-automation-id="progressBarActiveStep">My Information</div>
<h2 data-automation-id="pageHeaderTitle">My Information</h2>

<div data-automation-id="formField-source" id="src">
  <label data-automation-id="formLabel">How Did You Hear About Us?*</label>
  <button aria-haspopup="listbox" id="srcbtn">Select One</button>
  <ul id="srclist" style="display:none">
    <li role="option">Select One</li><li role="option">Company Website</li>
    <li role="option">Indeed</li><li role="option">LinkedIn</li><li role="option">Other</li>
  </ul>
  <div data-automation-id="errorMessage">Error: The field How Did You Hear About Us? is required and must have a value.</div>
</div>

<div data-automation-id="formField-color" id="color">
  <label data-automation-id="formLabel">Favourite Zorblax Shade*</label>
  <button aria-haspopup="listbox" id="colbtn">Select One</button>
  <ul id="collist" style="display:none"><li role="option">Glim</li><li role="option">Vrask</li></ul>
  <div data-automation-id="errorMessage">Error: required</div>
</div>

<div data-automation-id="formField-sms" id="sms">
  <label data-automation-id="formLabel">I agree to receive text message job alerts*</label>
  <input type="checkbox" id="smsbox">
  <div data-automation-id="errorMessage">Error: required</div>
</div>

<button data-automation-id="pageFooterNextButton" id="next">Save and Continue</button>
<script>
  for (const [b, l] of [['srcbtn','srclist'], ['colbtn','collist']]) {
    const btn = document.getElementById(b), list = document.getElementById(l);
    btn.onclick = () => { list.style.display = 'block'; };
    list.querySelectorAll('li').forEach(li => li.onclick = () => {
      btn.innerText = li.innerText; list.style.display = 'none';
      const err = btn.parentElement.querySelector('[data-automation-id="errorMessage"]'); if (err) err.remove();
    });
  }
  document.getElementById('next').onclick = (ev) => {
    ev.target.dataset.clicks = String(Number(ev.target.dataset.clicks || 0) + 1);
    if (document.getElementById('srcbtn').innerText !== 'Select One')
      document.querySelector('[data-automation-id="progressBarActiveStep"]').innerText = 'My Experience';
  };
</script></body></html>"""


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(headless=True, channel="chrome")

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def setUp(self):
        self.ctx = self.browser.new_context()
        self.ctx.route("**/*", lambda r: r.abort() if not r.request.url.startswith("data:") else r.continue_())
        self.page = self.ctx.new_page()
        # No local model in tests: the engine must decide from rules + the page's own choices.
        self.p_ollama = patch.object(ollama_helper, "ask_ollama_question_fallback", return_value=None)
        self.p_ollama.start()
        self.filler = WorkdayFiller(QuestionEngine(), SelfHealer())
        self.report = {"fields_filled": [], "warnings": [], "errors": []}

    def tearDown(self):
        self.p_ollama.stop()
        self.ctx.close()


class WorkdayErrorAnswering(_Base):
    def test_answers_source_dropdown_from_real_choices(self):
        self.page.set_content(WD_PAGE)
        fixed = self.filler._answer_workday_field_errors(self.page, "Capital One", "Product Manager", self.report)
        self.assertEqual(self.page.inner_text("#srcbtn"), "LinkedIn")
        self.assertEqual(fixed, 1)  # only the source question; nonsense question and SMS opt-in untouched
        self.assertEqual(self.page.inner_text("#colbtn"), "Select One")
        self.assertFalse(self.page.is_checked("#smsbox"))
        self.assertTrue(any("How Did You Hear" in w for w in self.report["warnings"]))
        self.assertEqual(self.page.locator("[data-cr-fix], [data-cr-blocked]").count(), 0)  # no tracking tags left behind

    def test_unanswerable_question_is_left_for_human_and_menu_closed(self):
        self.page.set_content(WD_PAGE)
        self.filler._answer_workday_field_errors(self.page, "X", "Y", self.report)
        self.assertEqual(self.page.inner_text("#colbtn"), "Select One")

    def test_human_fix_in_place_is_noticed_and_save_clicked(self):
        self.page.set_content(WD_PAGE.replace('id="color"', 'id="color" hidden').replace('id="sms"', 'id="sms" hidden'))
        # The human picks an option 3 seconds into the wait and does NOT click Save and Continue.
        self.page.evaluate("setTimeout(() => { document.getElementById('srcbtn').click();"
                           " document.querySelectorAll('#srclist li')[1].click(); }, 3000)")
        self.filler._human_wait_budget = 30
        ok = self.filler._wait_for_human_or_step_advance(self.page, "My Information", self.report, max_wait_sec=30)
        self.assertTrue(ok)
        self.assertGreaterEqual(int(self.page.get_attribute("#next", "data-clicks") or 0), 1)
        self.assertEqual(self.page.inner_text("[data-automation-id='progressBarActiveStep']"), "My Experience")

    def test_wait_budget_is_shared_and_runs_out(self):
        self.page.set_content(WD_PAGE)
        self.filler._human_wait_budget = 3
        self.assertFalse(self.filler._wait_for_human_or_step_advance(self.page, "My Information", self.report, max_wait_sec=600))
        self.assertLess(self.filler._human_wait_budget, 1)
        # A second wait in the same application returns at once instead of waiting another 10 minutes.
        self.assertFalse(self.filler._wait_for_human_or_step_advance(self.page, "My Information", self.report, max_wait_sec=600))


# A Greenhouse-shaped single-page form after a rejected Submit.
GH_PAGE = """<!doctype html><html><body><form id="f" onsubmit="return false">
<div class="field" id="w1"><label>LinkedIn Profile*</label><input id="li" aria-invalid="true">
  <span class="field-error-msg">This field is required</span></div>
<div class="field" id="w2"><label>Are you legally authorized to work in the US?*</label>
  <select id="auth"><option value="">Select...</option><option>Yes</option><option>No</option></select>
  <span class="field-error-msg">This field is required</span></div>
<div class="field" id="w3"><label>Phone*</label><input id="ph" value="12" aria-invalid="true">
  <span class="field-error-msg">Invalid phone</span></div>
<button type="submit" id="submit_app">Submit Application</button></form>
<script>
document.getElementById('submit_app').onclick = (ev) => {
  ev.target.dataset.clicks = String(Number(ev.target.dataset.clicks || 0) + 1);
  if (document.getElementById('li').value && document.getElementById('auth').value)
    document.body.innerHTML = '<h1>Thank you for applying!</h1>';
};
</script></body></html>"""

import form_recovery  # noqa: E402
import playwright_fillers  # noqa: E402


class GenericFormRecovery(_Base):
    def test_only_empty_flagged_fields_are_tracked(self):
        self.page.set_content(GH_PAGE)
        keys = form_recovery.blocked_field_keys(self.page)
        self.assertEqual(len(keys), 2)  # LinkedIn + work authorization; the bad-format phone isn't tracked
        self.assertFalse(form_recovery.blocked_fields_filled(self.page, keys))
        self.page.fill("#li", "https://linkedin.com/in/x")
        self.assertFalse(form_recovery.blocked_fields_filled(self.page, keys))  # still one left
        self.page.select_option("#auth", "Yes")
        self.assertTrue(form_recovery.blocked_fields_filled(self.page, keys))

    def test_human_fix_triggers_submit(self):
        self.page.set_content(GH_PAGE)
        self.page.evaluate("setTimeout(() => { const i = document.getElementById('li'); i.value = 'https://linkedin.com/in/x';"
                           " const s = document.getElementById('auth'); s.value = 'Yes'; }, 3000)")
        eng = playwright_fillers.AutoApplierEngine.__new__(playwright_fillers.AutoApplierEngine)
        eng.headless, eng.dry_run = True, False
        eng.qe, eng.healer = QuestionEngine(), SelfHealer()
        report = {"status": "validation_blocked", "fields_filled": [], "warnings": [], "errors": [], "company": "X", "job_title": "Y", "ats": "greenhouse"}
        with patch.object(playwright_fillers, "_notify_needs_human"), \
             patch.object(playwright_fillers.AutoApplierEngine, "_flush_human_edits"), \
             patch.object(ollama_helper, "heal_unfilled_or_error_fields_with_vision", return_value=0):
            eng._wait_for_human_or_confirmation(self.page, report, max_wait_sec=25)
        self.assertEqual(report["status"], "submitted")
        self.assertIn("Thank you", self.page.inner_text("body"))


if __name__ == "__main__":
    unittest.main()
