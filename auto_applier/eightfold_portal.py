"""Eightfold careers portals (Microsoft, Starbucks, Qualcomm): create or sign in to the candidate account, then
record the application's questions. Never submits an application.

Clicks are limited to the sign-up / sign-in box while it is open. Once signed in, the only clicks allowed are
step navigation ("Next", "Continue", "Save"); any button that reads like a final submit is refused in code.
Every step is logged with a screenshot under logs/eightfold/<site>/.
"""
import json
import os
import re
import time
from typing import Dict, List, Optional

import persona
from email_code_fetcher import _load_env_vars, fetch_portal_code

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(BASE_DIR, "logs", "eightfold")
VAULT = os.path.join(BASE_DIR, "ats_accounts_vault.json")
QUESTIONS = os.path.join(BASE_DIR, "logs", "eightfold", "questions.json")

AUTH_CLOSE = "[aria-label='Close candidate authentication modal']"
AUTH_BUTTONS = ["Create an account", "Sign Up", "Create Account", "Submit", "Continue", "Next", "Verify", "Sign in", "Sign In", "Log in"]
NAV_BUTTONS = ["Next", "Continue", "Save and continue", "Save & continue", "Save"]
FINAL_SUBMIT = re.compile(r"submit|send application|finish|complete application|apply now|^apply$", re.I)

DUMP_JS = """() => {
  const vis = e => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
                     return r.width > 0 && r.height > 0 && s.visibility !== 'hidden'; };
  const labelOf = e => {
    if (e.labels && e.labels[0]) return e.labels[0].innerText;
    const id = e.getAttribute('aria-labelledby'); if (id) { const l = document.getElementById(id.split(' ')[0]); if (l) return l.innerText; }
    const fs = e.closest('fieldset'); const lg = fs && fs.querySelector('legend'); if (lg) return lg.innerText;
    return e.getAttribute('aria-label') || e.placeholder || e.name || '';
  };
  const out = [];
  document.querySelectorAll('input,select,textarea,[role=combobox],[role=radiogroup]').forEach(e => {
    if (!vis(e) || e.type === 'hidden') return;
    const opts = e.tagName === 'SELECT' ? [...e.options].map(o => o.text.trim()).slice(0, 30) : [];
    out.push({tag: e.tagName.toLowerCase(), type: e.type || e.getAttribute('role') || '', label: (labelOf(e) || '').trim().slice(0, 200),
              required: e.required || e.getAttribute('aria-required') === 'true', name: e.name || e.id || '', options: opts,
              value_set: !!(e.value && e.type !== 'checkbox' && e.type !== 'radio') || !!e.checked});
  });
  const buttons = [...document.querySelectorAll('button,a[role=button],input[type=submit]')].filter(vis)
    .map(b => (b.innerText || b.value || b.getAttribute('aria-label') || '').trim()).filter(Boolean);
  const errors = [...document.querySelectorAll('[role=alert],[class*=error i]')].filter(vis).map(e => e.innerText.trim()).filter(Boolean).slice(0, 5);
  const challenge = [...document.querySelectorAll('iframe')].some(f => /recaptcha\\/api2\\/bframe/.test(f.src) && vis(f));
  return {url: location.href, fields: out, buttons, errors, challenge};
}"""


def _contact() -> Dict:
    prof = persona.profile()
    c, ident = prof.get("contact") or {}, prof.get("identity") or {}
    return {"email": c.get("email", ""), "first": ident.get("first_name", ""), "last": ident.get("last_name", ""),
            "phone": c.get("phone_digits") or c.get("phone", "")}


def _password() -> str:
    env = _load_env_vars()
    return env.get("WORKDAY_PASSWORD", "").strip()


def save_credential(domain: str, url: str, username: str, password: str) -> None:
    """Adds or updates the portal login in the ATS vault (same store as the other saved sign-ins)."""
    with open(VAULT, "r", encoding="utf-8") as f:
        data = json.load(f)
    rows = data.setdefault("other_ats_accounts", [])
    for r in rows:
        if r.get("domain") == domain and (r.get("username") or "").lower() == username.lower():
            r.update(url=url, password=password)
            break
    else:
        rows.append({"domain": domain, "url": url, "username": username, "password": password})
    tmp = VAULT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, VAULT)


class Run:
    def __init__(self, page, site: str):
        self.page, self.site = page, site
        self.dir = os.path.join(LOG_DIR, site)
        os.makedirs(self.dir, exist_ok=True)
        self.n = 0
        self.log: List[Dict] = []

    def snap(self, note: str) -> Dict:
        self.n += 1
        info = self.page.evaluate(DUMP_JS, isolated_context=False)
        info["note"] = note
        self.page.screenshot(path=os.path.join(self.dir, f"{self.n:02d}_{re.sub(r'[^a-z0-9]+', '_', note.lower())[:40]}.png"))
        self.log.append(info)
        with open(os.path.join(self.dir, "steps.json"), "w", encoding="utf-8") as f:
            json.dump(self.log, f, indent=1)
        print(f"[{self.site}] step {self.n}: {note} | fields={[(x['type'], x['label'][:40]) for x in info['fields']][:8]} "
              f"| errors={info['errors'][:2]} | challenge={info['challenge']}")
        return info

    def click_text(self, labels: List[str], scope=None) -> Optional[str]:
        scope = scope or self.page
        for t in labels:
            # buttons and links only: a heading or label with the same words must never be "clicked"
            name = re.compile(rf"^\s*{re.escape(t)}\s*$", re.I)
            loc = scope.get_by_role("button", name=name)
            if not loc.count():
                loc = scope.get_by_role("link", name=name)
            for i in range(loc.count()):
                el = loc.nth(i)
                if el.is_visible():
                    # a real pointer click: these forms ignore synthetic element clicks
                    el.scroll_into_view_if_needed()
                    bb = el.bounding_box()
                    if bb:
                        self.page.mouse.click(bb["x"] + bb["width"] / 2, bb["y"] + bb["height"] / 2)
                    else:
                        el.click()
                    return t
        return None

    def wait_for_challenge(self) -> None:
        deadline = time.time() + 240
        warned = False
        while time.time() < deadline:
            if not self.page.evaluate(DUMP_JS, isolated_context=False)["challenge"]:
                return
            if not warned:
                print(f"[{self.site}] CAPTCHA shown: please solve it in the open Chrome window (waiting up to 4 min)")
                warned = True
            self.page.wait_for_timeout(3000)


def auth_box(page):
    """The sign-up / sign-in box: the closest ancestor of its close button that also holds its other controls."""
    close = page.locator(AUTH_CLOSE)
    if not close.count() or not close.first.is_visible():
        return None
    close.first.evaluate("""b => {
        document.querySelectorAll('[data-cr-auth]').forEach(e => e.removeAttribute('data-cr-auth'));
        let n = b.parentElement;
        while (n && n.querySelectorAll('button, input, a').length < 3) n = n.parentElement;
        if (n) n.setAttribute('data-cr-auth', '1');
    }""")
    return page.locator("[data-cr-auth]").first


def pick_option(page, loc, text: str, pattern: str) -> bool:
    """Type-ahead dropdowns only accept a picked item: type like a person, then choose the matching list entry."""
    rx = re.compile(pattern, re.I)
    loc.click()
    loc.fill("")
    loc.press_sequentially(text, delay=60)
    page.wait_for_timeout(1500)
    for cand in (page.get_by_role("option", name=rx), page.locator("li:visible, [role=option]:visible, [class*=option i]:visible").filter(has_text=rx)):
        for i in range(min(cand.count(), 6)):
            el = cand.nth(i)
            if el.is_visible() and rx.search((el.inner_text() or "").strip()):
                bb = el.bounding_box()
                if bb:
                    page.mouse.click(bb["x"] + bb["width"] / 2, bb["y"] + bb["height"] / 2)
                    page.wait_for_timeout(600)
                    return True
    loc.press("ArrowDown")
    loc.press("Enter")
    page.wait_for_timeout(600)
    return False


def google_signup(run: Run, email: str, wait_s: int = 300) -> str:
    """'Sign up using Google': pick the user's account in Google's chooser. Google's own password / 2-step pages
    are left to the user in the visible window; this waits for them and never types a Google password."""
    page = run.page
    box = auth_box(page)
    run.click_text(["Sign up using Google"], scope=box)
    deadline, told = time.time() + wait_s, False
    while time.time() < deadline:
        page.wait_for_timeout(2500)
        pages = [pg for pg in page.context.pages if not pg.is_closed()]
        google = next((pg for pg in pages if "accounts.google.com" in pg.url), None)
        if google:
            chooser = google.locator(f"[data-identifier='{email}'], [data-email='{email}']")
            if chooser.count() and chooser.first.is_visible():
                chooser.first.click()
                continue
            consent = google.get_by_role("button", name=re.compile(r"^(continue|allow)$", re.I))
            if consent.count() and consent.first.is_visible() and "consent" in google.url:
                consent.first.click()
                continue
            if not told:
                print(f"[{run.site}] Google is asking you to sign in: please finish it in the open Chrome window "
                      f"(waiting up to {wait_s // 60} min)")
                told = True
            continue
        if auth_box(page) is None and "careers" in page.url:
            return "signed_in"
    return "google_signin_not_finished"


def authenticate(run: Run, contact: Dict, password: str, mode: str = "create") -> str:
    """Drives the candidate sign-up / sign-in box. Returns 'signed_in', 'exists', or a reason it stopped."""
    page = run.page
    if mode == "create":
        box = auth_box(page)
        if box is not None:
            run.click_text(["Create an account", "Sign Up"], scope=box)
            page.wait_for_timeout(2500)
    for _ in range(int(os.environ.get("EF_AUTH_STEPS", "10"))):
        if not page.locator(AUTH_CLOSE).count() or not page.locator(AUTH_CLOSE).first.is_visible():
            return "signed_in"
        info = run.snap("auth step")
        run.wait_for_challenge()
        if any(re.search(r"account (?:already )?exists|already registered|email is already", e, re.I) for e in info["errors"]):
            return "exists"
        if any(re.search(r"incorrect|invalid password|wrong password", e, re.I) for e in info["errors"]):
            return "password_rejected"
        # sign-up offered only through an identity provider (Microsoft careers): use the user's Google account
        if (mode == "create" and not any(f["type"] in ("email", "password", "text") for f in info["fields"])
                and any(re.match(r"sign up using google", b, re.I) for b in info["buttons"])):
            return google_signup(run, contact["email"])
        step_started = time.time()
        box = auth_box(page)
        if box is None:
            return "signed_in"
        inputs = box.locator("input:visible, select:visible, textarea:visible")
        # one-digit-per-box verification code: fetch once, type a digit into each box
        digit_boxes = box.locator("input[maxlength='1']:visible, input[type=text]:visible, input[type=tel]:visible, input[type=number]:visible")
        if digit_boxes.count() >= 4:
            code = fetch_portal_code(["eightfold", run.site, "microsoft", "starbucks", "qualcomm"], step_started - 60, 150)
            if not code:
                return "no_code_email"
            for k, ch in enumerate(code[:digit_boxes.count()]):
                digit_boxes.nth(k).fill(ch)
            page.wait_for_timeout(4000)
            if box.locator("input[type=text]:visible, input[type=tel]:visible, input[type=number]:visible").count() >= 4:
                run.click_text(["Verify", "Submit", "Continue", "Next"], scope=box)
                page.wait_for_timeout(4000)
            continue
        for i in range(inputs.count()):
            loc = inputs.nth(i)
            meta = loc.evaluate("""e => ({type: e.type || '', name: (e.name || e.id || '').toLowerCase(), checked: !!e.checked,
                value: e.value || '', label: ((e.labels && e.labels[0] && e.labels[0].innerText) || e.getAttribute('aria-label')
                || e.placeholder || '').toLowerCase()})""")
            lab, typ = meta["label"] + " " + meta["name"], meta["type"]
            try:
                if typ == "checkbox":
                    if re.search(r"agree|privacy|terms|consent", lab) and not meta["checked"]:
                        loc.check()
                elif "country" in lab and (not meta["value"] or any("country" in e.lower() for e in info["errors"])):
                    pick_option(page, loc, "United States", r"^\s*United States( of America)?\s*$")
                elif typ == "radio":
                    # Microsoft "AI-insights visibility": the user chose "Yes, allow" (5 Dec 2026)
                    if re.match(r"\s*yes,? allow .*recruit", lab) and not meta["checked"]:
                        loc.check(force=True)
                    continue
                elif typ == "hidden" or meta["value"]:
                    continue
                elif typ == "email" or "email" in lab:
                    loc.fill(contact["email"])
                elif typ == "password":
                    loc.fill(password)
                elif "first" in lab:
                    loc.fill(contact["first"])
                elif "last" in lab:
                    loc.fill(contact["last"])
                elif re.search(r"code|otp|verification|passcode", lab):
                    code = fetch_portal_code(["eightfold", run.site, "microsoft", "starbucks", "qualcomm"], step_started - 60, 120)
                    if not code:
                        return "no_code_email"
                    loc.fill(code)
            except Exception as e:
                print(f"[{run.site}] could not fill '{lab[:40]}': {type(e).__name__}")
        # only buttons inside the open sign-up box
        wanted = (["Create Password", "Set Password"] + AUTH_BUTTONS[3:] if mode == "create"
                  else ["Sign in", "Sign In", "Log in", "Use password", "Continue", "Next", "Submit"])
        clicked = run.click_text(wanted, scope=box)
        if not clicked:
            return "no_button"
        page.wait_for_timeout(4500)
    return "too_many_steps"


def record_application(run: Run, max_steps: int = 8) -> List[Dict]:
    """Walks the application with step navigation only, recording each page's questions. Never clicks a final submit."""
    pages = []
    # cookie banner and the privacy notice that opens an application (not a submission)
    for _ in range(3):
        run.page.wait_for_timeout(2500)
        if not run.click_text(["Agree", "Accept", "Accept all", "Agree & Continue", "I Agree", "Agree and Continue"]):
            break
    run.page.wait_for_timeout(3000)
    for _ in range(max_steps):
        info = run.snap("application page")
        pages.append(info)
        nav = [b for b in info["buttons"] if any(b.strip().lower() == x.lower() for x in NAV_BUTTONS)]
        if not nav or any(FINAL_SUBMIT.search(b) for b in info["buttons"] if b not in nav and b.lower().startswith(("submit", "send"))):
            break   # reached the end (final submit visible) or nothing to step through: stop here, it stays a draft
        if any(x["required"] and not x["value_set"] for x in info["fields"]):
            break   # required answers missing on this page: recorded; filling is the answer engine's job
        clicked = run.click_text(NAV_BUTTONS)
        if not clicked or FINAL_SUBMIT.search(clicked):
            break
        run.page.wait_for_timeout(3500)
    # keep a running catalogue of every question seen per site
    try:
        cat = json.load(open(QUESTIONS)) if os.path.exists(QUESTIONS) else {}
    except ValueError:
        cat = {}
    seen = cat.setdefault(run.site, {})
    for pg in pages:
        for f in pg["fields"]:
            if f["label"]:
                seen.setdefault(f["label"], {"type": f["type"], "required": f["required"], "options": f["options"]})
    os.makedirs(os.path.dirname(QUESTIONS), exist_ok=True)
    with open(QUESTIONS, "w", encoding="utf-8") as fh:
        json.dump(cat, fh, indent=1)
    return pages
