from playwright.sync_api import sync_playwright
import json

URLS = {
    "greenhouse_react": "https://job-boards.greenhouse.io/anthropic/jobs/5398328008",
    "greenhouse_anduril": "https://boards.greenhouse.io/andurilindustries/jobs/5241160007?gh_jid=5241160007",
    "lever": "https://jobs.lever.co/veeva/3ca8c6a3-40ba-4c1d-98c0-b7b3a5d9762c/apply",
    "ashby": "https://jobs.ashbyhq.com/openai/8fb1615c-34bf-47c4-a1d1-b7b2f836bbd3/application"
}

JS_EXTRACT = """() => {
    const els = Array.from(document.querySelectorAll('input, textarea, select, [role="combobox"], button[type="submit"], input[type="submit"]'));
    return els.map(el => {
        let label = '';
        if (el.id) {
            const lbls = Array.from(document.querySelectorAll('label'));
            const match = lbls.find(l => l.getAttribute('for') === el.id);
            if (match) label = match.innerText.trim();
        }
        if (!label && el.closest('label')) {
            label = el.closest('label').innerText.trim();
        }
        if (!label) {
            const parent = el.closest('.field, .application-question, .select__control, [class*="field"], [class*="question"], [class*="input-wrapper"]');
            if (parent) {
                const lblEl = parent.querySelector('label, .label, [class*="label"]');
                if (lblEl) label = lblEl.innerText.trim();
            }
        }
        return {
            tag: el.tagName.toLowerCase(),
            type: el.getAttribute('type') || '',
            id: el.id || '',
            name: el.getAttribute('name') || '',
            role: el.getAttribute('role') || '',
            ariaLabel: el.getAttribute('aria-label') || '',
            placeholder: el.getAttribute('placeholder') || '',
            required: el.required || el.getAttribute('aria-required') === 'true',
            label: label.replace(/\\s+/g, ' ').slice(0, 90)
        };
    });
}"""

def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        for name, url in URLS.items():
            page = browser.new_page()
            print(f"\n================ {name.upper()} ({url}) ================")
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=25000)
                page.wait_for_timeout(3500)
                print("Final URL:", page.url)
                print("Title:", page.title())
                fields = page.evaluate(JS_EXTRACT)
                print(f"Found {len(fields)} interactive form elements:")
                for f in fields:
                    if f["type"] == "hidden":
                        continue
                    print(" ", json.dumps(f))
            except Exception as e:
                print("Error:", e)
            finally:
                page.close()
        browser.close()

if __name__ == "__main__":
    main()
