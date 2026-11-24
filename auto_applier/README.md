# 🎯 Career Radar — Autonomous Multi-ATS Applier Prototype

> **Isolation Guarantee:** This module lives inside `career-radar-v3/auto_applier/` and reads `career_radar_v4.db` strictly in **read-only (`?mode=ro`)** mode. Your live Career Radar dashboard (`app.py`, `database.py`, `scrapers.py`, `static/index.html`) is 100% untouched.

---

## 🏗️ Architecture Overview

1. **`persona_v4_2.txt`**
   - Locked verbatim copy of **Career Xpert v4.2 - The Hybrid Architect Edition** (7-phase adversarial compiler, strict 28-word / 225-char experience bullet ceiling, 60–80 word STAR project target, Phase 6 ` ```markdown ` resume block, and Phase 7 ` ```text ` Workday bookmarklet payload).
2. **`applicant_profile.json` & `qa_memory.json`**
   - Canonical profile data for Candidate Name (contact details, LinkedIn, GitHub, chronological work history across Amazon, Employer B, Employer C, Boeing, Project D, and project-e, MBA 4.0 GPA at SU, Bachelors at College, Lean Six Sigma Black Belt, Lean Certified Practitioner, CSM, and EEO/work-authorization preferences).
   - Persistent learned-answers database (`qa_memory.json`) that records every resolved custom dropdown and text prompt across runs.
3. **`question_engine.py`**
   - Deterministic + heuristic + canonical narrative engine that maps arbitrary ATS questions, checkboxes, radio groups, and React-Select comboboxes to your profile and canonical stories.
   - Includes `parse_career_xpert_v4_2_output()` to extract Phase 6 (` ```markdown `) and Phase 7 (` ```text `) from your Gemini Gem output.
4. **`resume_bridge.py`**
   - Automatically matches existing tailored PDFs (`Resume_Candidate Name_<Company> <Role>.pdf`) from `~/Downloads/` or `compiled_resumes/`, or compiles Phase 6 markdown on the fly via your Google Apps Script webhook.
5. **`self_healer.py`**
   - Multi-stage DOM recovery engine for React-Select (`[role="combobox"]`) async dropdowns, synthetic event injection, and diagnostic logging (`logs/healing_ledger.json`).
6. **`playwright_fillers.py`**
   - Supports **Greenhouse** (including the universal `embed/job_app` bypass for corporate redirects like Anduril and pre-flight API validation via `boards-api.greenhouse.io`), **Lever** (`/apply`), and **Ashby** (`/application`).
   - Operates in **Safe Staging Mode (`dry_run=True`)** by default: populates all fields, attaches the PDF resume, outlines populated inputs in green, and captures a full-page verification screenshot (`staged_screenshots/`).
7. **`generate_review_dashboard.py`**
   - Compiles `staged_review_dashboard.html` for visual inspection of all staged applications.

---

## 🚀 Quick Start Commands

```bash
# Run a test batch across Greenhouse, Lever, Ashby, and corporate-redirected Greenhouse
/Users/me/.gemini/antigravity/scratch/career-radar-v3/.venv/bin/python3 \
  /Users/me/Documents/Extensions_\&_Builder_File/career-radar-v3/auto_applier/batch_runner.py --limit 1

# Rebuild the visual HTML review dashboard
/Users/me/.gemini/antigravity/scratch/career-radar-v3/.venv/bin/python3 \
  /Users/me/Documents/Extensions_\&_Builder_File/career-radar-v3/auto_applier/generate_review_dashboard.py
```
