"""
Permanent Golden Regression Suite for Career Radar & Auto-Applier.
Hermetic: all sockets are blocked, GEMINI_API_KEY is cleared, Ollama is stubbed, and the
DB / ledger / run history / Workday vault / qa_memory paths point at a temp directory,
so tests can never read or write your live files.

Run anytime before shipping Q&A or filler changes:
    .venv/bin/python -m unittest tests/test_golden_qa.py -v
"""
import json
import os
os.environ["CR_SCREEN_GATE"] = "0"  # hermetic: never call the local screening model
import shutil
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APPLIER_DIR = os.path.join(REPO_ROOT, "auto_applier")
for _p in (REPO_ROOT, APPLIER_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import database as db
import discovered_targets
import apply_events
import correspondence
import metrics
import ollama_helper
from question_engine import QuestionEngine
from playwright_fillers import AutoApplierEngine
from self_healer import SelfHealer
from json_store import atomic_write_json, load_json


class _FakeLocator:
    def __init__(self, count_val=0, text_val=""):
        self._count = count_val
        self._text = text_val

    def count(self):
        return self._count

    def inner_text(self):
        return self._text


class _FakePage:
    def __init__(self, url: str, body_text: str, has_active_form: bool = False, has_success_sel: bool = False):
        self.url = url
        self._body = body_text
        self._has_form = has_active_form
        self._has_success_sel = has_success_sel

    def locator(self, selector: str):
        if selector == "body":
            return _FakeLocator(1, self._body)
        if "thankYouMessage" in selector or "application-form-success" in selector:
            return _FakeLocator(1 if self._has_success_sel else 0)
        if "ashby-application-form-submit-button" in selector or "button[type='submit']" in selector:
            return _FakeLocator(1 if self._has_form else 0)
        return _FakeLocator(0)


class _ComboLoc:
    """Minimal Playwright locator stand-in for SelfHealer.fill_react_combobox."""
    first = property(lambda self: self)

    def __init__(self, n=1):
        self._n = n

    def count(self):
        return self._n

    def bounding_box(self, timeout=None):
        return None

    def __getattr__(self, name):  # click, press, fill, press_sequentially, scroll_into_view_if_needed ...
        return lambda *a, **k: None


class _ComboPage:
    """Fake page whose open combobox menu shows `options`."""

    def __init__(self, options):
        self._options = options
        self.mouse = _ComboLoc()

    def locator(self, selector):
        return _ComboLoc(0 if "data-agy-opt-target" in selector else 1)

    def wait_for_timeout(self, ms):
        pass

    def evaluate(self, js, arg=None):
        if isinstance(arg, dict):
            return {"inShadow": False}
        if isinstance(arg, str) and ".select__option" in arg:
            return list(self._options)
        return None


class _HumanEditPage:
    def __init__(self, edits):
        self._edits = edits

    def evaluate(self, js, arg=None):
        return self._edits


class TestGoldenQAAndPlumbing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        tmp = cls._tmp.name
        # Work on a COPY of qa_memory.json so learned answers behave as in production but are never written back.
        mem_copy = os.path.join(tmp, "qa_memory.json")
        live_mem = os.path.join(APPLIER_DIR, "qa_memory.json")
        if os.path.exists(live_mem):
            shutil.copy(live_mem, mem_copy)
        else:
            with open(mem_copy, "w", encoding="utf-8") as f:
                json.dump({"version": "1.0", "learned_answers": {}}, f)
        led = os.path.join(tmp, "applied_jobs_ledger.json")
        cls._patchers = [
            patch.object(ollama_helper, "ensure_ollama_running", return_value=False),
            patch.dict(os.environ, {"GEMINI_API_KEY": ""}),
            patch.object(socket.socket, "connect", side_effect=OSError("network disabled in golden tests")),
            patch.object(db, "DB_PATH", os.path.join(tmp, "nonexistent.db")),
            patch.object(db, "LEDGER_JSON_PATH", led),
            patch.object(db, "LEDGER_BAK_PATH", led + ".bak"),
            patch.object(db, "LEDGER_LOCK_PATH", led + ".lock"),
            patch.object(db, "RUN_HISTORY_JSON_PATH", os.path.join(tmp, "run_history.json")),
            patch.object(db, "WORKDAY_ACCOUNTS_JSON_PATH", os.path.join(tmp, "workday_accounts.json")),
            patch.object(discovered_targets, "PATH", os.path.join(tmp, "discovered_targets.json")),
            patch.object(apply_events, "PATH", os.path.join(tmp, "apply_events.jsonl")),
            patch.object(__import__("question_engine"), "LEDGER_PATH", os.path.join(tmp, "applied_jobs_ledger.json")),
        ]
        for p in cls._patchers:
            p.start()
        cls.qe = QuestionEngine(memory_path=mem_copy)

    @classmethod
    def tearDownClass(cls):
        for p in reversed(cls._patchers):
            p.stop()
        cls._tmp.cleanup()

    # --- 1. LivaNova Confidentiality Agreement vs. Prior-Employer Non-Compete ---
    def test_livanova_confidentiality_agreement_picks_i_agree(self):
        opts = [
            "I AGREE - By clicking 'I agree' to this Confidentiality Agreement, you agree to comply with these terms and are providing your electronic signature",
            "I DO NOT AGREE - By clicking 'I do not agree' to this Confidentiality Agreement, you do not wish to comply to these terms and will not be providing your electronic signature",
        ]
        ans = self.qe.answer_question(
            label="Please specify if you agree to the Confidentiality Agreement*",
            field_type="select",
            options=opts,
            company="LivaNova",
            job_title="Senior Product Manager",
            required=True,
            field_name="formField-8657158304940164d3cd5075f8011ea0",
        )
        self.assertIsNotNone(ans)
        self.assertTrue(ans.startswith("I AGREE"), f"Expected 'I AGREE...', got: {ans!r}")
        self.assertNotIn("DO NOT AGREE", ans.upper())

    def test_prior_employer_non_compete_still_returns_no(self):
        # Medtronic & Genworth prior-employer restrictive covenant questions MUST still return No
        for label in (
            "Do you have a confidentiality obligation, non-compete clause or any other contractual obligation?",
            "Do you have an agreement in place with a current or former employer that would prevent you from working?",
        ):
            ans = self.qe.answer_question(
                label=label,
                field_type="select",
                options=["Yes", "No"],
                company="Medtronic",
                job_title="Sr. Program Manager",
                required=True,
            )
            self.assertEqual(ans, "No", f"Failed on prior-employer restriction: {label}")

    # --- 2. Combined Race+Ethnicity vs. Pure Binary Hispanic/Latino (expected values come from the profile) ---
    def test_combined_ethnicity_picks_profile_race(self):
        opts = [
            "American Indian or Alaska Native (Not Hispanic or Latino) (United States of America)",
            "Asian (Not Hispanic or Latino) (United States of America)",
            "Black or African American (Not Hispanic or Latino) (United States of America)",
            "Hispanic or Latino (United States of America)",
            "Native Hawaiian or Other Pacific Islander (Not Hispanic or Latino) (United States of America)",
            "Two or More Races (Not Hispanic or Latino) (United States of America)",
            "White (Not Hispanic or Latino) (United States of America)",
        ]
        ans = self.qe.answer_question(
            label="Please select the ethnicity which most accurately describes how you identify yourself",
            field_type="select",
            options=opts,
            company="Genworth Financial",
            job_title="Senior Product Manager, Strategic Initiatives",
            required=True,
            field_name="formField-ethnicity",
        )
        race = self.qe.profile["eeo_demographics"]["race"].lower()
        expected = next(o for o in opts if o.lower().startswith(race))
        self.assertEqual(ans, expected)

    def test_pure_binary_ethnicity_follows_profile(self):
        opts = ["Hispanic or Latino", "Not Hispanic or Latino", "Decline to self-identify"]
        ans = self.qe.answer_question(
            label="Ethnicity*",
            field_type="select",
            options=opts,
            company="Acme Corp",
            required=True,
        )
        hv = self.qe.profile["eeo_demographics"]["hispanic_ethnicity"].strip().lower()
        not_hisp = hv.startswith("no") or "not" in hv
        self.assertEqual(ans, "Not Hispanic or Latino" if not_hisp else "Hispanic or Latino")

    # --- 3. Western Digital Experience-Level Dropdowns ---
    def test_western_digital_leadership_and_change_management_scales(self):
        exec_opts = [
            "I have not had significant exposure to executive stakeholder management",
            "I have occasionally presented to senior stakeholders with manager support",
            "I have regularly influenced executive leadership and driven critical cross-functional decisions without direct authority",
        ]
        ans_exec = self.qe.answer_question(
            label="Describe your experience influencing executive leadership and driving critical decisions without direct reporting authority. Which best describes your track record?",
            field_type="select",
            options=exec_opts,
            company="Western Digital",
            job_title="Supply Chain Program Manager",
            required=True,
        )
        self.assertIn("regularly influenced executive leadership", ans_exec.lower())

        cm_opts = [
            "I have no experience with organizational change management",
            "I have participated in change initiatives but have not led the change management strategy",
            "I have led end-to-end organizational change management and driven user adoption across multiple teams",
        ]
        ans_cm = self.qe.answer_question(
            label="What is your experience with organizational change management and driving user adoption of new processes, tools, or ways of working?",
            field_type="select",
            options=cm_opts,
            company="Western Digital",
            job_title="Supply Chain Program Manager",
            required=True,
        )
        self.assertIn("led end-to-end organizational change management", ans_cm.lower())

    # --- 4. CACI Workday Websites -> URL* ---
    def test_caci_workday_url_field_returns_valid_url_not_no(self):
        ans_req = self.qe.answer_question(
            label="URL*",
            field_type="text",
            options=[],
            company="CACI",
            job_title="Product Manager",
            required=True,
            field_name="webAddress-461--url",
        )
        self.assertIsNotNone(ans_req)
        self.assertTrue(ans_req.startswith("https://"), f"Expected https:// URL, got: {ans_req!r}")

        ans_opt = self.qe.answer_question(
            label="URL",
            field_type="text",
            options=[],
            company="CACI",
            job_title="Product Manager",
            required=False,
            field_name="webAddress-461--url",
        )
        self.assertEqual(ans_opt, "")

    # --- 5. Core Compliance Invariants (RTX, Medtronic, WD, Ashby) ---
    def test_core_compliance_invariants(self):
        self.assertEqual(
            self.qe.answer_question("Are you legally authorized to work in the United States?*", "select", ["Yes", "No"], required=True),
            "Yes",
        )
        self.assertEqual(
            self.qe.answer_question("Will you now or in the future require sponsorship for employment visa status?*", "select", ["Yes", "No"], required=True),
            "No",
        )
        self.assertEqual(
            self.qe.answer_question("Are you a citizen of the United States?*", "select", ["Yes", "No"], required=True),
            "Yes",
        )
        self.assertEqual(
            self.qe.answer_question("Are you 18 years of age or older?*", "select", ["Yes", "No"], required=True),
            "Yes",
        )
        self.assertEqual(
            self.qe.answer_question("Have you or your spouse previously worked for KPMG?*", "select", ["Yes", "No"], required=True),
            "No",
        )
        self.assertEqual(
            self.qe.answer_question("Are you a CURRENT U.S. federal government civilian or military employee?*", "select", ["Yes", "No"], required=True),
            "No",
        )
        # EEO answers must follow the profile (expected values are derived, never hard-coded here).
        import persona
        vet_opts = ["I identify as one or more of the classifications of protected veteran", "I am not a protected veteran", "I don't wish to answer"]
        not_vet = "not" in self.qe.profile["eeo_demographics"]["veteran_status"].lower()
        self.assertEqual(
            self.qe.answer_question(
                "Please select the veteran status which most accurately describes how you identify yourself",
                "select", vet_opts, required=True,
            ),
            vet_opts[1] if not_vet else vet_opts[0],
        )
        dis_opts = ["Yes, I have a disability, or have had one in the past.", "No, I do not have a disability", "I do not wish to answer"]
        self.assertEqual(
            self.qe.answer_question(
                "Do you have (or have a history/record of having) a disability?",
                "select", dis_opts, required=True,
            ),
            dis_opts[0] if persona.has_disability() else dis_opts[1],
        )

    # --- 6. qwen2.5:3b Output-Type Validator Guardrails ---
    def test_ollama_fallback_output_validation(self):
        self.assertFalse(ollama_helper._validate_fallback_value("URL*", "text", "No", field_name="webAddress-461--url"))
        self.assertTrue(ollama_helper._validate_fallback_value("URL*", "text", "https://www.linkedin.com/in/example-user", field_name="webAddress-461--url"))
        consent_opts = ["I AGREE to these terms", "I DO NOT AGREE to these terms"]
        self.assertFalse(ollama_helper._validate_fallback_value("Confidentiality Agreement", "select", "I DO NOT AGREE to these terms", options=consent_opts))
        self.assertTrue(ollama_helper._validate_fallback_value("Confidentiality Agreement", "select", "I AGREE to these terms", options=consent_opts))
        exp_opts = ["I have not had significant exposure", "I have regularly led executive reviews"]
        self.assertFalse(ollama_helper._validate_fallback_value("Executive leadership", "select", "I have not had significant exposure", options=exp_opts))
        self.assertTrue(ollama_helper._validate_fallback_value("Executive leadership", "select", "I have regularly led executive reviews", options=exp_opts))

    # --- 7. qa_memory.json Poisoning Protection ---
    def test_record_learned_answer_blocks_poison_and_ollama_fallbacks(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            mem_path = os.path.join(tmpdir, "qa_memory.json")
            with open(mem_path, "w", encoding="utf-8") as f:
                json.dump({"version": "1.0", "learned_answers": {}}, f)
            qe_tmp = QuestionEngine(memory_path=mem_path)

            # 1. Must refuse when _last_answer_source == "ollama_fallback"
            qe_tmp._last_answer_source = "ollama_fallback"
            qe_tmp.record_learned_answer("Some custom question", "Some guess", company="Acme")
            self.assertEqual(len(qe_tmp.memory["learned_answers"]), 0)

            # 2. Must refuse poisoned values even if deterministic
            qe_tmp._last_answer_source = "deterministic"
            qe_tmp.record_learned_answer("Please specify if you agree to Confidentiality Agreement", "I DO NOT AGREE", company="LivaNova")
            qe_tmp.record_learned_answer("URL", "No", company="CACI")
            qe_tmp.record_learned_answer("Prefix", "United States of America (+1)", company="RTX")
            qe_tmp.record_learned_answer("Suffix", "Sr.", company="RTX")
            qe_tmp.record_learned_answer("Please select your ethnicity", "American Indian or Alaska Native (Not Hispanic or Latino)", company="Genworth")
            qe_tmp.record_learned_answer("Executive leadership experience", "I have not had significant exposure to executive stakeholder management", company="WD")
            self.assertEqual(len(qe_tmp.memory["learned_answers"]), 0)

    # --- 8. Ashby Submission Confirmation Detection (Veho & Temporal) ---
    def test_check_is_submitted_detects_veho_and_temporal_ashby_confirmations(self):
        veho_page = _FakePage(
            url="https://jobs.ashbyhq.com/veho-tech-inc/a78d9aad-1b99-4409-aa24-af923fa84457/application",
            body_text="Senior Operations Manager\nSuccess\nPackage received. Your application is in transit and on its way to our team.",
            has_active_form=False,
        )
        self.assertTrue(AutoApplierEngine._check_is_submitted(veho_page))

        temporal_page = _FakePage(
            url="https://jobs.ashbyhq.com/temporal/0f368e95-bd64-45ab-b72d-2e77d469cc0e/application",
            body_text="Staff Product Manager\nSuccess\nYour application was submitted successfully.",
            has_active_form=False,
        )
        self.assertTrue(AutoApplierEngine._check_is_submitted(temporal_page))

        unsubmitted_page = _FakePage(
            url="https://jobs.ashbyhq.com/temporal/0f368e95-bd64-45ab-b72d-2e77d469cc0e/application",
            body_text="Staff Product Manager\nName*\nEmail*\nSubmit Application",
            has_active_form=True,
        )
        self.assertFalse(AutoApplierEngine._check_is_submitted(unsubmitted_page))

    # --- 9. Req-ID-Aware Duplicate Blocking ---
    def test_req_id_aware_dedup_guard(self):
        # Fixture ledger (temp paths from setUpClass) instead of the live ledger.
        db.record_job_in_persistent_ledger(
            "LivaNova", "Senior Product Manager",
            "https://livanova.wd5.myworkdayjobs.com/en-US/Search/job/Arvada-Colorado-US/Senior-Product-Manager_JR-14924", "APPLIED")
        db.record_job_in_persistent_ledger(
            "Veho", "Senior Operations Manager, Ground Operations",
            "https://jobs.ashbyhq.com/veho-tech-inc/a78d9aad-1b99-4409-aa24-af923fa84457/application", "APPLIED")
        db.record_job_in_persistent_ledger(
            "Temporal", "Staff Product Manager, Agent Actions & Policy",
            "https://jobs.ashbyhq.com/temporal/0f368e95-bd64-45ab-b72d-2e77d469cc0e/application", "APPLIED")
        # Same Workday Req ID with tracking query params -> BLOCK
        self.assertTrue(
            db.is_already_applied(
                company="LivaNova",
                title="Senior Product Manager",
                url="https://livanova.wd5.myworkdayjobs.com/en-US/Search/job/Arvada-Colorado-US/Senior-Product-Manager_JR-14924?utm_source=test",
            )["applied"]
        )
        # Distinct Workday Req ID at SAME company with IDENTICAL title -> ALLOW
        self.assertFalse(
            db.is_already_applied(
                company="LivaNova",
                title="Senior Product Manager",
                url="https://livanova.wd5.myworkdayjobs.com/en-US/Search/job/Houston-TX/Senior-Product-Manager_JR-99999",
            )["applied"]
        )
        # Reconciled Veho & Temporal -> BLOCK
        self.assertTrue(
            db.is_already_applied(
                company="Veho",
                title="Senior Operations Manager, Ground Operations",
                url="https://jobs.ashbyhq.com/veho-tech-inc/a78d9aad-1b99-4409-aa24-af923fa84457",
            )["applied"]
        )
        self.assertTrue(
            db.is_already_applied(
                company="Temporal",
                title="Staff Product Manager, Agent Actions & Policy",
                url="https://jobs.ashbyhq.com/temporal/0f368e95-bd64-45ab-b72d-2e77d469cc0e",
            )["applied"]
        )

    def test_catering_or_hiding_second_req_does_not_overwrite_applied_norm_key(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            led_path = os.path.join(tmpdir, "applied_jobs_ledger.json")
            bak_path = led_path + ".bak"
            lock_path = led_path + ".lock"
            with patch.object(db, "LEDGER_JSON_PATH", led_path), \
                 patch.object(db, "LEDGER_BAK_PATH", bak_path), \
                 patch.object(db, "LEDGER_LOCK_PATH", lock_path), \
                 patch.object(db, "DB_PATH", os.path.join(tmpdir, "nonexistent.db")):
                url_req1 = "https://livanova.wd5.myworkdayjobs.com/en-US/Search/job/Arvada-Colorado-US/Senior-Product-Manager_JR-14924"
                url_req2 = "https://livanova.wd5.myworkdayjobs.com/en-US/Search/job/Houston-Texas-US/Senior-Product-Manager_JR-99999"
                # 1. Req 1 is APPLIED
                db.record_job_in_persistent_ledger("LivaNova", "Senior Product Manager", url_req1, "APPLIED", resume_catered=1)
                # 2. User caters resume (status=NEW, resume_catered=1) or hides Req 2 with identical company+title
                db.record_job_in_persistent_ledger("LivaNova", "Senior Product Manager", url_req2, "NEW", resume_catered=1)
                db.record_job_in_persistent_ledger("LivaNova", "Senior Product Manager", url_req2, "HIDDEN", resume_catered=1)
                # 3. Req 1 MUST stay APPLIED, and Req 2 MUST NOT be overwritten into APPLIED!
                self.assertTrue(db.is_already_applied("LivaNova", "Senior Product Manager", url_req1)["applied"])
                self.assertFalse(db.is_already_applied("LivaNova", "Senior Product Manager", url_req2)["applied"])

    # --- 10. A3: over-broad conflict-of-interest substrings must not answer real experience questions "No" ---
    def test_conflict_rules_do_not_swallow_experience_questions(self):
        cases = [
            ("Do you have experience related to Lean Six Sigma?", "Yes"),
            ("Have you applied Lean Six Sigma methods in a manufacturing environment?", "Yes"),
            ("Have you led a process improvement project in the last 3 years?", "Yes"),
            ("Have you built KPI snapshot dashboards for executives?", "Yes"),
            # genuine conflict / WOTC questions must stay "No"
            ("Are you related to anyone currently employed by Acme?", "No"),
            ("Are you related to a current Acme employee?", "No"),
            ("Have you previously applied to Acme?", "No"),
            ("Have you been employed by Acme in the last 3 years?", "No"),
            ("3) Are you currently, or within the last three (3) years, have you been: An empl", "No"),
            ("Is your family receiving SNAP benefits (food stamps)?", "No"),
            ("Do you have a work history with Acme?", "No"),
        ]
        for label, expected in cases:
            ans = self.qe.answer_question(label=label, field_type="select", options=["Yes", "No"],
                                          company="Acme", job_title="Program Manager", required=True)
            self.assertEqual(ans, expected, f"{label!r}")

    # --- 11. A1: corrections typed during staged review are saved even right after an Ollama answer ---
    def test_human_edits_saved_after_ollama_answer(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            mem_path = os.path.join(tmpdir, "qa_memory.json")
            with open(mem_path, "w", encoding="utf-8") as f:
                json.dump({"version": "1.0", "learned_answers": {}}, f)
            eng = AutoApplierEngine.__new__(AutoApplierEngine)
            eng.qe = QuestionEngine(memory_path=mem_path)
            eng.qe._last_answer_source = "ollama_fallback"
            page = _HumanEditPage([{"label": "Preferred working hours", "value": "Flexible, core hours 9-5 CT", "field_type": "text"}])
            eng._flush_human_edits(page, {"company": "Acme"})
            self.assertEqual(len(eng.qe.memory["learned_answers"]), 1)
            self.assertEqual(eng.qe._last_answer_source, "ollama_fallback")  # restored afterwards

    # --- 12. A2: combobox values picked by a fallback guess are flagged so they are never learned ---
    def test_combobox_guess_is_flagged(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            healer = SelfHealer(ledger_path=os.path.join(tmpdir, "healing.json"))
            ok, chosen, _ = healer.fill_react_combobox(
                _ComboPage(["Alpha option", "Beta option"]), "#q", target_text="", company="Acme",
                field_label="Zqx unusual internal routing preference")
            self.assertTrue(ok)
            self.assertTrue(healer.last_pick_was_guess, f"guessed {chosen!r} but not flagged")

            # A rule-based answer is not a guess.
            ok2, chosen2, _ = healer.fill_react_combobox(
                _ComboPage(["Yes", "No"]), "#q", target_text="Yes", company="Acme",
                field_label="Are you legally authorized to work in the United States?")
            self.assertTrue(ok2)
            self.assertEqual(chosen2, "Yes")
            self.assertFalse(healer.last_pick_was_guess)

    # --- 13. A4: state files are written atomically, keep a .bak, and a corrupt file is preserved ---
    def test_atomic_json_store_recovers_from_corruption(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            mem_path = os.path.join(tmpdir, "qa_memory.json")
            qe = QuestionEngine(memory_path=mem_path)
            qe.memory["learned_answers"]["k1"] = {"answer": "v1"}
            qe.save_memory()
            qe.memory["learned_answers"]["k2"] = {"answer": "v2"}
            qe.save_memory()
            self.assertTrue(os.path.exists(mem_path + ".bak"))
            self.assertFalse([f for f in os.listdir(tmpdir) if ".tmp." in f], "temp file left behind")

            with open(mem_path, "w") as f:
                f.write('{"version": "1.0", "learned_answ')  # simulated crash mid-write
            qe2 = QuestionEngine(memory_path=mem_path)
            self.assertIn("k1", qe2.memory["learned_answers"])  # recovered from .bak
            self.assertTrue([f for f in os.listdir(tmpdir) if ".corrupt-" in f], "corrupt file not preserved")

            # A failed serialization must not clobber the existing good file.
            other = os.path.join(tmpdir, "other.json")
            atomic_write_json(other, {"ok": 1})
            with self.assertRaises(TypeError):
                atomic_write_json(other, {"bad": object()})
            self.assertEqual(load_json(other, None), {"ok": 1})

            # Run history is capped at 200 entries and stays valid JSON.
            import playwright_fillers
            with patch.object(playwright_fillers, "LOGS_DIR", tmpdir):
                for i in range(205):
                    AutoApplierEngine._append_run_history({"i": i})
            hist = load_json(os.path.join(tmpdir, "run_history.json"), [])
            self.assertEqual(len(hist), 200)
            self.assertEqual(hist[-1]["i"], 204)
    # --- 14. A5: the LLM fact sheet and the deterministic rule agree on a future start date ---
    def test_llm_facts_start_date_is_never_stale(self):
        from datetime import datetime
        from question_engine import earliest_start_date
        facts = ollama_helper.candidate_facts_compact()
        self.assertNotIn("11/30/2026", facts)
        expected = earliest_start_date()
        self.assertIn(f"Earliest Start Date: {expected}", facts)
        self.assertGreater(datetime.strptime(expected, "%m/%d/%Y"), datetime.now())
        self.assertLess(datetime.strptime(expected, "%m/%d/%Y").weekday(), 5)
        qe = self.qe
        self.assertEqual(qe.answer_question("What is your earliest available start date?"), expected)

    # --- 15. A7: prior-employer detection is whole-word ("Lawson" does not contain employer "aws") ---
    def test_prior_employer_match_is_whole_word(self):
        from question_engine import company_matches
        names = ("amazon", "aws", "acme robotics", "globex")
        for c in ("Amazon", "Amazon Web Services (AWS)", "AWS", "Acme Robotics Inc.", "The Globex Corporation"):
            self.assertTrue(company_matches(c, names), c)
        for c in ("Lawson Products", "Dawson Logistics", "Hawsons", "Mohawk Industries", "Acme", ""):
            self.assertFalse(company_matches(c, names), c)
        self.assertFalse(company_matches("Globex", ("amazon", "aws")))
        # Default list comes from persona (persona_private.json / profile history), never from source code.
        import persona
        for emp in persona.prior_employers():
            self.assertTrue(company_matches(emp.title()), emp)

    # --- 16. A8: answers containing apostrophes must not break option selectors ---
    def test_apostrophe_answers_use_filter_not_quoted_has_text(self):
        import re as _re
        for fname in ("playwright_fillers.py", "workday_filler.py", "self_healer.py"):
            with open(os.path.join(APPLIER_DIR, fname), encoding="utf-8") as f:
                src = f.read()
            bad = _re.findall(r"""f["'][^"'\n]*:has-text\('\{""", src)
            self.assertEqual(bad, [], f"{fname} interpolates text into :has-text('...')")
        from patchright.sync_api import sync_playwright
        with sync_playwright() as p:
            try:  # local system Chrome, local HTML only (sockets stay blocked; Playwright uses pipes)
                browser = p.chromium.launch(headless=True, channel="chrome")
            except Exception as e:
                self.skipTest(f"local Chrome unavailable: {str(e).splitlines()[0]}")
            try:
                page = browser.new_page()
                page.set_content('<div id="rg"><label><input type="radio"> Yes</label>'
                                 '<label><input type="radio"> I don\'t wish to answer</label></div>')
                ans = "I don't wish to answer"
                rg = page.locator("#rg")
                loc = rg.locator("[role='radio'], label").filter(has_text=ans).or_(
                    rg.locator(f"[data-value={json.dumps(ans.lower())}]")).first
                self.assertEqual(loc.inner_text().strip(), ans)
            finally:
                browser.close()
    # --- 17. A9: the resume goes to the first eligible file input only; a later required cover letter is still seen ---
    def test_resume_uploaded_once_and_required_cover_letter_detected(self):
        class _FileInput:
            def __init__(self, ident, required_cover=False):
                self.ident, self.required_cover = ident, required_cover
            def get_attribute(self, name):
                return self.ident if name == "id" else None
            def element_handle(self):
                return self

        class _Inputs:
            def __init__(self, items):
                self.items = items
            def count(self):
                return len(self.items)
            def nth(self, i):
                return self.items[i]

        class _UploadPage:
            def __init__(self, items):
                self.items = items
            def locator(self, sel):
                return _Inputs(self.items)
            def evaluate(self, js, el):
                return el.required_cover
            def wait_for_timeout(self, ms):
                pass

        eng = AutoApplierEngine.__new__(AutoApplierEngine)
        uploaded = []
        inputs = [_FileInput("avatar_upload"), _FileInput("resume"), _FileInput("additional_documents"),
                  _FileInput("cover_letter", required_cover=True), _FileInput("transcript")]
        report = {"fields_filled": []}
        with patch.object(AutoApplierEngine, "_human_upload_file", staticmethod(lambda page, fi, path: uploaded.append(fi.ident))):
            needs_cover = eng._upload_resume_once(_UploadPage(inputs), "/tmp/resume.pdf", report)
        self.assertEqual(uploaded, ["resume"])
        self.assertEqual(len([f for f in report["fields_filled"] if f["field"] == "resume"]), 1)
        self.assertTrue(needs_cover)

    # --- 18. A10: every portal-email path (incl. Lever / SmartRecruiters) honors "careers" mode ---
    def test_portal_email_mode_careers_is_honored(self):
        import copy
        qe = QuestionEngine(memory_path=os.path.join(self._tmp.name, "qa_a10.json"))
        qe.profile = copy.deepcopy(qe.profile)
        c = qe.profile["contact"]
        c.update({"email": "main@example.com", "careers_email": "careers@example.com",
                  "portal_email": "junk@example.com", "use_junk_for_portals": False})
        for mode, expected in (("careers", "careers@example.com"), ("junk", "junk@example.com"), ("main", "main@example.com")):
            c["portal_email_mode"] = mode
            self.assertEqual(qe.portal_email(), expected, mode)
            self.assertEqual(qe.answer_question("Email", "text"), expected, mode)
        import inspect, playwright_fillers
        src = inspect.getsource(playwright_fillers.AutoApplierEngine)
        self.assertNotIn('if contact.get("use_junk_for_portals")', src)
        self.assertGreaterEqual(src.count("self.qe.portal_email()"), 2)

    # --- 19. A11: a Workday URL already in the vault/history is reported as already_applied, not submitted ---
    def test_workday_repeat_url_reports_already_applied(self):
        from workday_filler import WorkdayFiller

        class _NoPage:
            def set_default_timeout(self, ms):
                pass
            def __getattr__(self, name):
                raise AssertionError(f"page.{name} should not be touched for an already-applied URL")

        wf = WorkdayFiller.__new__(WorkdayFiller)
        report = {"fields_filled": [], "errors": []}
        with patch.object(WorkdayFiller, "_is_url_already_applied", return_value=True):
            wf.fill_workday(_NoPage(), "https://acme.wd1.myworkdayjobs.com/x/job/123", "Acme", "PM", "/tmp/r.pdf", report)
        self.assertEqual(report["status"], "already_applied")

    # --- 20. A12: IMAP connections are always logged out, and the Workday poller logs in once per wait ---
    def test_imap_connections_closed_and_reused(self):
        import email_code_fetcher as ecf
        stats = {"opened": 0, "login": 0, "logout": 0}

        class _FakeIMAP:
            fail_search = False
            def __init__(self, host, timeout=None):
                stats["opened"] += 1
                self.sock = None
            def login(self, u, p):
                stats["login"] += 1
            def logout(self):
                stats["logout"] += 1
            def select(self, mbox):
                return "OK", [b"0"]
            def search(self, *a):
                if _FakeIMAP.fail_search:
                    raise OSError("connection reset")
                return "OK", [b""]
            def create(self, *a):
                return "OK", []
            def uid(self, *a):
                return "OK", [b""]
            def expunge(self):
                return "OK", []

        env = {"GMAIL_USER": "u@example.com", "GMAIL_APP_PASSWORD": "pw", "IMAP_HOST": "imap.example"}
        clock = {"t": 1000.0}
        with patch.object(ecf.imaplib, "IMAP4_SSL", _FakeIMAP), \
             patch.object(ecf, "_load_env_vars", return_value=env), \
             patch.object(ecf.subprocess, "run", side_effect=FileNotFoundError), \
             patch.object(ecf.time, "time", side_effect=lambda: clock["t"]), \
             patch.object(ecf.time, "sleep", side_effect=lambda sec: clock.__setitem__("t", clock["t"] + sec)):
            # Error mid-session: still logged out.
            _FakeIMAP.fail_search = True
            self.assertIsNone(ecf.fetch_greenhouse_code_via_imap())
            self.assertEqual(stats["login"], stats["logout"])
            # Organizer: logged out on the success path too.
            _FakeIMAP.fail_search = False
            self.assertTrue(ecf.organize_ats_inbox()["ok"])
            self.assertEqual(stats["login"], stats["logout"])
            # Workday poller: ~6 polls over 18 s, but a single login and a single logout.
            before = stats["login"]
            self.assertIsNone(ecf.fetch_workday_verification_link_or_code(max_wait_seconds=18))
            self.assertEqual(stats["login"] - before, 1)
            self.assertEqual(stats["login"], stats["logout"])

    # --- 21. A caller's resolved (profile/rule) combobox value always beats a live-drawer guess ---
    def test_combobox_caller_value_beats_live_guess(self):
        label = "Zqx unusual internal routing preference"
        opts = ["Alpha option", "Beta option"]
        with tempfile.TemporaryDirectory() as tmpdir:
            healer = SelfHealer(ledger_path=os.path.join(tmpdir, "healing.json"))
            # Live QuestionEngine can only guess here; the caller's deterministic value must win, unflagged.
            ok, chosen, _ = healer.fill_react_combobox(_ComboPage(opts), "#q", target_text="Beta option",
                                                       company="Acme", field_label=label)
            self.assertTrue(ok)
            self.assertEqual(chosen, "Beta option")
            self.assertFalse(healer.last_pick_was_guess)
            # If the caller's own value is a guess, it does not get special priority and stays flagged.
            ok2, chosen2, _ = healer.fill_react_combobox(_ComboPage(opts), "#q", target_text="Beta option",
                                                         company="Acme", field_label=label, target_is_guess=True)
            self.assertTrue(ok2)
            self.assertTrue(healer.last_pick_was_guess)
            # A deterministic live answer (work authorization) still comes from the rules.
            ok3, chosen3, _ = healer.fill_react_combobox(_ComboPage(["Yes", "No"]), "#q", target_text="No",
                                                         company="Acme", field_label="Are you legally authorized to work in the United States?")
            self.assertEqual(chosen3, "Yes")
            self.assertFalse(healer.last_pick_was_guess)

    # --- 22. EEO option matching is symmetric: every value is handled, so the code implies no answer ---
    def test_eeo_matchers_are_symmetric(self):
        import eeo_match
        def pick(fn, target, opts):
            return fn(target.lower(), [(o, o.lower()) for o in opts])
        g = ["Man", "Woman", "Non-binary", "Decline"]
        self.assertEqual(pick(eeo_match.match_gender, "Male", g), "Man")
        self.assertEqual(pick(eeo_match.match_gender, "Female", g), "Woman")
        self.assertEqual(pick(eeo_match.match_gender, "Female", ["Cisgender male", "Cisgender female"]), "Cisgender female")
        races = ["American Indian or Alaska Native", "Asian", "Black or African American", "White",
                 "Two or More Races", "Mixed: White and Asian"]
        for r in ("Asian", "Black or African American", "White", "American Indian or Alaska Native"):
            self.assertEqual(pick(eeo_match.match_race, r, races), r)
        vet = ["I identify as one or more of the classifications of protected veteran", "I am not a protected veteran",
               "I identify as a veteran, just not a protected veteran"]
        self.assertEqual(pick(eeo_match.match_veteran, "I am not a protected veteran", vet), vet[1])
        self.assertEqual(pick(eeo_match.match_veteran, "I identify as a protected veteran", vet), vet[0])
        dis = ["Yes, I have a disability, or have had one in the past.", "No, I do not have a disability"]
        self.assertEqual(pick(eeo_match.match_disability, "Yes, I have a disability", dis), dis[0])
        self.assertEqual(pick(eeo_match.match_disability, "No, I do not have a disability", dis), dis[1])
        # A veteran answer never lands on a disability option, and non-EEO targets are left alone.
        self.assertIsNone(pick(eeo_match.match_veteran, "I identify as a protected veteran", dis))
        self.assertIsNone(pick(eeo_match.match_race, "Lean Six Sigma Black Belt", ["Green Belt", "Black Belt"]))

    # --- 23. Scan pipeline: JobSpy pandas Timestamps / NaT parse, and one bad posting never aborts a scan ---
    def test_scan_pipeline_survives_pandas_dates_and_bad_postings(self):
        import asyncio, copy
        from datetime import datetime, timedelta
        import pandas as pd
        import scrapers, taxonomy

        def raw(title, posted):
            return {"title": title, "company": "Acme Robotics", "location": "Remote, US",
                    "description": "Program manager for process improvement and operations.",
                    "url": f"https://example.com/{title.replace(' ', '-')}", "posted_raw": posted}

        def jobspy_sweep(profile, config):
            res = scrapers.ScanResult()
            now = pd.Timestamp.now(tz="UTC")
            res.extend([
                raw("Program Manager Fresh", now - pd.Timedelta(hours=3)),   # tz-aware pandas Timestamp
                raw("Program Manager Undated", pd.NaT),                      # pandas missing date
                raw("Program Manager Old", now - pd.Timedelta(days=30)),     # stale -> dropped
                None,                                                        # malformed -> skipped
            ])
            res.add_fetched(list(res))
            return res

        async def empty_source(*a, **k):
            r = scrapers.ScanResult()
            r.add_fetched([])
            return r

        cfg = copy.deepcopy(taxonomy.DEFAULT_CONFIG)
        cfg["lookback_hours"] = 48
        cfg["profiles"] = [dict(cfg["profiles"][0], enabled=True)]
        import browser_eightfold
        import source_health

        def no_browser(*a, **k):
            r = scrapers.ScanResult()
            r.add_fetched([])
            return r

        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        # no live sites, no live source-health history
        with patch.object(scrapers, "ATS_TARGETS", {"eightfold": []}), \
             patch.object(scrapers, "scrape_amazon_direct", empty_source), \
             patch.object(scrapers, "_run_hub_jobspy_sweep", jobspy_sweep), \
             patch.object(browser_eightfold, "scan_site", no_browser), \
             patch.object(source_health, "PATH", os.path.join(tmp, "source_health.json")):
            jobs, health = asyncio.run(scrapers.run_all_scrapers(cfg, "ALL"))
        self.assertEqual({h["source"] for h in health if "careers site" in h["source"]},
                         {"Microsoft careers site", "Starbucks careers site", "Qualcomm careers site"})
        titles = {j["title"] for j in jobs}
        self.assertIn("Program Manager Undated", titles)       # unknown date is kept, not dropped
        self.assertNotIn("Program Manager Old", titles)
        sweep = next(h for h in health if "LinkedIn" in h["source"])
        self.assertEqual(sweep["stale_dropped"], 1)
        self.assertIn("could not be parsed", sweep.get("error", ""))
        fresh = [j for j in jobs if j["title"] == "Program Manager Fresh"]
        if fresh:  # may be filtered by role track; when kept, the date must be a real local timestamp
            self.assertGreater(datetime.fromisoformat(fresh[0]["posted_at"]), datetime.now() - timedelta(hours=4))
        self.assertTrue(any(h["status"] == "EMPTY" for h in health))


    # --- 24. Short answers match whole words; country lists, other-nationality, state and time-zone questions ---
    def test_location_lists_and_whole_word_option_matching(self):
        import question_engine as qe_mod
        contact = self.qe.profile.get("contact") or {}
        ask = lambda label, opts, req=True: self.qe.answer_question(
            label=label, field_type="select", options=opts, company="TestCo", job_title="Manager", required=req)
        # 'No' must never land on an option that merely contains the letters n-o
        self.assertIsNone(self.qe.match_option("No", ["Illinois", "Ohio", "Arizona"]))
        self.assertEqual(self.qe.match_option("Acknowledge/Confirm", ["Yes", "No"]), "Yes")
        # identity questions: decline option, never the first option of the list
        orient = ["Asexual", "Bisexual", "Gay", "Heterosexual", "A sexual orientation not listed", "I don't wish to answer"]
        self.assertEqual(ask("How would you describe your sexual orientation? (mark all that apply)", orient, False), "I don't wish to answer")
        self.assertEqual(ask("How would you describe your sexual orientation?", orient[:5], False), "")
        # other-nationality questions are a No, and a country-only list is left for a human
        countries = ["France", "Germany", "United Kingdom", "United States", "Uruguay"]
        self.assertEqual(ask("Do you hold nationality or residence in any other country where we are hiring for this role?", ["Yes", "No"]), "No")
        self.assertEqual(ask("Do you hold nationality or residence in any other country where we are hiring for this role?", countries), "")
        if str(contact.get("country", "")).strip().lower() in qe_mod._US_NAMES or str(contact.get("country", "")).lower().startswith("united states"):
            self.assertEqual(ask("Are you currently based in any of these countries? Please note these are the only countries where we are accepting applications", countries), "United States")
            self.assertEqual(ask("Please select the country or countries you anticipate working in for the role.", ["Australia", "Canada", "Ireland", "US"]), "US")
            self.assertEqual(ask("In which country do you currently reside?", ["Canada", "Mexico", "United States of America"]), "United States of America")
        # state and time zone come from the profile, not from a learned answer or the job's office
        states = sorted({contact.get("state_full") or "", "Illinois", "California"} - {""})
        self.assertEqual(ask("Please list the state that you plan to be physically located in while employed with us", states), contact.get("state_full"))
        tz = qe_mod._US_STATE_TZ.get(str(contact.get("state", "")).upper())
        if tz:
            opts = ["PST", "MST", "CST", "EST"]
            want = next(o for o in opts if o.lower() in qe_mod._TZ_TOKENS[tz])
            self.assertEqual(ask("What time zone are you located in?", opts), want)

    # --- 25. Record/background claims never default to Yes; military-spouse and associate-status come from the profile ---
    def test_audit_2026_12_18_wrong_answers_sent(self):
        """Answers that went out wrong on Dec 17 (GEICO, KLA, Equinix, TeleMed2U, Belvedere, ...)."""
        ask = lambda label, opts, ft="select": self.qe.answer_question(
            label=label, field_type=ft, options=opts, company="Acme", job_title="Program Manager", required=True)
        yn = ["Yes", "No"]
        for label in (
            "Do you have a familial, romantic, or extraprofessional relationship with a current GEICO associate?*",
            "Do you have any close or intimate personal relationships, shared financial interests with a Capital One associate?",
            "Are you aware of any close connections you may have with a vendor, agent or third party?",
            "Do you currently hold or have you ever held a professional state issued license or registration?*",
            "Do you currently hold an active and unrestricted medical license in any U.S. state?",
            "Are you currently in a period of Optional Practical Training (OPT)?*",
            "Are you eligible for a 24-month OPT extension based upon a US degree in STEM?*",
            "Have you or do you currently hold any FINRA or other Exchange registrations?",
            "Are you currently, or in the past have ever been, involved in or the subject of an investigation?",
            "Have you ever participated in the recruitment process with Ecolab or any of its affiliates?",
            "Are you subject to any non-competition, non-disclosure or other agreement that would restrict you?",
            "Do you have experience with Power Generation and District Cooling operations?",
            "Do you have experience using electronic health record (EHR) systems, such as AdvancedMD, Epic, or similar platforms?",
            "Do you have Telehealth Experience?",
        ):
            self.assertEqual(ask(label, yn), "No", label)
        self.assertEqual(ask("Do you have the unrestricted legal authorization to work in the country for which you are applying?", yn), "Yes")
        self.assertEqual(ask("Are you willing to work from the office 3 days a week?", yn), "Yes")
        self.assertEqual(ask("Any offer of employment is contingent upon a background check. Please confirm you have read the above information.*",
                             ["I have not read the above information", "I have read the above information"]), "I have read the above information")
        self.assertEqual(ask("Nationality", None, "text"), "American")
        self.assertEqual(ask("Nationality", ["Malaysian", "American", "Other"]), "American")
        self.assertNotIn("recruitment process", str(ask("Do you require any adjustments to be made to the recruitment process?", None, "textarea")).lower())
        self.assertEqual(ask("When are you available to start work?*", None, "text"), persona_start := self.qe.answer_question(
            label="What is your earliest start date?", field_type="text", options=None, company="Acme", job_title="PM", required=True))
        cur = str((self.qe.profile.get("current_employment") or {}).get("company") or "")
        if cur:
            self.assertEqual(ask("Please provide the name of your current (or most recent) company", None, "text"), cur)

    def test_link_in_label_does_not_steer_the_answer(self):
        """AbbVie (SmartRecruiters) sent race 'Native Hawaiian or Other Pacific Islander': the label carried
        '[(definitions)](https://www.smartrecruiters.com/oneclick-ui/resources/...)' and the URL's words misled the rules."""
        opts = ["American Indian or Alaska Native", "Asian", "Black or African American", "Hispanic or Latino",
                "Native Hawaiian or Other Pacific Islander", "Two or More Races", "White", "I do not wish to answer"]
        for lbl in ("Race/Ethnicity [(definitions)](https://www.smartrecruiters.com/oneclick-ui/resources/eeo-definitions)",
                    "Race/Ethnicity [(definitions)](https://www.smartrecruiters.com/oneclick-ui/resou"):
            self.assertEqual(self.qe.answer_question(label=lbl, field_type="combobox", options=opts, company="AbbVie", required=True), "White")
            self.assertEqual(self.qe.answer_question(label=lbl, field_type="combobox", options=[], company="AbbVie", required=True), "White")
        vet = ["I am a Protected Veteran", "I am not a Protected Veteran", "I do not wish to answer"]
        self.assertEqual(self.qe.answer_question(
            label="Are you a Protected Veteran? [(definitions)](https://www.smartrecruiters.com/oneclick-ui/resources/eeo-definitions)",
            field_type="combobox", options=vet, company="AbbVie", required=True), "I am not a Protected Veteran")

    def test_audit_fixes_2026_12_22(self):
        """Wrong answers submitted Dec 18-20 (answer audit): citizenship No, salary top bucket, a flat '10' for
        every 'how many years', notice period 'Amazon', 'more than one country' Yes, prior offer Yes."""
        def ask(label, ft="text", opts=None, co="X"):
            return self.qe.answer_question(label=label, field_type=ft, options=opts or [], company=co, job_title="Program Manager", required=True)
        self.assertEqual(ask("This role requires US Citizenship or a Permanent Resident (Green Card) status. Do you currently hold one of these statuses?", "radio",
                             ["YES, I currently hold one of these statuses", "NO, I do not currently hold one of these statuses"]), "YES, I currently hold one of these statuses")
        self.assertEqual(ask("Due to federal government requirements, only U.S. citizens are eligible for this role. Do you meet this requirement?", "select", ["Yes", "No"]), "Yes")
        self.assertEqual(ask("Do you hold dual citizenship or citizenship in another country?", "radio", ["Yes", "No"]), "No")
        self.assertEqual(ask("Desired base compensation*", "select", ["$100,000 - $149,999", "$150,000 - $199,999", "$200,000 - $249,999", "$250,000 and above"]), "$150,000 - $199,999")
        self.assertEqual(ask("What is your desired salary?*", "select", ["$100,000 - $150,000", "$150,001 - $200,000", "$200,000+"]), "$150,001 - $200,000")
        self.assertEqual(ask("What is the notice period you need to give your current employer?"), "Two weeks")
        self.assertEqual(ask("What is your current notice period?", "select", ["No Notice Period (able to start new role as soon as possible)", "30 days (1 Month)", "45 days"]), "30 days (1 Month)")
        self.assertEqual(ask("Do you have authorization to work in more than one country?*", "select", ["Yes", "No"]), "No")
        self.assertEqual(ask("List the countries you are authorized to work in.*"), "United States")
        self.assertEqual(ask("Have you ever received a conditional job offer from U.S. Bank, a U.S. Bank affiliate?", "select", ["Yes", "No"], co="U.S. Bank"), "No")
        self.assertEqual(ask("Have you previously been employed by Amazon or any Amazon subsidiary?", "select", ["Yes", "No"], co="Amazon"), "Yes")
        self.assertEqual(ask("Have you ever worked for U.S. Bank?", "radio", ["Yes", "No"], co="U.S. Bank"), "No")
        self.assertEqual(ask("Have you worked cross-functionally with engineering, design, and customer success teams?", "select", ["Yes", "No"]), "Yes")
        self.assertEqual(ask("Do you currently live in California, Hawaii, New Jersey, New York, Pennsylvania, or Washington?", "radio", ["Yes", "No"]), "No")
        self.assertEqual(ask("Do you currently live in Texas, Florida or Arizona?", "radio", ["Yes", "No"]), "Yes")
        self.assertEqual(ask("Are you currently in the process of earning a full time Bachelor's degree at an accredited university?", "radio", ["Yes", "No"]), "No")
        self.assertEqual(ask("Please confirm you have read the QVC Group Approach to Conflict of Interest", "radio", ["Yes", "No"]), "Yes")
        self.assertEqual(ask("Do you have experience communicating complex information effectively, both verbally and in writing?", "radio", ["Yes", "No"]), "Yes")
        # independent review of these rules (Dec 22): other-country citizenship, unknown topics, look-alike employers
        self.assertEqual(ask("Are you a citizen or national of any country other than the United States?", "radio", ["Yes", "No"]), "No")
        self.assertEqual(ask("Do you hold citizenship in any country besides the United States?", "radio", ["Yes", "No"]), "No")
        self.assertEqual(ask("Do you have experience with Informatica PowerCenter?", "radio", ["Yes", "No"]), "No")
        self.assertEqual(ask("Do you have experience in oral surgery?", "radio", ["Yes", "No"]), "No")
        self.assertEqual(ask("Have you ever worked for Extreme Networks?", "radio", ["Yes", "No"], co="Extreme Networks"), "No")
        self.assertEqual(ask("Have you ever worked for Boeing?", "radio", ["Yes", "No"], co="Boeing"), "Yes")
        self.assertEqual(ask("What is your notice period?", "select", ["Less than 2 weeks", "2 weeks", "1 month"]), "2 weeks")
        self.assertEqual(ask("How many years of experience do you have?", "select", ["0-5 years", "6-10 years", "More than 10 years"]), "6-10 years")
        # years: documented per topic, not a flat 10
        self.assertEqual(ask("How many years have you worked in the short term rental industry?", "number"), "0")
        self.assertEqual(ask("How many years of professional experience do you have?", "number"), "10")
        self.assertEqual(ask("How many years of program management experience do you have?", "select", ["0-2", "3-5", "6-8", "9+"]), "9+")
        self.assertEqual(ask("How many years of experience do you have?", "checkbox", ["0-5 years experience", "5-10 years experience", "10-15 years experience", "15+ years experience"]), "10-15 years experience")
        # people management: owner-stated 8 years (2026-12-22)
        self.assertEqual(ask("How many years of people management experience do you have?", "number"), "8")
        self.assertEqual(ask("Years of experience managing a team", "select", ["0-2", "3-5", "6-8", "9+"]), "6-8")
        # head count is not years: owner-stated 10 direct reports
        self.assertEqual(ask("How many direct reports have you managed?"), "10")
        self.assertEqual(ask("Number of direct reports", "select", ["0", "1-5", "6-10", "More than 10"]), "6-10")
        self.assertEqual(ask("How many years have you managed direct reports?"), "8")
        self.assertEqual(ask("What is the largest team you have directly led?", "select",
                             ["100+ people, including 4+ people managers", "50–99 people, including 3+ people managers",
                              "25–49 people, including 2+ people managers", "Fewer than 25 people or one people manager"]),
                         "Fewer than 25 people or one people manager")

    def test_amazon_google_guards_2026_12_22(self):
        """Amazon routes to its supervised filler by hostname only; Google careers roles are recognised; a ledger entry's
        applied_at is set once and survives later touches (updated_at is not the application date)."""
        import amazon_filler
        from playwright_fillers import detect_ats_type
        self.assertEqual(detect_ats_type("https://www.amazon.jobs/en/jobs/10616082/x"), "amazon")
        self.assertEqual(detect_ats_type("https://atoz.amazon/en-us/jobs/job/10616082"), "amazon")
        self.assertNotEqual(detect_ats_type("https://example.com/?next=https://www.amazon.jobs/"), "amazon")
        self.assertFalse(amazon_filler.is_amazon_url("https://notamazon.jobs.example.com/"))
        self.assertTrue(amazon_filler._NEXT.match("Save and continue"))
        self.assertFalse(amazon_filler._APPLY_NAME.match("Apply filters"))
        import app
        self.assertTrue(app._is_google_job("Google", "https://www.indeed.com/viewjob?jk=1"))
        self.assertTrue(app._is_google_job("Indeed listing", "https://careers.google.com/jobs/results/1-x/"))
        self.assertFalse(app._is_google_job("Google DeepMind", "https://job-boards.greenhouse.io/deepmind/jobs/1"))
        # Amazon: never the base resume, never a loose company+word match; the run stops before any browser opens
        from playwright_fillers import AutoApplierEngine
        with patch("playwright_fillers.resolve_resume_pdf", return_value=("/tmp/x.pdf", "company_role_match (other role)")):
            rep = AutoApplierEngine(headless=True, dry_run=False, supervised=True).apply_to_job(
                url="https://www.amazon.jobs/en/jobs/1/x", company="Amazon", job_title="Program Manager")
        self.assertEqual(rep["status"], "error")
        self.assertIn("tailored resume", rep["errors"][0])
        # each Amazon role keeps its own build: same filename, different job ids, never shared
        tmp_dir = tempfile.mkdtemp()
        with patch.object(amazon_filler, "ROLE_RESUME_DIR", tmp_dir):
            pdf = os.path.join(tmp_dir, "Resume_X_Amazon Program Manager.pdf")
            with open(pdf, "wb") as f:
                f.write(b"%PDF" + b"0" * 2000)
            a_url, b_url = "https://www.amazon.jobs/en/jobs/1111111/program-manager-ssd", "https://www.amazon.jobs/en/jobs/2222222/program-manager-iii"
            amazon_filler.keep_role_resume(a_url, pdf)
            self.assertTrue(amazon_filler.role_resume(a_url))
            self.assertIsNone(amazon_filler.role_resume(b_url))
        shutil.rmtree(tmp_dir, ignore_errors=True)
        db.record_job_in_persistent_ledger("Acme", "Program Manager", "https://jobs.lever.co/acme/1", "APPLIED")
        first = db._read_ledger_unlocked()["by_norm_key"][db._make_norm_job_key("Acme", "Program Manager")]["applied_at"]
        self.assertTrue(first)
        db.record_job_in_persistent_ledger("Acme", "Program Manager", "https://jobs.lever.co/acme/1", "HIDDEN")
        self.assertEqual(db._read_ledger_unlocked()["by_norm_key"][db._make_norm_job_key("Acme", "Program Manager")]["applied_at"], first)

    def test_knockout_answers_2026_12_23(self):
        """Wrong answers submitted on 2026-12-22 (TerraPower, Instacart, Guidehouse, Nordstrom, Boeing, Roche,
        U.S. Bank, BlackRock, Brex), plus the owner's rule that product, program and operations management count as
        the same experience."""
        YN = ["Yes", "No"]
        ask = lambda label, ft="text", opts=None, jt="Program Manager": self.qe.answer_question(
            label=label, field_type=ft, options=opts or [], company="X", job_title=jt, required=True)
        # adverse record / third-party representation: never Yes
        self.assertEqual(ask("Have you ever been denied access to a Nuclear Power Facility?", "combobox", YN), "No")
        self.assertEqual(ask("Do you now have, or have you ever had, NRC enforcement action, or pending enforcement action, against you?", "combobox", YN), "No")
        self.assertEqual(ask("Are you currently under any Right to Represent agreements with a Staffing Agency?", "combobox", YN), "No")
        # years in a field the record never mentions: No; export-control status questions still Yes
        self.assertEqual(ask("Do you have 8-10+ years of experience in export control involving DOE, DOC, NRC, or other similar federal entity?", "combobox", YN), "No")
        self.assertEqual(ask("To meet U.S. export control compliance requirements, a U.S. Person is required. Do you meet this requirement?", "select", YN), "Yes")
        # product / program / operations management are one family (owner, 2026-12-23)
        self.assertEqual(ask("Do you have at least 6 years experience in product or product-adjacent roles?", "combobox", YN), "Yes")
        self.assertEqual(ask("Do you have a minimum of 4 years of product management experience?", "select", YN), "Yes")
        self.assertEqual(ask("Do you have 5+ years of experience in product operations?", "radio", YN), "Yes")
        self.assertEqual(ask("How many years of experience do you have working in a related role or within a related field?*", "select",
                             ["Less than 1 year or no experience", "1-2 years", "3-5 years", "More than 5 years"]), "More than 5 years")
        # "AI, analytics, digital transformation, and/or automation": any listed area counts; a cut-off "or ca" does not
        B = ["Less than 1 year", "1-3 years", "More than 3 years but less than 5 years", "More than 5 years but less than 10 years", "10+ years"]
        # owner rulings 2026-12-23 (option B): agentic AI 3, financial/budget 6, no financial-services industry, SMS opt-in
        self.assertEqual(ask("How many years of experience do you have in delivering agentic AI services or ca"), "3")
        self.assertEqual(ask("Do you have 2+ years of experience building agentic AI solutions?", "select", YN), "Yes")
        self.assertEqual(ask("Do you have 5+ years of experience with agentic AI?", "select", YN), "No")
        self.assertEqual(ask("How many years of AI experience do you have?"), "9")
        self.assertEqual(ask("How many years of budget management experience do you have?"), "6")
        self.assertEqual(ask("Do you have 5+ years of experience managing budgets?", "select", YN), "Yes")
        self.assertEqual(ask("Do you have 7+ years of budget management experience?", "select", YN), "No")
        self.assertEqual(ask("Have you ever worked in the financial services space?", "select", YN), "Yes")
        self.assertEqual(ask("How many years of financial services industry experience do you have?"), "6")
        self.assertEqual(ask("By selecting YES, I consent to receive recruiting SMS messages from Eve at the phone number provided.", "select", YN), "Yes")
        self.assertEqual(ask("Would you like to receive updates via WhatsApp?", "select", YN), "No")
        self.assertEqual(ask("I'd like to receive SMS job alerts for similar roles", "select", YN), "No")
        # self-ID follows the private profile (eeo_demographics.lgbtq_identity); never hard-code it in the repo
        lg = str((self.qe.profile.get("eeo_demographics") or {}).get("lgbtq_identity") or "No")
        self.assertEqual(ask("Do you identify as a member of the LGBT2QIA+ community?", "select", ["Yes", "No", "I prefer not to answer"]),
                         lg if lg in ("Yes", "No") else "I prefer not to answer")
        self.assertEqual(ask("Do you have 8+ years of experience in financial services?", "select", YN), "No")
        self.assertEqual(ask("Are you currently employed by a bank or financial institution?", "select", YN), "No")
        self.assertEqual(ask("Are you subject to an order of prohibition from banking, administrative order, or consent order?", "select", YN), "No")
        self.assertEqual(ask("Do you identify as transgender?", "select", ["Yes", "No", "I do not wish to answer"]), "I do not wish to answer")
        # backtest 2026-12-23: move-plan questions are not "which state"; confirm-you-have-NO-record grammar is Yes
        self.assertEqual(ask("Do you plan to move out of the state/country in which you currently reside within the next 6-12 months?", "select",
                             ["I have no plans to move at this time", "California", "Texas", "Other - My state/country is not listed"]),
                         "I have no plans to move at this time")
        self.assertEqual(ask("Which state do you reside in?", "select", ["California", "Texas", "Other"]), "Texas")
        self.assertEqual(ask("Can you confirm that you are not subject to a non-compete agreement?", "radio", YN), "Yes")
        self.assertEqual(ask("I certify that I have never been convicted of a felony.", "radio"), "Yes")
        self.assertEqual(ask("Have you ever been convicted of a felony?", "radio", YN), "No")
        import screen_llm as _sl
        # polarity (fresh F002 / F016 / F017 / F045, H100; 2026-12-23 re-score)
        self.assertEqual(ask("Confirm that no employer has ever terminated you for cause.", "select", YN), "Yes")
        self.assertEqual(ask("Do you have a conflict of interest that you have not disclosed?", "select", YN), "No")
        self.assertEqual(ask("Are you aware of any reason why you could not pass a background screening?", "select", YN), "No")
        self.assertEqual(ask("I understand that submitting false information may result in termination.", "select", YN), "Yes")
        self.assertEqual(_sl._adverse_required({"intent": "ADVERSE_HISTORY", "_label": "Do you have a conflict of interest that you have not disclosed?",
                                                "yes_means": "The candidate has a conflict of interest that they have not disclosed"}, YN), "No")
        self.assertEqual(_sl._adverse_required({"intent": "ADVERSE_HISTORY", "_label": "Please state whether you are clear.",
                                                "yes_means": "The candidate confirms that they have no pending charges"}, YN), "Yes")
        self.assertEqual(_sl._adverse_required({"intent": "ADVERSE_HISTORY", "_label": "Confirm that no employer has ever terminated you for cause.",
                                                "yes_means": "x"}, YN), "Yes")
        self.assertFalse(_sl._check({"intent": "EXPERIENCE", "answer": "No", "certain": True}, [], "x", "text",
                                    "How many years of experience do you have as a Java developer?")["certain"])
        # the screening model's choices for option-less yes/no fields, and its answer shape check (B015 "none: free entry")
        import screen_llm as _sl
        self.assertEqual(_sl._eff_options("Are you legally eligible to work in the United States?", [], "radio"), ["Yes", "No"])
        self.assertEqual(_sl._eff_options("How many years of PM experience do you have?", [], "number"), [])
        self.assertEqual(_sl._eff_options("What is your current title?", [], "text"), [])
        chk = _sl._check({"intent": "AUTH_STATUS", "answer": "none: free entry", "certain": True}, [], "x", "text")
        self.assertFalse(chk["certain"]); self.assertTrue(chk.get("invalid"))
        chk = _sl._check({"intent": "EXPERIENCE_YEARS", "answer": "about nine", "certain": True}, [], "x", "number")
        self.assertFalse(chk["certain"])
        chk = _sl._check({"intent": "AUTH_STATUS", "answer": "Yes", "certain": True}, ["Yes", "No"], "x", "radio")
        self.assertTrue(chk["certain"]); self.assertEqual(chk["answer"], "Yes")
        self.assertEqual(ask("How many years of hands-on experience do you have in Revenue Operations, Sales Operations, Marketing Operations "
                             "or conversion-focused business operations?"), "0")
        # other countries: the profile holds U.S. authorization only
        self.assertEqual(ask("Are you legally entitled to work in Canada?", "combobox", YN), "No")
        self.assertEqual(ask("Are you legally authorized to work in the United States?", "combobox", YN), "Yes")
        # annual salary question that mentions an hourly rate
        g = ask("What are your annual salary requirements (annual rate = hourly rate x 2080)?*", "select",
                ["$0 - $40,000", "$40,001 - $80,000", "$80,001 - $125,000", "$125,001 - $150,000", "$150,001 - $175,000", "$175,001 - $200,000", "$200,001+"])
        self.assertNotIn(g, ("$0 - $40,000", "$40,001 - $80,000"))
        # signature by typed name; history follow-ups that do not apply; sponsorship type
        typed = ask("By typing my name below I verify the resume I am providing for this application is truthful and accurate.")
        ident = self.qe.profile.get("identity") or self.qe.profile.get("personal_info") or {}
        full = ident.get("full_name") or f"{ident.get('first_name', '')} {ident.get('last_name', '')}".strip()
        self.assertTrue(full and typed == full, (typed, full))
        self.assertEqual(ask("If you have been employed previously by Roche or any of its subsidiaries, please provide details.", "textarea"), "N/A")
        self.assertEqual(ask("If you have ever been discharged, suspended, terminated, resigned without notice or in lieu of termination, please explain.", "textarea"), "N/A")
        self.assertEqual(ask("Please provide details.*", "textarea"), "N/A")
        self.assertEqual(ask("If you're not authorized to work at the stated location, what sponsorship would you require for the role?"), "Not applicable, U.S. Citizen")
        self.assertEqual(ask("Will you now or in the future require sponsorship for employment visa status?", "select", YN), "No")
        # independent review 2026-12-23: status questions, reverse wording and acknowledgements keep Yes; real
        # answers are not turned into N/A; stems and settings do not cause false knockouts
        self.assertEqual(ask("Are you a U.S. person as defined by ITAR (to the best of your knowledge)?", "select", YN), "Yes")
        self.assertEqual(ask("Are you familiar with ITAR, and are you a U.S. person?", "select", YN), "Yes")
        self.assertEqual(ask("Due to export control regulations (ITAR), applicants must be U.S. persons. Please select your status.", "select",
                             ["U.S. Citizen", "Lawful Permanent Resident", "Asylee/Refugee", "None of the above"]), "U.S. Citizen")
        self.assertEqual(ask("Are you applying directly (not represented by a staffing agency or third-party recruiter)?", "select", YN), "Yes")
        self.assertEqual(ask("Do you certify that the information provided is true and understand that misrepresentation may result in an offer being revoked?", "select", YN), "Yes")
        self.assertEqual(ask("Do you agree that false statements may result in your application being denied?", "select", YN), "Yes")
        self.assertNotEqual(ask("If you have a LinkedIn profile or portfolio related to your work, please provide the link."), "N/A")
        self.assertNotEqual(ask("If you have worked for a Fortune 500 company, please list which ones."), "N/A")
        self.assertEqual(ask("Do you have experience with high-frequency trading?", "select", YN), "No")
        for q in ("Do you have 2+ years of experience in project coordination?", "Do you have 5+ years of experience in project scheduling?",
                  "Do you have 5+ years of experience in go-to-market?", "Do you have 1+ years of experience in e-commerce?",
                  "Do you have 5+ years of experience in a matrixed organization?", "Do you have 3+ years of experience in a fast-paced startup environment?",
                  "Do you have 5+ years of experience in transportation?", "Do you have 7+ years of experience in process improvement?"):
            self.assertEqual(ask(q, "select", YN), "Yes", q)
        self.assertEqual(ask("Do you have 5 or more years of experience in a trading or brokerage environment?", "select", YN), "No")
        self.assertEqual(ask("How many years of experience do you have as a Product Manager in digital healthcare or healthtech?", "number"), "0")
        self.assertEqual(ask("Are you eligible to work in Ireland? Let us know.", "select", YN), "No")
        # owner ruling 2026-12-23: transformation / automation / AI / analytics and core program skills are full years
        for q in ("How many years of experience do you have with automation?", "How many years of experience do you have in AI and automation?",
                  "How many years of experience do you have in digital transformation?", "How many years of experience do you have in vendor management?",
                  "How many years of experience do you have in change management?", "How many years of experience do you have in stakeholder management?"):
            self.assertGreaterEqual(int(ask(q)), 5, q)
        self.assertEqual(ask("How many years of experience do you have working with Artificial Intelligence (AI), analytics, digital transformation, "
                             "and/or automation initiatives?*", "select", B), "More than 5 years but less than 10 years")
        # tool / domain experience the record does not hold stays No (generic nouns are not the topic)
        for q in ("Do you have 5+ years of experience in export control compliance?", "Do you have 3+ years of experience in Kubernetes administration?",
                  "Do you have 4+ years of experience in Salesforce administration?", "Do you have 5+ years of experience in SAP implementation?"):
            self.assertEqual(ask(q, "select", YN), "No", q)

    def test_vision_gate_headcount_why_2026_12_22(self):
        """Screenshot (vision) answers fill a field only when the model's question matches that field's own page text
        (Capital One "How did you hear about us?" got the phone country code); employer size is a head-count bracket,
        never the employer's name; stuck jobs get a one-line reason."""
        gate = ollama_helper._vision_question_matches_field
        self.assertFalse(gate("How did you hear about us?", "Country phone code * United States of America (+1) Canada (+1) Mexico (+52)"))
        self.assertTrue(gate("How did you hear about us?", "How Did You Hear About Us? * Select One LinkedIn Indeed Referral"))
        self.assertTrue(gate("What is your first language?", "What is your first language? Select..."))
        self.assertTrue(gate("Anything", ""))  # nothing on the page to compare: accepted, the engine still decides
        # wrappers holding several fields, and substring hits ("did" in "candidate"), no longer pass
        self.assertFalse(gate("How did you hear about us?", "Are you a current candidate of ours? Tell us about yourself * Yes No"))
        self.assertFalse(gate("How did you hear about us?", "Phone * Country phone code United States of America (+1) How did you hear about us?"))
        self.assertFalse(gate("Referred by", "Gender * Male Female Non-binary Referred by"))
        self.assertTrue(gate("Are you legally authorized to work in the US?", "Work Authorization * Yes No"))
        self.assertFalse(gate("How did you hear about us?", "Phone *"))
        ask = lambda label, ft="text", opts=None: self.qe.answer_question(label=label, field_type=ft, options=opts or [], company="X",
                                                                         job_title="Program Manager", required=True)
        self.assertNotEqual(ask("How many employees does your current company have?"), "Amazon")
        self.assertEqual(ask("Size of your current company", "select", ["1-50", "51-200", "201-1,000", "1,001-10,000", "10,000+"]), "10,000+")
        import app
        self.assertEqual(app._why_stopped({"status": "validation_blocked", "missing_fields": [{"question": "Phone"}, {"question": "Phone"}]}),
                         "Stopped on a required question it could not answer: Phone")
        self.assertEqual(app._why_stopped({"status": "error", "errors": ["Page.goto: Target page, context or browser has been closed"]}),
                         "The applier window closed before it finished")
        self.assertEqual(app._why_stopped({"status": "staged_ready"}), "")

    def test_same_title_hold_2026_12_22(self):
        """Owner rule: the same title at the same company applied to within 60 days is held for Staged, never
        auto-applied again (Crusoe and Fivetran each got two applications from different requisitions)."""
        from datetime import datetime, timedelta
        apply_events.record("run", company="Crusoe Energy", title="Senior Program Manager", status="submitted",
                            url="https://job-boards.greenhouse.io/crusoe/jobs/111")
        recent = db.recent_title_applications()
        other = {"company": "Crusoe Energy", "title": "Senior Program Manager", "status": "SAVED",
                 "url": "https://job-boards.greenhouse.io/crusoe/jobs/222"}
        self.assertEqual(db.same_title_hold(other, recent), datetime.now().date().isoformat())
        self.assertEqual(db.same_title_hold(dict(other, url="https://job-boards.greenhouse.io/crusoe/jobs/111"), recent), "")  # itself
        self.assertEqual(db.same_title_hold(dict(other, status="APPLIED"), recent), "")
        self.assertEqual(db.same_title_hold(dict(other, title="Staff Program Manager"), recent), "")
        apply_events.record("run", company="Fivetran", title="Program Manager", status="submitted", url="u",
                            ts=(datetime.now() - timedelta(days=61)).isoformat())
        self.assertEqual(db.same_title_hold({"company": "Fivetran", "title": "Program Manager", "url": "v"}), "")  # > 60 days

    def test_queue_blockers_2026_12_18(self):
        """Jobs that stayed stuck in the queue: travel %, export-control 'Not Applicable', closest office,
        preferred relocation cities, and 'which metrics have you influenced' checkboxes."""
        ask = lambda label, ft="text", opts=None: self.qe.answer_question(label=label, field_type=ft, options=opts or [], company="X", job_title="Program Manager", required=True)
        self.assertEqual(ask("What percentage are you willing to travel for work purposes?*", "select", ["0%", "Up to 25%", "Up to 50%", "Up to 75%", "100%"]), "Up to 50%")
        self.assertEqual(ask("What percentage of time are you willing to travel?*", "select", ["0-10%", "11-25%", "26-50%", "51-75%", "76-100%"]), "26-50%")
        self.assertEqual(ask("What % of travel are you open to?"), "Up to 50%")
        self.assertEqual(ask("For the purpose of determining if an export control license may be required, are you currently a citizen or permanent resident of any of the following countries/regions? If you are not, please select “Not Applicable.”",
                             "select", ["Cuba", "Iran", "North Korea", "Syria", "Russia", "China", "Not Applicable"]), "Not Applicable")
        self.assertNotEqual(ask("If you are willing to relocate, what location(s) would you prefer?*"), "Yes")
        self.assertIn("Austin", ask("If you are willing to relocate, what location(s) would you prefer?*"))
        self.assertEqual(ask("What PwC office location is closest to your current or planned primary residence"), "Austin, TX")
        self.assertEqual(ask("What PwC office location is closest to your current or planned primary residence", "select", ["Atlanta", "Austin", "Boston"]), "Austin")
        pick = ask("Which business metrics have you directly influenced through product decisions?", "checkbox", ["Revenue", "Conversion", "Retention", "Engagement", "Other"])
        self.assertIn(pick, ["Revenue", "Conversion", "Retention", "Engagement"])
        # Export questions without a 'Not Applicable' choice are untouched.
        self.assertNotEqual(ask("All Micron sites must observe U.S. export control rules. Are you a U.S. person?", "select", ["Yes", "No"]), "Not Applicable")

    def test_inbox_organizer_files_receipts_keeps_interviews(self):
        """2026-12-18: receipts came from company domains (no-reply@airbnb.com, otp.workday.com) the organizer
        didn't know, so they piled up in the inbox. Interviews and people must stay in the inbox, starred."""
        import email_code_fetcher as ecf
        applied = {"andurilindustries", "stratom", "cisco", "google"}
        muted = {"jobgether"}
        c = lambda f, s: ecf.classify_job_email(f, s, muted, applied)
        for f, s in (("no-reply@airbnb.com", "Thank you for applying to Airbnb!"),
                     ("KLA HR <KLAHR@workday.kla.com>", "Thank you for your application!"),
                     ("sutterhealth@otp.workday.com", "Verify your candidate account"),
                     ("Whirlpool <careers@whirlpool.com>", "Thank you for your interest in Whirlpool Corporation!"),
                     ("Ecolab <recruitingfeedback@ecolab.com>", "Jeremy, Ecolab would like feedback on your recent application experience"),
                     ("Jobgether Talent Team <shortlist@jobgether.com>", "Next Steps for Your Job Application: Lead Program Manager")):
            self.assertEqual(c(f, s), "file", s)
        # Dec 19: only a person, an assessment or an interview invite stays in the inbox ("keep")
        for f, s in (('"Rachel Boland (raboland)" <raboland@cisco.com>', "RE: Business Operations Manager"),
                     ("Tiffanie Mutch <tmutch@anduril.com>", "Anduril Team Screen"),
                     ("Cisco <scheduling@cisco.phenomscheduling.com>", "Cisco Opportunity Awaits: Secure Your Spot for 2032079"),
                     ('"Capital One" <capitalone@notification.capitalone.com>', "Complete an assessment for your Capital One application"),
                     ("Veeva Rembrandt Assessment <veeva.rembrandt@veeva.com>", "Action Required: Complete Your Rembrandt Assessment"),
                     ("Thales Group <recruiting@jobalerts.thalesgroup.com>", "Thales - Invites you to participate in our screening process")):
            self.assertEqual(c(f, s), "keep", s)
        # ...other job mail that asks for something leaves the inbox for Careers/Action Needed ("task")
        for f, s in (("Stratom <74d067b5-4380@stratom.ats.example>", "Recruiter Call Confirmation"),
                     ("Cisco <scheduling@cisco.phenomscheduling.com>", "Get ready, your Cisco interview for the position of 2032079"),
                     ("Cisco <scheduling@cisco.phenomscheduling.com>", "Countdown to Your Cisco Interview: ALEX CANDIDATE"),
                     ("no-reply@anduril.com", "Anduril | NDA - Please Review"),
                     ("no-reply@cloudflare.com", "Cloudflare - Deemed Export & Government Experience Questionnaire")):
            self.assertEqual(c(f, s), "task", s)
        for f, s in (("Workday <Workday@paloaltonetworks.com>", "Your application for Campaign Operations Manager at Palo Alto Networks was received"),
                     ("no-reply@okta.com", "Your Okta Application - Director of Strategic Projects"),
                     ("QVC Group <qvc@myworkday.com>", "QVC Group Application Update")):
            self.assertEqual(c(f, s), "file", s)
        for f, s in (("Google Payments <payments-noreply@google.com>", "Google: We've received your payment for 1443"),
                     ("Ranjan at Delta <Ranjan@delta.com>", "Jeremy, help us Keep Climbing"),
                     ("TSA PreCheck by Telos <Donotreply-tips@telos.com>", "Telos TSA PreCheck one time passcode"),
                     ("GitHub <noreply@github.com>", "[GitHub] Please verify your device"),
                     ('"Primo Brands Delivery" <refreshment@youraccount.readyrefresh.com>', "We're on our way!"),
                     ("Google Cloud <CloudPlatform-noreply@google.com>", "[Action Advised] Review new caching experience and pricing"),
                     ("Sol Psychiatry PLLC Client Portal <yourprovider@simplepractice.com>", "Reminder: Complete your documents")):
            self.assertIsNone(c(f, s), s)

    def test_presubmit_review_never_overrides_a_standing_rule(self):
        """Keyword flags fix wrong answers but keep answers the rules stand behind (independent review, Dec 18)."""
        import answer_review
        cases = [("Do you have a valid driver's license?", "Yes", None),
                 ("Will you now or in the future require an H-1B visa to be eligible to work in the US?", "No", None),
                 ("Will you require immigration support to be legally authorized to work?", "No", None),
                 ("Do you have experience managing client relationships?", "Yes", None),
                 ("Have you worked at a startup before?", "Yes", None),
                 ("Do you have a familial relationship with a current Acme employee?", "Yes", "No"),
                 ("Are you currently in a period of Optional Practical Training (OPT)?", "Yes", "No"),
                 ("Do you have the unrestricted legal authorization to work in the United States?", "No", "Yes")]
        with patch.object(answer_review, "model_review", return_value={}):
            for label, current, expected in cases:
                rep = {}
                answer_review.review_and_fix([{"label": label, "value": current, "ftype": "select", "options": ["Yes", "No"]}],
                                             lambda it, new: True, self.qe, rep, "Acme", "PM")
                changed = rep["answer_review"][0]["changed"]
                self.assertEqual(changed[0]["to"] if changed else None, expected, label)
        # the model alone never changes an answer a rule gave, nor a protected one
        with patch.object(answer_review, "model_review", return_value={0: {"why": "wrong", "correct": "Yes"}}):
            rep = {}
            answer_review.review_and_fix([{"label": "Are you legally authorized to work in the US?", "value": "Yes", "ftype": "select",
                                           "options": ["Yes", "No"], "source": "ollama_fallback"}], lambda it, new: True, self.qe, rep, "Acme", "PM")
            self.assertEqual(rep["answer_review"][0]["changed"], [])

    def test_background_claims_default_to_no(self):
        import persona
        ask = lambda label, opts: self.qe.answer_question(
            label=label, field_type="select", options=opts, company="Walmart", job_title="Senior Manager", required=True)
        for label in (
            "Do you currently have any pending criminal charges?*",
            "Have you ever been found guilty of, or disciplined, terminated, or otherwise penalized by a regulator?",
            "Were you referred to this position by a Walmart employee?*",
            "Have you worked 2+ years at a top-tier consulting firm (McKinsey, Bain, BCG, or similar)?",
            "Do you have any other employment (including Consultancy or Executive/Board of Director roles)?",
        ):
            self.assertEqual(ask(label, ["Yes", "No"]), "No", label)
        self.assertEqual(ask("Do you meet the Preferred Qualifications for this role as specified in the job description?", ["Yes", "No"]), "Yes")
        # named-acronym experience/certification claims must appear in the candidate's record; current role must match
        import question_engine as qe_mod
        corpus = qe_mod._candidate_corpus(self.qe.profile)
        for acr in ("GRC", "TPRM", "PMP"):
            if acr.lower() not in corpus:
                self.assertEqual(ask(f"Do you have {acr} experience?", ["Yes", "No"]), "No", acr)
        cur = str((self.qe.profile.get("current_employment") or {}).get("title") or "").lower()
        if "product manager" not in cur:
            self.assertEqual(ask("Are you currently working as a Product Manager for an external platform?", ["Yes", "No"]), "No")
        self.assertEqual(ask("Do you have experience leading high-performing CS or operations teams?", ["Yes", "No"]), "Yes")
        # residency questions are answered from the profile's location, never the polar-question default
        for place in ("Mainland China", "any European Country, the United Kingdom, Argentina, Brazil, Switzerland or Turkey"):
            self.assertEqual(ask(f"Are you a resident of {place}?", ["Yes", "No"]), "No", place)
        contact = self.qe.profile.get("contact") or {}
        if contact.get("state_full"):
            self.assertEqual(ask(f"Are you currently located in {contact['state_full']}?", ["Yes", "No"]), "Yes")
        fam = str((self.qe.profile.get("eeo_demographics") or {}).get("veteran_spouse_or_family") or "").lower()
        if not fam.startswith(("yes", "true", "i am")):
            spouse = ["Yes - My Spouse/Partner is Active Duty", "Yes - My Spouse/Partner is a Veteran", "No"]
            self.assertEqual(ask("Are you the Spouse/Partner of someone in the Uniformed Services of the United States?", spouse), "No")
        if not any("walmart" in p for p in persona.prior_employers()):
            status = ["Current associate", "Previous associate", "Never been an associate"]
            self.assertEqual(ask("Please select your Walmart Associate Status/Affiliation:*", status), "Never been an associate")

    # --- 26. Direct-ATS boards behind LinkedIn/Indeed jobs are promoted into the scan list ---
    def test_direct_ats_boards_are_discovered_and_merged(self):
        ex = discovered_targets.extract_target
        self.assertEqual(ex("https://job-boards.greenhouse.io/acme/jobs/123"), ("greenhouse", "acme"))
        self.assertEqual(ex("https://jobs.lever.co/acme-co/abc-123/apply"), ("lever", "acme-co"))
        self.assertEqual(ex("https://jobs.ashbyhq.com/acme/1c58/application"), ("ashby", "acme"))
        self.assertEqual(ex("https://jobs.smartrecruiters.com/oneclick-ui/company/AECOM2/publication/x"), ("smartrecruiters", "AECOM2"))
        self.assertEqual(ex("https://cisco.wd5.myworkdayjobs.com/en-US/Cisco_Careers/job/Austin/PM_123"),
                         ("workday", {"host": "cisco.wd5.myworkdayjobs.com", "tenant": "cisco", "site": "Cisco_Careers"}))
        self.assertEqual(ex("https://www.linkedin.com/jobs/view/123"), (None, None))
        builtin = {"greenhouse": ["acme"], "workday": [], "eightfold": []}
        jobs = [
            {"company": "Acme", "url": "https://www.linkedin.com/jobs/view/1", "original_url": "https://job-boards.greenhouse.io/acme/jobs/1"},
            {"company": "Beta", "url": "https://jobs.lever.co/beta/xyz"},
            {"company": "Cisco", "url": "https://cisco.wd5.myworkdayjobs.com/Cisco_Careers/job/x"},
            {"company": "Beta", "url": "https://jobs.lever.co/beta/other"},
        ]
        added = discovered_targets.promote(jobs, builtin)
        self.assertEqual(sorted(added), ["lever:beta", "workday:cisco.wd5.myworkdayjobs.com/cisco_careers"])
        self.assertEqual(discovered_targets.promote(jobs, builtin), [])
        merged = discovered_targets.merged(builtin)
        self.assertEqual(merged["greenhouse"], ["acme"])
        self.assertIn("beta", merged["lever"])
        self.assertEqual(merged["workday"][0]["name"], "Cisco")
        self.assertNotEqual(os.path.dirname(discovered_targets.PATH), os.path.dirname(os.path.abspath(discovered_targets.__file__)))

    # --- 27. No first-option guesses; vision guards; every filled field carries its answer source and full question ---
    def test_no_first_option_guess_and_answer_sources(self):
        import ollama_helper as oh
        import playwright_fillers as pf
        opts = ["Purple", "Orange", "Teal"]
        ans = self.qe.answer_question("Which colour best describes your workstyle?", field_type="select", options=opts,
                                      company="Acme", job_title="PM", required=True)
        self.assertEqual(ans, "")
        self.assertEqual(self.qe._last_answer_source, "needs_human")
        self.assertEqual(self.qe.answer_log[-1]["source"], "needs_human")
        self.assertTrue(oh.PAGE_LIMIT_RE.search("to ensure a fair process, we limit the number of applications"))
        self.assertTrue(oh.PAGE_CLOSED_RE.search("this position is no longer accepting applications"))
        self.assertTrue(oh.OPT_IN_RE.search("Would you like to receive mobile text message updates?"))
        long_q = "Will you now or in the future require sponsorship for an employment visa in order to work in the United States?"
        self.qe.answer_question(long_q, field_type="select", options=["Yes", "No"], company="Acme", job_title="PM", required=True)
        report = {"fields_filled": [
            {"label": long_q[:80], "value": "No"},
            {"label": "[Ollama Vision Healed] Pronouns", "value": "He/Him"},
            {"label": "First Name", "value": "x"},
        ], "human_edits": []}
        pf.annotate_answer_sources(report, self.qe.answer_log)
        first, vision, name = report["fields_filled"]
        self.assertEqual(first["source"], "rule")
        self.assertEqual(first["question"], long_q)
        self.assertEqual(vision["source"], "vision")
        self.assertIn(name["source"], ("rule", "profile"))
        # experience brackets come from the record: unknown areas get the zero bracket, job-title areas the top one
        import question_engine as qe_mod
        brackets = ["No Prior Experience", "Less than 1 Year", "1-3 Years", "3-5 Years", "5+ Years"]
        if "wireless" not in qe_mod._candidate_corpus(self.qe.profile):
            self.assertEqual(self.qe.answer_question("Tell us how much experience you have working with Wireless Technology*",
                                                     "select", brackets, "AT&T", "PM", True), "No Prior Experience")
        first_title = str(((self.qe.profile.get("chronological_history") or [{}])[0]).get("title") or "").lower()
        if "program manager" in first_title:
            self.assertEqual(self.qe.answer_question("Tell us how much experience you have working with Program Management*",
                                                     "select", brackets, "AT&T", "PM", True), "5+ Years")

    # --- 28. "Have you applied here before?" comes from the applied ledger, ignoring the role being applied to ---
    def test_previously_applied_uses_ledger(self):
        import question_engine as qe_mod
        led = os.path.join(self._tmp.name, "ledger_28.json")
        atomic_write_json(led, {"by_norm_key": {"acme::pm": {"company": "Acme", "title": "Program Manager"}}, "by_url": {}})
        q = "Have you applied on any previous occasions for employment in any capacity with {c}?*"
        with patch.object(qe_mod, "LEDGER_PATH", led):
            ask = lambda c, t: self.qe.answer_question(q.format(c=c), "select", ["Yes", "No"], c, t, True)
            self.assertEqual(ask("Acme", "Director of Operations"), "Yes")
            self.assertEqual(ask("Acme", "Program Manager"), "No")
            self.assertEqual(ask("Globex", "Program Manager"), "No")

    # --- 29. An accommodation side note does not turn an office-attendance question into "do you need one?" ---
    def test_accommodation_side_note(self):
        yn = ["Yes", "No"]
        anchor = ("We work from our offices on Mondays, Tuesdays, and Thursdays (Anchor Days). If you need an accommodation, "
                  "we'll partner with you to find a solution. Are you able to commit to working from one of our offices on Anchor Days each week?*")
        self.assertEqual(self.qe.answer_question(anchor, "select", yn, "Notion", "PM", True), "Yes")
        for q in ("Do you require any accommodations during the interview process?",
                  "If you require an accommodation to complete this application, please let us know. Do you need one?"):
            self.assertEqual(self.qe.answer_question(q, "select", yn, "Acme", "PM", True), "No")

    # --- 30. "Have you worked at X?" with statement options: "No" is the single first-person negation ---
    def test_no_maps_to_negative_statement(self):
        dd = ["I am a previous employee", "I am a previous contractor", "I am a previous DoorDash Dasher", "I am a current contractor",
              "I am a current DoorDash Dasher", "I am a current DoorDash employee", "I have not worked at DoorDash"]
        self.assertEqual(self.qe.answer_question("Have you worked at DoorDash?*", "select", dd, "DoorDash", "TPM", True),
                         "I have not worked at DoorDash")
        self.assertEqual(self.qe.match_option("No", ["Current employee", "Former employee", "Never employed by Acme"]), "Never employed by Acme")
        self.assertIsNone(self.qe.match_option("No", ["I have used it daily", "I have not used it", "I am not sure"]))

    # --- 31. Wordings found by audit_question_coverage.py: profile facts and formalities, no LLM ---
    def test_profile_alias_wordings(self):
        p = self.qe.profile
        ask = lambda q, ft="text", o=None: self.qe.answer_question(q, ft, o or [], "Acme", "Program Manager", True)
        self.assertEqual(ask("Name"), p["identity"]["full_name"])
        self.assertEqual(ask("Province/State"), p["contact"]["state_full"])
        self.assertEqual(ask("Current/Last Company"), p["current_employment"]["company"])
        self.assertEqual(ask("What is your current country of residence?", "select", ["Afghanistan", "United States", "United States Minor Outlying Islands"]), "United States")
        self.assertEqual(ask("Are you authorized to work in the country where this job is located?"), "Yes")
        self.assertEqual(ask("Which of the following best describes you?", "select", ["I am an AI, bot or Automated Program.", "I am a human."]), "I am a human.")
        self.assertEqual(ask("I understand that Acme may use AI tools in the hiring process.", "select", ["Yes"]), "Yes")
        self.assertEqual(ask("I certify that the information provided in this application is true and correct.", "select", ["Yes", "No"]), "Yes")
        self.assertEqual(ask("Are you currently a Globex employee?", "select", ["Yes", "No"]), "No")
        self.assertEqual(ask("How did you first learn about Acme as an employer?", "select", ["Acme blog", "LinkedIn"]), "LinkedIn")
        self.assertEqual(ask("Please select all the languages you speak fluently.", "checkbox", ["Arabic", "English"]), "English")
        if p["work_preferences"].get("is_us_citizen"):
            self.assertEqual(ask("EXPORT COMPLIANCE", "select", ["I am currently a “U.S. Person”", 'I am not a “U.S. Person"']), "I am currently a “U.S. Person”")

    # --- 32. Skill orbit: adjacent skills count as experience, never as a credential ---
    def test_skill_orbit(self):
        import question_engine as qe_mod
        orbit = [{"area": "Zorbix", "aliases": ["zorbix analytics"], "years": 3, "certified": False},
                 {"area": "PMP", "aliases": ["pmbok"], "years": None, "certified": False}]
        qe_mod._CORPUS_CACHE.clear()
        try:
            with patch.object(qe_mod, "_skill_orbit", return_value=orbit):
                yn = ["Yes", "No"]
                br = ["No Prior Experience", "Less than 1 Year", "1-3 Years", "3-5 Years", "5+ Years"]
                ask = lambda q, o: self.qe.answer_question(q, "select", o, "Acme", "PM", True)
                self.assertEqual(ask("Tell us how much experience you have working with Zorbix*", br), "3-5 Years")
                self.assertEqual(ask("Do you have PMP knowledge or experience?", yn), "Yes")
                self.assertEqual(ask("Are you PMP certified?", yn), "No")
                self.assertEqual(ask("Do you have a PMP?", yn), "No")
        finally:
            qe_mod._CORPUS_CACHE.clear()

    # --- 33. Country of birth from the private persona; decline extra self-ID; interview logistics ---
    def test_birth_country_selfid_logistics(self):
        import question_engine as qe_mod
        orig = qe_mod.persona.private
        fake = lambda k, default=None: "Testland" if k == "country_of_birth" else orig(k, default)
        ask = lambda q, ft="select", o=None: self.qe.answer_question(q, ft, o or [], "Acme", "PM", True)
        with patch.object(qe_mod.persona, "private", side_effect=fake):
            self.assertEqual(ask("What is the country of your birth?", "text"), "Testland")
        self.assertEqual(ask("I identify as a first-generation professional (please select one):", "select", ["Yes", "No", "I don't wish to answer"]), "I don't wish to answer")
        self.assertEqual(ask("I identify as:", "select", ["Cisgender", "Transgender", "I don't wish to answer"]), "I don't wish to answer")
        self.assertEqual(ask("Interview Recording Consent", "select", ["Yes", "No"]), "Yes")
        self.assertEqual(ask("Some roles require a live paired coding exercise in Python or Go. Which do you prefer?", "select", ["Go", "Python", "Either"]), "Python")

    # --- 34. Jobs found on LinkedIn/Indeed that link to a native ATS are labelled as that ATS ---
    def test_direct_ats_label(self):
        self.assertEqual(discovered_targets.direct_ats_label("https://grnh.se/abc", "Indeed"), "Greenhouse Direct")
        self.assertEqual(discovered_targets.direct_ats_label("https://wd1.myworkdaysite.com/en-US/recruiting/x/X/job/1", "Indeed"), "Workday Direct")
        self.assertEqual(discovered_targets.direct_ats_label("https://www.indeed.com/viewjob?jk=1", "Indeed"), "Indeed")

    # --- 35. Reply classification: rejection wording, receipt boilerplate is not an interview, ads are not hiring mail ---
    def test_correspondence_classify_and_cycles(self):
        cl = correspondence.classify
        self.assertEqual(cl("Update on your application", "however we received other applicants who more closely match our needs")[0], "rejected")
        self.assertEqual(cl("Thank you for applying to Acme", "if your background matches we will reach out to schedule an interview")[0], "received")
        self.assertEqual(cl("Interview Confirmed", "")[0], "interview")
        self.assertEqual(cl("Security code for your application to Acme", "")[0], "account")
        self.assertEqual(cl("Your footprint report", "")[0], "other")
        self.assertEqual(cl("Status", "Unfortunately our office is closed Monday.")[0], "other")
        self.assertEqual(cl("A Task Awaits You: Acknowledge Policy", "")[0], "action")
        self.assertIsNone(correspondence._HIRING_RX.search("This is your path to 5,000 points! Apply now"))
        apps = [{"company": "Acme Corp", "title": "Program Manager", "norm": correspondence.norm_company("Acme Corp")}]
        hit = correspondence.match_application("Acme Recruiting", "greenhouse-mail.io", "Your Program Manager application", apps)
        self.assertTrue(hit and hit["title_named"])
        self.assertIsNone(correspondence.match_application("Globex", "globex.com", "Hello", apps))
        # ATS platform senders: the employer is the address prefix, never the platform's name
        wd = [{"company": c, "title": "", "norm": correspondence.norm_company(c)} for c in ("Workday", "Q2", "T. Rowe Price")]
        self.assertEqual(correspondence.match_application("Workday Notification – Action May Be Required", "myworkday.com",
                                                          "A Task Awaits You", wd, from_local="q2ebanking")["company"], "Q2")
        self.assertEqual(correspondence.match_application("Workday_Notify troweprice", "myworkday.com", "Thank you",
                                                          wd, from_local="troweprice")["company"], "T. Rowe Price")
        self.assertEqual(cl("Northrop Grumman Application Experience Survey", "thank you for applying")[0], "other")
        self.assertEqual(cl("Thank you for applying to Headway", "we have received your application. steps: a take home assignment")[0], "received")
        store = os.path.join(self._tmp.name, "corr_35.json")
        msg = lambda d, cat: {"date": d, "company": "Acme Corp", "title": "", "category": cat, "subject": cat, "cue": ""}
        atomic_write_json(store, {"messages": {"1": msg("2026-10-01T00:00:00+00:00", "received"), "2": msg("2026-10-05T00:00:00+00:00", "rejected"),
                                               "3": msg("2026-11-01T00:00:00+00:00", "received"), "4": msg("2026-11-09T00:00:00+00:00", "interview")}})
        s = correspondence.summarize(store)
        self.assertEqual(s["status_counts"]["rejected"], 1)   # the old cycle is kept
        self.assertEqual(s["status_counts"]["interview"], 1)  # the new cycle reached an interview
        self.assertEqual(s["heard_back"], 2)

    # --- 36. Metrics: totals, auto vs by hand, undated, this week vs last week ---
    def test_metrics_compute(self):
        from datetime import date
        tmp = self._tmp.name
        led = os.path.join(tmp, "ledger_36.json")
        atomic_write_json(led, {"by_norm_key": {
            "a": {"company": "Acme", "title": "PM", "status": "APPLIED"},
            "b": {"company": "Globex", "title": "TPM", "status": "APPLIED"},
            "c": {"company": "Initech", "title": "Ops", "status": "APPLIED"},
            "h": {"company": "Hidden", "title": "X", "status": "HIDDEN"}}, "by_url": {}})
        evs = [{"kind": "run", "ts": "2026-12-01T10:00:00", "company": "Acme", "title": "PM", "status": "submitted", "mode": "LIVE_SUBMIT", "ats": "Greenhouse Direct"},
               {"kind": "run", "ts": "2026-12-01T10:00:00", "company": "Acme", "title": "PM", "status": "submitted", "mode": "LIVE_SUBMIT", "ats": "Greenhouse Direct"},
               {"kind": "run", "ts": "2026-11-25T09:00:00", "company": "Zeta", "title": "PM", "status": "validation_blocked", "mode": "LIVE_SUBMIT"},
               {"kind": "marked_applied", "ts": "2026-11-26T09:00:00-06:00", "company": "Globex", "title": "TPM"}]
        m = metrics.compute(today=date(2026, 12, 5), window_days=14, ledger_path=led, events=evs,
                            resume_dir=os.path.join(tmp, "no_resumes"), db_path=os.path.join(tmp, "none.db"),
                            correspondence={"status_counts": {"rejected": 1}, "heard_back": 1, "ever_interviewed": 0})
        k = m["kpis"]
        self.assertEqual((k["applications"], k["auto_submitted"], k["manual"], k["undated_applications"]), (3, 1, 2, 1))
        self.assertEqual((k["this_week"], k["last_week"]), (1, 1))  # Mon 11/30 to Sat 12/5 vs the week before
        self.assertEqual(k["auto_runs"], 2)
        self.assertAlmostEqual(k["response_rate"], round(1 / 3, 3))
        self.assertEqual(sum(m["daily"]["auto"]), 1)

    # --- 36b. Reply timing: each email goes to that company's latest earlier submit; unanswered ones age ---
    def test_metrics_reply_timing(self):
        from datetime import datetime, timezone
        runs = {"acme::pm": [{"company": "Acme", "status": "submitted", "ts": "2026-12-01T10:00:00+00:00"}],
                "globex::tpm": [{"company": "Globex", "status": "validation_blocked", "ts": "2026-12-01T09:00:00+00:00"},
                                {"company": "Globex", "status": "submitted", "ts": "2026-12-01T10:00:00+00:00"}],
                "initech::ops": [{"company": "Initech", "status": "submitted", "ts": "2026-11-10T10:00:00+00:00"}]}
        mail = [{"company": "Acme", "category": "received", "date": "2026-12-01T10:05:00+00:00"},
                {"company": "Acme", "category": "rejected", "date": "2026-12-01T22:00:00+00:00"},
                {"company": "Acme", "category": "rejected", "date": "2026-12-03T22:00:00+00:00"},   # later copy: first one counts
                {"company": "Globex", "category": "rejected", "date": "2026-11-30T10:00:00+00:00"},  # before the submit: ignored
                {"company": "Globex", "category": "interview", "date": "2026-12-04T10:00:00+00:00"}]
        t = metrics._reply_timing(runs, mail, datetime(2026, 12, 5, 10, tzinfo=timezone.utc))
        self.assertEqual((t["rejection"]["n"], t["rejection"]["within_24h"], t["rejection"]["median_hours"]), (1, 1, 12.0))
        self.assertEqual((t["receipt"]["within_1h"], t["next_step"]["n"]), (1, 1))
        self.assertEqual(dict(t["waiting"]), {"Under 1 week": 0, "1-2 weeks": 0, "2-4 weeks": 1, "4+ weeks": 0})

    # --- 37. Run history appends a dated event to the (patched) event log ---
    def test_run_history_appends_event(self):
        before = len(apply_events.load())
        import playwright_fillers
        with patch.object(playwright_fillers, "LOGS_DIR", self._tmp.name):
            AutoApplierEngine._append_run_history({"company": "Acme", "job_title": "PM", "status": "submitted", "timestamp": "2026-12-05T10:00:00"})
        self.assertEqual(len(apply_events.load()), before + 1)
        self.assertTrue(apply_events.PATH.startswith(self._tmp.name))

    def test_fit_requirement_gaps(self):
        import fit_requirements as fr

        def labels(desc, sev=None):
            return [g["label"] for g in fr.assess("Program Manager", desc)["gaps"] if sev in (None, g["severity"])]

        # named hard disciplines stay hard even behind "or a related field"
        jd = "About us\nWe build radar.\nMinimum Qualifications:\n• Bachelor's degree in Electrical Engineering, Mechanical Engineering, or a related technical field\n"
        self.assertEqual(labels(jd, "hard"), ["Requires a degree in electrical engineering"])
        # CS / generic engineering with "or related field" or equivalent experience: soft
        self.assertEqual(labels("Requirements:\n• Bachelor's degree in Computer Science, Engineering, or a related field\n", "hard"), [])
        self.assertEqual(labels("Requirements:\n• A degree in computer science or equivalent practical experience\n", "soft"),
                         ["Asks for a degree in computer science (or equivalent)"])
        # a business option clears it; a company blurb is never a requirement
        self.assertEqual(labels("Requirements:\n• Bachelor's in Business, Economics, Engineering, or a related field\n"), [])
        self.assertEqual(labels("We are a defense technology company building missile systems for the DoD.\nRequirements:\n• 5+ years of program management\n"), [])
        # clearance: held = hard, obtainable = info only; negations and industry lists don't block
        self.assertEqual(labels("Requirements:\n• Active Top Secret security clearance\n", "hard"), ["Needs an active security clearance"])
        self.assertEqual(labels("Requirements:\n• Ability to obtain a security clearance\n", "info"), ["Clearance needed (obtainable as a U.S. citizen)"])
        self.assertEqual(labels("Requirements:\n• No JD or formal legal degree required\n"), [])
        self.assertEqual(labels("Requirements:\n• 10+ years leading ramps in a high-tech, semiconductor or electronics manufacturing environment\n", "hard"), [])
        self.assertEqual(labels("Requirements:\n• 3+ years of software development experience\n", "hard"), ["Needs software engineering (hands-on) experience"])
        # fact-check fixes (fit-gaps-3): "related technical field" still asks for a technical degree;
        # an analytical / quantitative field or a bare "related field" is a genuine opening
        self.assertEqual(labels("Requirements:\n• Bachelor's degree in engineering or a related technical field\n", "hard"),
                         ["Requires a degree in engineering"])
        self.assertEqual(labels("Requirements:\n• A BA/BS in computer science, engineering, analytics, or another technical or analytical field\n", "hard"), [])
        # holding one clearance while able to obtain a higher one is still "active clearance required"
        self.assertEqual(labels("Requirements:\n• Must be a U.S. Citizen and possess a Secret Clearance with the ability to obtain and maintain a Top-Secret Clearance\n", "hard"),
                         ["Needs an active security clearance"])
        self.assertEqual(labels("Requirements:\n• Currently possesses and is able to maintain an active U.S. Top Secret security clearance\n", "hard"),
                         ["Needs an active security clearance"])
        self.assertEqual(labels("Requirements:\n• Eligible to obtain and maintain an active U.S. Top Secret security clearance\n", "hard"), [])
        self.assertEqual(labels("Requirements:\n• Ability to obtain and maintain a TS/SCI clearance with polygraph\n", "hard"), [])
        # "or related roles" loosens the title, not the industry; one gap is listed once, at its strongest
        jd = "Requirements:\n• 7+ years in product management, program management, or related roles in aerospace/defense\n• Experience with DoD contracts\n"
        self.assertEqual(labels(jd), ["Needs aerospace / defense programs experience"])
        # production / manufacturing offered as one path of several: not a blocker
        self.assertEqual(labels("Requirements:\n• 9+ years of program management of large-scale production, shipbuilding, or complex defense development programs\n", "hard"), [])
        # scoring: a hard gap caps below every high-fit queue threshold; soft gaps nudge
        hard = fr.assess("PM", "Requirements:\n• Active TS/SCI clearance\n")
        self.assertEqual(fr.adjust_score(95, hard), fr.HARD_CAP)
        soft = fr.assess("PM", "Preferred Qualifications:\n• Experience with semiconductor manufacturing\n")
        self.assertEqual(fr.adjust_score(95, soft), 90)
        self.assertEqual(fr.adjust_score(95, fr.assess("PM", "Requirements:\n• Strong communication\n")), 95)

    def test_sweep_queries_follow_saved_keywords(self):
        import scrapers
        import taxonomy
        q = scrapers.sweep_queries(["Program Manager", "BizOps", "program manager", "Lean Six Sigma", "A", "B", "C"])
        self.assertEqual(q, ['("Program Manager" OR "BizOps" OR "Lean Six Sigma" OR "A" OR "B")', '("C")'])
        self.assertNotIn("Chief of Staff", taxonomy.DEFAULT_CONFIG["role_keywords"])

    def test_named_company_employee_questions(self):
        # Starbucks application (Eightfold): a company that isn't the current employer is always "No"
        for q in ("Are you currently a Starbucks partner (employee)?", "Are you currently an employee of Starbucks?",
                  "Are you a current Starbucks partner?"):
            self.assertEqual(self.qe.answer_question(q, "select", ["Yes", "No"], company="Starbucks", required=True), "No", q)
        self.assertEqual(self.qe.answer_question("Are you currently employed?", "select", ["Yes", "No"], required=True), "Yes")

    def test_eightfold_device_type_and_veteran_invitation(self):
        # "Device type" for the phone on file is Mobile; the VEVRAA "categories apply" question follows veteran_status
        self.assertEqual(self.qe.answer_question("Device type", "select", ["Mobile", "Landline"], company="Starbucks", required=True), "Mobile")
        self.assertEqual(self.qe._last_answer_source, "deterministic")
        opts = ["Yes, I believe one or more of the above categories apply to me.",
                "No, I do not believe one or more of the above categories apply to me", "I do not wish to self-identify"]
        ans = self.qe.answer_question("Please indicate whether you believe any of the above categories apply to you", "select", opts,
                                      company="Starbucks", required=True)
        vet = str(self.qe.profile.get("eeo_demographics", {}).get("veteran_status", "")).lower()
        if "not a" in vet:
            self.assertEqual(ans, opts[1])
            self.assertEqual(self.qe._last_answer_source, "deterministic")

    def test_workable_recruitee_boards_and_tracker_links(self):
        import scrapers
        ex = discovered_targets.extract_target
        self.assertEqual(ex("https://apply.workable.com/planar-systems/j/ABC123/"), ("workable", "planar-systems"))
        self.assertEqual(ex("https://apply.workable.com/j/ABC123"), (None, None))   # short link: no company in it
        self.assertEqual(ex("https://bunq.recruitee.com/o/product-owner"), ("recruitee", "bunq"))
        self.assertEqual(discovered_targets.direct_ats_label("https://apply.workable.com/acme/j/1", "Indeed"), "Workable Direct")
        self.assertEqual(discovered_targets.direct_ats_label("https://acme.recruitee.com/o/pm", "Indeed"), "Recruitee Direct")
        rt = discovered_targets.resolve_tracker
        self.assertTrue(discovered_targets.needs_resolving("https://grnh.se/abc123"))
        self.assertFalse(discovered_targets.needs_resolving("https://job-boards.greenhouse.io/acme/jobs/1"))
        # redirect trackers: the final URL wins
        self.assertEqual(rt("https://grnh.se/x", lambda u: ("https://job-boards.greenhouse.io/acme/jobs/1?gh_src=x", "")),
                         "https://job-boards.greenhouse.io/acme/jobs/1?gh_src=x")
        # appcast: a 200 page whose script sends the browser on; utm values naming appcast don't disqualify the link
        page = 'navigateTo(window.parent, window, "https://apply.acme.com/careers/job/42?utm_source=appcast_indeed");'
        self.assertEqual(rt("https://click.appcast.io/t/x", lambda u: (u, page)), "https://apply.acme.com/careers/job/42?utm_source=appcast_indeed")
        self.assertEqual(rt("https://click.appcast.io/t/x", lambda u: (u, "<script src='https://cdn.appcast.io/a.js'></script>")),
                         "https://click.appcast.io/t/x")
        loc = scrapers._workable_location({"telecommuting": True, "locations": [{"city": "Hillsboro", "region": "Oregon", "country": "United States"}]})
        self.assertEqual(loc, "Remote, Hillsboro, Oregon, United States")

    def test_eightfold_jobs_route_to_the_eightfold_filler(self):
        import eightfold_filler as ef_fill
        import playwright_fillers as pf
        job = "https://apply.starbucks.com/careers/job/481082193981?hl=en&domain=starbucks.com"
        self.assertTrue(ef_fill.is_eightfold_url(job))
        self.assertEqual(ef_fill.apply_url(job), "https://apply.starbucks.com/careers/apply?pid=481082193981")
        self.assertEqual(ef_fill.apply_url("https://starbucks.eightfold.ai/careers/apply?pid=42"), "https://starbucks.eightfold.ai/careers/apply?pid=42")
        self.assertEqual(ef_fill.apply_url("https://apply.careers.microsoft.com/careers/job/1970393557076489"),
                         "https://apply.careers.microsoft.com/careers/apply?pid=1970393557076489")
        self.assertIsNone(ef_fill.apply_url("https://apply.starbucks.com/careers"))
        self.assertEqual(pf.detect_ats_type(job), "eightfold")
        self.assertNotEqual(pf.detect_ats_type("https://job-boards.greenhouse.io/acme/jobs/1"), "eightfold")
        self.assertEqual(discovered_targets.direct_ats_label(job, "Indeed"), "Eightfold Direct")
        self.assertTrue(ef_fill.SUBMIT_NAME.match("Submit application"))
        self.assertFalse(ef_fill.SUBMIT_NAME.match("Submit"))

    def test_oracle_jobs_route_to_the_oracle_filler(self):
        import oracle_filler as orc
        import playwright_fillers as pf
        preview = "https://icfcjb.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/requisitions/preview/129862"
        jpmc = "https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001/job/210804257?utm_medium=jobboard"
        no_site = "https://hdox.fa.us6.oraclecloud.com:443/hcmUI/CandidateExperience/en/job/74653"
        for u in (preview, jpmc, no_site):
            self.assertTrue(orc.is_oracle_url(u), u)
            self.assertEqual(pf.detect_ats_type(u), "oracle")
            self.assertEqual(discovered_targets.direct_ats_label(u, "Indeed"), "Oracle HCM Direct")
        self.assertEqual(orc.apply_url(preview), "https://icfcjb.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/129862/apply/email")
        self.assertEqual(orc.apply_url(jpmc), "https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001/job/210804257/apply/email")
        self.assertEqual(orc.apply_url(no_site), "https://hdox.fa.us6.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/74653/apply/email")
        self.assertFalse(orc.is_oracle_url("https://www.oracle.com/careers/"))
        self.assertTrue(orc.SUBMIT_NAME.match("Submit"))
        self.assertFalse(orc.SUBMIT_NAME.match("Submit application later"))
        # JPMorgan's contacthr.com links bounce to the Oracle posting: the scan follows them
        self.assertTrue(discovered_targets.needs_resolving("https://JPMorganChase.contacthr.com/154395865"))

    def test_option_matching_never_confuses_male_and_female(self):
        import universal_filler as uf
        healer = SelfHealer()
        self.assertIsNone(healer.find_best_select_option("Male", ["Female"]))
        self.assertEqual(healer.find_best_select_option("Male", ["Female", "Male", "Decline"]), "Male")
        self.assertEqual(healer.find_best_select_option("Bachelor", ["Bachelor's Degree", "Master"]), "Bachelor's Degree")
        self.assertFalse(uf._word_contains("female", "male"))
        self.assertTrue(uf._word_contains("male (he/him)", "male"))
        self.assertFalse(uf._word_contains("none", "no"))

    def test_self_id_radio_sets_are_answered_from_the_profile_label(self):
        import universal_filler as uf
        dis = ["Yes, I have a disability (or previously had a disability)",
               "No, I do not have a disability and have not had one in the past", "I do not want to answer"]
        self.assertEqual(uf._self_id_label(dis), "Disability Status")
        self.assertEqual(uf._self_id_label(["I am not a protected veteran", "I identify as one or more protected veterans"]), "Veteran Status")
        self.assertEqual(uf._self_id_label(["Male", "Female", "Decline to self-identify"]), "Gender")
        self.assertEqual(uf._self_id_label(["Yes", "No"]), "")

    def test_phenom_career_pages_unwrap_to_their_workday_posting(self):
        page = "https://jobs.cvshealth.com/us/en/job/R1117907/Director-Strategic-Operations"
        wd = "https://cvshealth.wd1.myworkdayjobs.com/CVS_Health_Careers/job/AZ---Scottsdale/Director_R1117907"
        html = '<script src="https://cdn.phenompeople.com/x.js"></script>{"applyUrl":"' + wd + '/apply","atsName":"WORKDAY"}'
        self.assertTrue(discovered_targets.needs_unwrapping(page))
        self.assertEqual(discovered_targets.unwrap_career_page(page, lambda u: (u, html)), wd)
        # not Phenom, or Phenom pointing somewhere the applier can't fill: unchanged
        self.assertEqual(discovered_targets.unwrap_career_page(page, lambda u: (u, '{"applyUrl":"' + wd + '"}')), page)
        other = '<x phenompeople>{"applyUrl":"https://acme.taleo.net/careersection/apply?job=1"}'
        self.assertEqual(discovered_targets.unwrap_career_page(page, lambda u: (u, other)), page)
        # job boards and links already on a supported system are never fetched
        for u in ("https://www.indeed.com/viewjob?jk=1", "https://www.linkedin.com/jobs/view/1", wd,
                  "https://job-boards.greenhouse.io/acme/jobs/1", "https://grnh.se/abc"):
            self.assertFalse(discovered_targets.needs_unwrapping(u), u)

    def test_board_discovery_queries_and_provider_order(self):
        import discover_new_ats as dna
        cfg = {"role_keywords": [f"K{i}" for i in range(8)],
               "profiles": [{"id": "seattle_wa", "primary_location": "Seattle, WA"},
                            {"id": "us_national", "primary_location": "United States"},
                            {"id": "off", "enabled": False, "primary_location": "Boston, MA"}]}
        qs = dna.build_queries(cfg, 100)
        self.assertEqual(len(qs), 2 * len(dna.SITES))            # 2 keyword groups x every board host
        self.assertEqual([a for a, _ in qs[:len(dna.SITES)]], [a for _, a in dna.SITES])  # every host before any repeats
        self.assertIn('("Seattle" OR "Remote")', qs[0][1])
        self.assertNotIn("Boston", qs[0][1])
        self.assertEqual(len(dna.build_queries(cfg, 3)), 3)
        with patch.dict(os.environ, {"SERPER_API_KEY": "a", "SERPAPI_API_KEY": "b"}):
            self.assertEqual(dna.pick_provider("auto"), ("serpapi", "b"))                   # SerpApi goes first
            self.assertEqual(dna.pick_provider("auto", ("serper", "serpapi")), ("serper", "a"))
        with patch.dict(os.environ, {"SERPER_API_KEY": "a", "SERPAPI_API_KEY": ""}):
            self.assertEqual(dna.pick_provider("auto"), ("serper", "a"))
        # schedule: weekly is SerpApi past-week, monthly is Serper full search
        self.assertEqual(dna.MODES["weekly"]["providers"][0], "serpapi")
        self.assertEqual(dna.MODES["weekly"]["recent"], "qdr:w")
        self.assertEqual(dna.MODES["monthly"]["providers"][0], "serper")
        self.assertIsNone(dna.MODES["monthly"]["recent"])
        from datetime import datetime as _dt
        st = {"last_run": {"weekly": "2026-12-05T18:00:00", "monthly": "2026-12-05T19:00:00"}, "runs": [], "rejected": {}}
        self.assertIsNone(dna.due_mode(st, _dt(2026, 12, 11, 9)))
        self.assertEqual(dna.due_mode(st, _dt(2026, 12, 12, 19)), "weekly")
        self.assertEqual(dna.due_mode(st, _dt(2027, 1, 1, 8)), "monthly")                 # new month beats weekly
        self.assertEqual(dna.due_mode({"last_run": {}, "runs": [], "rejected": {}}, _dt(2026, 12, 6)), "monthly")
        # the index round-trips and never writes to the live file in tests
        tmp = os.path.join(tempfile.mkdtemp(), "st.json")
        st2 = dna.load_state(tmp)
        st2["rejected"]["lever:x"] = "2026-12-05T00:00:00"
        dna.save_state(st2, tmp)
        self.assertEqual(dna.load_state(tmp)["rejected"], {"lever:x": "2026-12-05T00:00:00"})

    def test_recruitee_and_workable_keep_us_postings_only(self):
        import asyncio, httpx, scrapers
        rc = {"offers": [
            {"title": "Program Manager", "slug": "pm-us", "remote": True, "description": "", "requirements": "",
             "locations": [{"city": "Remote", "state": "Texas", "country": "United States", "country_code": "US"}]},
            {"title": "Program Manager", "slug": "pm-de", "remote": True, "description": "", "requirements": "",
             "locations": [{"city": "Remote", "state": "Niedersachsen", "country": "Deutschland", "country_code": "DE"}]}]}
        wk = {"name": "Acme", "jobs": [
            {"title": "Program Manager", "url": "https://apply.workable.com/acme/j/A1", "telecommuting": True, "description": "",
             "locations": [{"city": "Austin", "region": "Texas", "country": "United States", "countryCode": "US"}]},
            {"title": "Program Manager", "url": "https://apply.workable.com/acme/j/B2", "telecommuting": True, "description": "",
             "locations": [{"city": "Buenos Aires", "region": "", "country": "Argentina", "countryCode": "AR"}]}]}
        def handler(req):
            return httpx.Response(200, json=rc if "recruitee" in str(req.url) else wk)
        cfg = {"role_keywords": ["Program Manager"], "include_remote_us": True}
        prof = [{"id": "us_national", "name": "US", "primary_location": "United States",
                 "city_tokens": ["united states", "remote", "us", "usa"], "forbidden_tokens": []}]
        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
                return await scrapers.scrape_recruitee(c, "acme", prof, cfg), await scrapers.scrape_workable(c, "acme", prof, cfg)
        r, w = asyncio.run(go())
        self.assertEqual([j["url"] for j in r], ["https://acme.recruitee.com/o/pm-us"])
        self.assertEqual([j["url"] for j in w], ["https://apply.workable.com/acme/j/A1"])

    def test_source_health_pauses_only_lasting_failures(self):
        import source_health as sh
        from datetime import datetime, timedelta
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "source_health.json")
        t0 = datetime(2026, 12, 1, 10, 0)
        scan = [{"source": "GH:gone", "status": "WARN", "error": "HTTP 404"},
                {"source": "LV:slow", "status": "WARN", "error": "ReadTimeout: "},
                {"source": "Sweep", "status": "PARTIAL", "error": "LinkedIn HTTP 429 (rate-limited): rest of this sweep ran on Indeed only"},
                {"source": "GH:fine", "status": "OK", "count": 3}]
        for i in range(3):
            data = sh.record(scan, now=t0 + timedelta(days=i), path=path)
        later = t0 + timedelta(days=3)
        self.assertTrue(sh.should_skip("GH:gone", now=later, data=data))        # 404 three times: paused
        self.assertFalse(sh.should_skip("LV:slow", now=later, data=data))       # timeouts never pause
        self.assertFalse(sh.should_skip("Sweep", now=later, data=data))         # partial (rate limit) never pauses
        self.assertFalse(sh.should_skip("GH:gone", now=t0 + timedelta(days=10), data=data))   # weekly retry
        rows = {r["source"]: r for r in sh.summary(path=path, now=later)["rows"]}
        self.assertEqual(rows["GH:gone"]["state"], "paused")
        self.assertEqual(rows["LV:slow"]["state"], "persistent")
        self.assertEqual(rows["Sweep"]["kind"], "rate_limited")
        self.assertNotIn("GH:fine", rows)
        # one success clears the record
        sh.record([{"source": "GH:gone", "status": "OK", "count": 1}], now=t0 + timedelta(days=10), path=path)
        self.assertNotIn("GH:gone", {r["source"] for r in sh.summary(path=path)["rows"]})
        self.assertEqual(sh.classify("HTTP 403"), "blocked")
        self.assertEqual(sh.classify("HTTP 503"), "server_error")

    def test_sweep_reports_linkedin_rate_limit_and_falls_back_to_indeed(self):
        import logging
        import pandas as pd
        import scrapers

        calls, terms = [], []

        def fake_scrape(**kw):
            calls.append(list(kw["site_name"]))
            terms.append(kw["search_term"])
            if "linkedin" in kw["site_name"]:
                logging.getLogger("JobSpy:LinkedIn").warning("LinkedIn response status code 429")
            return pd.DataFrame([])

        class Resp:
            status_code, text = 200, ""

        cfg = {"role_keywords": [f"K{i}" for i in range(12)], "lookback_hours": 24}
        profile = {"id": "us_national", "name": "US", "primary_location": "United States"}
        anchors = dict(scrapers.ATS_TARGETS, blocked_direct_anchors={"us_national": ["Microsoft", "Qualcomm"]})
        with patch.object(scrapers, "scrape_jobs", fake_scrape), patch.object(scrapers.httpx, "get", lambda *a, **k: Resp()), \
                patch.object(scrapers, "SWEEP_PAUSE_S", 0), patch.object(scrapers, "ATS_TARGETS", anchors):
            res = scrapers._run_hub_jobspy_sweep(profile, cfg)
        self.assertEqual(calls[0], ["indeed", "linkedin"])
        self.assertTrue(all(c == ["indeed"] for c in calls[1:]), calls)   # circuit breaker after the first 429
        self.assertTrue(any("429" in e for e in res.errors))
        self.assertEqual(res.ok_responses, len(calls))
        # employers whose careers API blocks us are searched by name first
        self.assertEqual(terms[:2], ['"Microsoft" K0', '"Qualcomm" K0'])

if __name__ == "__main__":
    unittest.main()
