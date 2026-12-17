"""
Browser tests for answering blocking form errors and noticing a human's fix.
Uses a local mock page in a headless Chrome with no network access, so it never touches a real site.
Run: .venv/bin/python -m unittest tests/test_error_answering.py -v
"""
import json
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


# A 3-step Workday wizard. Required dropdowns only show their error after Save and Continue, like the real thing.
# LAZY_OPTIONS: the source dropdown renders no options the first time it is opened.
WIZARD = """<!doctype html><html><body>
<div data-automation-id="progressBarActiveStep" id="step">My Information</div>
<div id="s1">
 <div data-automation-id="formField-source"><label data-automation-id="formLabel">How Did You Hear About Us?*</label>
  <button aria-haspopup="listbox" id="b1">Select One</button><ul id="l1" style="display:none"></ul></div>
</div>
<div id="s2" style="display:none">
 <div data-automation-id="formField-auth"><label data-automation-id="formLabel">Are you legally authorized to work in the United States?*</label>
  <button aria-haspopup="listbox" id="b2">Select One</button><ul id="l2" style="display:none"></ul></div>
</div>
<button data-automation-id="pageFooterNextButton" id="next">Save and Continue</button>
<script>
const OPTS = {l1: ['Company Website', 'LinkedIn', 'Other'], l2: ['Yes', 'No']};
const opened = {l1: 0, l2: 0};
for (const [b, l] of [['b1','l1'], ['b2','l2']]) {
  const btn = document.getElementById(b), list = document.getElementById(l);
  btn.onclick = () => {
    opened[l]++;
    list.innerHTML = '';
    const lazy = LAZY_OPTIONS && l === 'l1' && opened[l] === 1;
    if (!lazy) OPTS[l].forEach(t => { const li = document.createElement('li'); li.setAttribute('role','option'); li.innerText = t;
      li.onclick = () => { btn.innerText = t; list.style.display = 'none';
        const e = btn.parentElement.querySelector('[data-automation-id="errorMessage"]'); if (e) e.remove(); };
      list.appendChild(li); });
    list.style.display = 'block';
  };
}
const err = (btn) => { if (!btn.parentElement.querySelector('[data-automation-id="errorMessage"]')) {
  const d = document.createElement('div'); d.setAttribute('data-automation-id','errorMessage'); d.innerText = 'Error: required'; btn.parentElement.appendChild(d); } };
document.getElementById('next').onclick = () => {
  const step = document.getElementById('step');
  if (step.innerText === 'My Information') {
    const b = document.getElementById('b1'); if (b.innerText === 'Select One') return err(b);
    step.innerText = 'Application Questions 1 of 1'; s1.style.display = 'none'; s2.style.display = 'block';
  } else if (step.innerText.startsWith('Application Questions')) {
    const b = document.getElementById('b2'); if (b.innerText === 'Select One') return err(b);
    step.innerText = 'Review'; s2.style.display = 'none';
  } else if (step.innerText === 'Review') {
    document.body.innerHTML = '<h1>Application Submitted</h1>';
  }
};
</script></body></html>"""

WD_URL = "https://mock.wd1.myworkdayjobs.com/en-US/External/job/Remote/Test_R1"


class WorkdayWizardEndToEnd(_Base):
    def _run(self, lazy, vision_returns):
        html = WIZARD.replace("LAZY_OPTIONS", "true" if lazy else "false")
        self.ctx.unroute("**/*")
        self.ctx.route("**/*", lambda r: r.fulfill(status=200, content_type="text/html", body=html)
                       if r.request.url.startswith("https://mock.wd1") else r.abort())
        f = self.filler
        waits = []
        vision = iter(vision_returns)
        stubs = [
            patch.object(WorkdayFiller, "_is_url_already_applied", return_value=False),
            patch.object(WorkdayFiller, "_simulate_human_reading", return_value=None),
            patch.object(WorkdayFiller, "_is_authenticated", return_value=True),
            patch.object(WorkdayFiller, "_load_phase7_roles", return_value={}),
            patch.object(WorkdayFiller, "_fill_step_my_info", return_value=None),
            patch.object(WorkdayFiller, "_fill_generic_questionnaire_step", return_value=None),
            patch.object(WorkdayFiller, "_record_workday_application_success", return_value=None),
            patch.object(WorkdayFiller, "_is_workday_submitted",
                         new=lambda self_, page, url=None, job_title=None: page.locator("h1:has-text('Application Submitted')").count() > 0),
            patch.object(WorkdayFiller, "_wait_for_human_or_step_advance",
                         new=lambda self_, *a, **k: waits.append(a[1]) or False),
            patch.object(ollama_helper, "heal_unfilled_or_error_fields_with_vision",
                         new=lambda *a, **k: next(vision, 0)),
            patch.object(ollama_helper, "diagnose_blocking_error_with_vision", return_value={}),
        ]
        for st in stubs:
            st.start()
        try:
            f.fill_workday(self.page, WD_URL, "Capital One", "Product Manager", "", self.report, dry_run=False)
        finally:
            for st in stubs:
                st.stop()
        return waits

    def test_answers_each_step_and_submits_without_waiting_on_human(self):
        waits = self._run(lazy=False, vision_returns=[])
        self.assertEqual(self.report["status"], "submitted", self.report)
        self.assertEqual(waits, [])
        answered = [x["value"] for x in self.report["fields_filled"] if x.get("type") == "error_answer"]
        self.assertEqual(answered, ["LinkedIn", "Yes"])

    def test_answer_on_third_try_still_clicks_save(self):
        # First pass: options not loaded yet and vision claims a fix that didn't happen; the answer lands on the retry.
        waits = self._run(lazy=True, vision_returns=[1])
        self.assertEqual(self.report["status"], "submitted", self.report)
        self.assertEqual(waits, [], "fell into the human wait after answering the field itself")



class ReviewFindings(_Base):
    """Regression tests for the issues the independent review found."""

    def _engine(self):
        eng = playwright_fillers.AutoApplierEngine.__new__(playwright_fillers.AutoApplierEngine)
        eng.headless, eng.dry_run = True, False
        eng.qe, eng.healer = QuestionEngine(), SelfHealer()
        return eng

    def _wait(self, secs):
        report = {"status": "validation_blocked", "fields_filled": [], "warnings": [], "errors": [], "company": "X", "job_title": "Y", "ats": "greenhouse"}
        with patch.object(playwright_fillers, "_notify_needs_human"), \
             patch.object(playwright_fillers.AutoApplierEngine, "_flush_human_edits"), \
             patch.object(ollama_helper, "heal_unfilled_or_error_fields_with_vision", return_value=0):
            self._engine()._wait_for_human_or_confirmation(self.page, report, max_wait_sec=secs)
        return report

    def test_no_submit_while_person_is_still_typing(self):
        self.page.set_content(GH_PAGE)
        # Select answered; the person types into LinkedIn in bursts and never leaves the box.
        self.page.evaluate("""() => { document.getElementById('auth').value = 'Yes';
            const i = document.getElementById('li'); i.focus();
            setTimeout(() => { i.value = 'https://lin'; }, 1500);
            setTimeout(() => { i.value = 'https://linkedin.com/in/x'; }, 4000); }""")
        report = self._wait(10)
        self.assertNotEqual(report["status"], "submitted")
        self.assertIsNone(self.page.get_attribute("#submit_app", "data-clicks"))

    def test_submits_once_person_leaves_the_box(self):
        self.page.set_content(GH_PAGE)
        self.page.evaluate("""() => { document.getElementById('auth').value = 'Yes';
            const i = document.getElementById('li'); i.focus();
            setTimeout(() => { i.value = 'https://linkedin.com/in/x'; }, 1500);
            setTimeout(() => { i.blur(); }, 3000); }""")
        self.assertEqual(self._wait(20)["status"], "submitted")

    def test_workday_search_text_alone_is_not_an_answer(self):
        self.page.set_content("""<div data-automation-id="formField-source"><label data-automation-id="formLabel">How Did You Hear About Us?*</label>
            <div data-automation-id="multiSelectContainer"><input id="q" value="Linked"></div>
            <span data-automation-id="promptIcon"></span><div data-automation-id="errorMessage">Error</div></div>""")
        self.assertFalse(self.filler._workday_fields_filled(self.page, ["How Did You Hear About Us?"]))
        keys = form_recovery.blocked_field_keys(self.page)
        self.assertEqual(len(keys), 1)
        self.assertFalse(form_recovery.blocked_fields_state(self.page, keys).get("filled"))

    def test_rules_first_then_local_model(self):
        f = self.filler
        opts = ["I will require sponsorship now or later", "I will not need sponsorship"]
        # 1. Rule answer matches a choice: used as is, model never asked
        with patch.object(ollama_helper, "ask_ollama_question_fallback") as ol, \
             patch.object(f.qe, "answer_question", return_value="Yes"):
            self.assertEqual(f._choose_answer("Q?", "select", ["Yes", "No"], "C", "T"), "Yes")
            self.assertEqual(ol.call_count, 0)
        # 2. Rule says "No" but the page words it differently: the model maps the rule's answer, told what it is
        with patch.object(ollama_helper, "ask_ollama_question_fallback", return_value="I will not need sponsorship") as ol, \
             patch.object(f.qe, "answer_question", return_value="No"):
            self.assertEqual(f._choose_answer("Will you require sponsorship?", "select", opts, "C", "T"), "I will not need sponsorship")
            self.assertIn("The candidate's answer is: No", ol.call_args.kwargs["label"])
        # 3. Rules have nothing / declined: the model answers from the page's choices
        for declined in (None, "", "__NEEDS_LIVE_OPTIONS__", "Not applicable"):
            with patch.object(ollama_helper, "ask_ollama_question_fallback", return_value="No"), \
                 patch.object(f.qe, "answer_question", return_value=declined):
                self.assertEqual(f._choose_answer("Preferred shift?", "select", ["Yes", "No"], "C", "T"), "No", declined)
        # the model's pick must be a real choice
        with patch.object(ollama_helper, "ask_ollama_question_fallback", return_value="Maybe"), \
             patch.object(f.qe, "answer_question", return_value=None):
            self.assertIsNone(f._choose_answer("Preferred shift?", "select", ["Yes", "No"], "C", "T"))
        # text: rule answer used; nothing from rules -> model's short answer; rule's "Not applicable" kept if model has none
        with patch.object(ollama_helper, "ask_ollama_question_fallback", return_value="Austin, TX"), \
             patch.object(f.qe, "answer_question", return_value=None):
            self.assertEqual(f._choose_answer("Current city", "text", [], "C", "T"), "Austin, TX")
        with patch.object(ollama_helper, "ask_ollama_question_fallback", return_value=None), \
             patch.object(f.qe, "answer_question", return_value="Not applicable"):
            self.assertEqual(f._choose_answer("If yes, please specify", "text", [], "C", "T"), "Not applicable")

    def test_radio_clicks_exact_option_not_a_lookalike_label(self):
        self.page.set_content("""<div data-automation-id="formField-q">
            <label data-automation-id="formLabel" for="r0">Do you know anyone at the company? Answer No if unsure*</label>
            <input type="radio" name="q" id="r0"><label for="r0">I know someone</label>
            <input type="radio" name="q" id="r1"><label for="r1">No</label>
            <div data-automation-id="errorMessage">Error: required</div></div>""")
        with patch.object(self.filler.qe, "answer_question", return_value="No"):
            fixed = self.filler._answer_workday_field_errors(self.page, "C", "T", self.report)
        self.assertEqual(fixed, 1)
        self.assertTrue(self.page.is_checked("#r1"))
        self.assertFalse(self.page.is_checked("#r0"))



def _queue_block():
    with open(os.path.join(REPO_ROOT, "static", "index.html"), encoding="utf-8") as fh:
        html = fh.read()
    a = html.index("    // BEGIN batch-queue")
    b = html.index("    // END batch-queue")
    block = html[a:b]
    # time-scale for the test: 5-minute resume timeout -> 1.5 s, 4-7 s gap -> 50 ms
    assert "300000" in block and "(4 + Math.random() * 3) * 1000" in block
    return block.replace("300000", "1500").replace("(4 + Math.random() * 3) * 1000", "50")


QUEUE_HARNESS = """<!doctype html><html><body><button id="runBatchQueueBtn">Run queue</button><div id="out"></div>
<script>
// Fake jobs: resume time (ms) per job; null = Gemini never answers (timeout); 'fail' = extension error.
const PLAN = __PLAN__;
const state = { jobs: PLAN.map((p, i) => ({ dedup_key: 'k' + i, company: 'Co' + i, title: 'T' + i, resume_catered: p.catered ? 1 : 0 })) };
const log = []; let gem = 0, maxGem = 0, app = 0, maxApp = 0, overlap = 0; const geminiCalls = {};
function getBatchQueueCandidateJobs() { return state.jobs.slice(); }
function updateBatchQueueCounter() {}
function triggerCaterResume(key, autoApplyAfter) {
  if (autoApplyAfter) log.push('BAD autoApplyAfter for ' + key);
  const i = Number(key.slice(1)); geminiCalls[key] = (geminiCalls[key] || 0) + 1;
  const p = PLAN[i]; const ms = geminiCalls[key] > 1 && p.second !== undefined ? p.second : p.resume;
  gem++; maxGem = Math.max(maxGem, gem); if (app > 0) overlap++;
  log.push('gem-start ' + key);
  if (ms === null) { setTimeout(() => { gem--; }, 1500); return; }   // never answers; gemini tab gives up
  setTimeout(() => {
    gem--;
    if (ms !== 'fail') { state.jobs[i].resume_catered = 1; log.push('gem-done ' + key); }
    const r = window._batchQueueResolvers && window._batchQueueResolvers[key]; if (r) r();
  }, ms === 'fail' ? 50 : ms);
}
async function executePlaywrightAutoApply(key) {
  app++; maxApp = Math.max(maxApp, app); log.push('apply-start ' + key);
  await new Promise(r => setTimeout(r, PLAN[Number(key.slice(1))].apply));
  app--; log.push('apply-done ' + key);
  return { report: { status: PLAN[Number(key.slice(1))].status || 'submitted' } };
}
__BLOCK__
runBatchAutoApplyQueue().then(() => {
  document.getElementById('out').setAttribute('data-result', JSON.stringify({ log, maxGem, maxApp, overlap, geminiCalls,
    btn: document.getElementById('runBatchQueueBtn').textContent, running: window._batchQueueRunning }));
});
</script></body></html>"""


class BatchQueuePipeline(_Base):
    def _run(self, plan, timeout_s=30):
        html = QUEUE_HARNESS.replace("__PLAN__", json.dumps(plan)).replace("__BLOCK__", _queue_block())
        self.page.set_content(html)
        self.page.wait_for_selector("#out[data-result]", state="attached", timeout=timeout_s * 1000)
        return json.loads(self.page.get_attribute("#out", "data-result"))

    def test_overlaps_resume_with_apply_one_at_a_time(self):
        plan = [{"resume": 300, "apply": 600}, {"resume": 300, "apply": 600}, {"resume": 300, "apply": 600}, {"catered": True, "apply": 200}]
        r = self._run(plan)
        self.assertEqual(r["maxGem"], 1, r["log"])      # never two resumes being written
        self.assertEqual(r["maxApp"], 1, r["log"])      # never two applications
        L = r["log"]
        for k, nxt in (("k0", "k1"), ("k1", "k2")):  # the next resume is written during this application
            self.assertLess(L.index("apply-start " + k), L.index("gem-done " + nxt), L)
            self.assertLess(L.index("gem-done " + nxt), L.index("apply-done " + k), L)
        self.assertNotIn("BAD", " ".join(r["log"]))
        self.assertEqual([x for x in r["log"] if x.startswith("apply-start")], ["apply-start k0", "apply-start k1", "apply-start k2", "apply-start k3"])
        for k in ("k0", "k1", "k2"):  # each job applies only after its own resume is done
            self.assertLess(r["log"].index("gem-done " + k), r["log"].index("apply-start " + k))
        self.assertIn("4 submitted", r["btn"]); self.assertFalse(r["running"])

    def test_timeout_and_error_retry_at_end_then_counted(self):
        plan = [{"resume": None, "second": 200, "apply": 100},       # Gemini hangs first time, works on retry
                {"resume": "fail", "second": "fail", "apply": 100},   # extension error twice -> counted as failed
                {"resume": 100, "apply": 100, "status": "validation_blocked"}]
        r = self._run(plan)
        self.assertEqual(r["geminiCalls"], {"k0": 2, "k1": 2, "k2": 1})
        self.assertIn("apply-start k0", r["log"]); self.assertNotIn("apply-start k1", r["log"])
        self.assertIn("1 submitted", r["btn"]); self.assertIn("1 need you", r["btn"]); self.assertIn("1 resume failed", r["btn"])
        self.assertEqual(r["maxApp"], 1)


if __name__ == "__main__":
    unittest.main()
