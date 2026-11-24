import html
import json
import os
from datetime import datetime
from typing import Any, Dict, List

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SUMMARY_PATH = os.path.join(BASE_DIR, "logs", "latest_suite_summary.json")
LEDGER_PATH = os.path.join(BASE_DIR, "logs", "healing_ledger.json")
OUT_HTML_PATH = os.path.join(BASE_DIR, "staged_review_dashboard.html")


def build_dashboard() -> str:
    results: List[Dict[str, Any]] = []
    if os.path.exists(SUMMARY_PATH):
        with open(SUMMARY_PATH, "r", encoding="utf-8") as f:
            results = json.load(f)

    ledger_events: List[Dict[str, Any]] = []
    if os.path.exists(LEDGER_PATH):
        with open(LEDGER_PATH, "r", encoding="utf-8") as f:
            ledger_events = json.load(f).get("events", [])

    total_jobs = len(results)
    staged_ok = sum(1 for r in results if r.get("status") == "staged_ready")
    total_fields = sum(len(r.get("fields_filled", [])) for r in results)
    total_errors = sum(len(r.get("errors", [])) for r in results)
    avg_sec = round(sum(r.get("duration_sec", 0.0) for r in results) / max(total_jobs, 1), 1)

    cards_html = []
    for idx, r in enumerate(results, 1):
        ats = (r.get("ats") or "unknown").upper()
        comp = html.escape(r.get("company") or "")
        title = html.escape(r.get("job_title") or "")
        f_url = html.escape(r.get("final_url") or r.get("original_url") or "#")
        res_name = html.escape(os.path.basename(r.get("resume_pdf") or ""))
        res_src = html.escape(r.get("resume_source") or "")
        dur = r.get("duration_sec", 0.0)
        shot = r.get("screenshot_path") or ""
        rel_shot = os.path.relpath(shot, BASE_DIR) if shot and os.path.exists(shot) else ""
        errs = r.get("errors") or []

        rows_html = []
        for ff in r.get("fields_filled", []):
            ftype = html.escape(str(ff.get("type", "")))
            flbl = html.escape(str(ff.get("label", "")))
            fval = html.escape(str(ff.get("value", "")))
            rows_html.append(
                f"<tr><td><span class='tag'>{ftype}</span></td><td>{flbl}</td><td class='val'>{fval}</td></tr>"
            )

        err_block = ""
        if errs:
            err_items = "".join(f"<li>{html.escape(str(e)[:220])}</li>" for e in errs)
            err_block = f"<div class='err-box'><strong>Diagnostic Alerts ({len(errs)}):</strong><ul>{err_items}</ul></div>"

        img_block = (
            f"<a href='{html.escape(rel_shot)}' target='_blank'>"
            f"<img src='{html.escape(rel_shot)}' alt='Staged Screenshot' class='shot-img'/>"
            f"</a>"
            if rel_shot
            else "<div class='no-shot'>No screenshot</div>"
        )

        cards_html.append(f"""
        <div class="job-card">
          <div class="job-header">
            <div>
              <span class="ats-badge ats-{ats.lower()}">{ats}</span>
              <span class="status-badge">{html.escape(r.get('status', '').upper())}</span>
              <h2>{comp} — {title}</h2>
              <div class="meta">
                <span>⏱️ <strong>{dur}s</strong></span>
                <span>📄 <strong>{res_name}</strong> ({res_src})</span>
                <span>✅ <strong>{len(r.get('fields_filled', []))} fields populated</strong></span>
              </div>
            </div>
            <div class="actions" style="display:flex; gap:8px; flex-wrap:wrap;">
              <button class="btn-submit" onclick="approveAndSubmit({idx}, '{f_url}', '{comp}', '{title}')" id="approveBtn_{idx}">🚀 Approve & Auto-Submit</button>
              <a href="{f_url}#cr_auto=submit" target="_blank" class="btn-ext">🛡️ Submit via Extension Tab ↗</a>
              <a href="{f_url}" target="_blank" class="btn-primary">Open Portal ↗</a>
            </div>
          </div>
          {err_block}
          <div class="job-grid">
            <div class="table-wrap">
              <table>
                <thead>
                  <tr><th>Widget</th><th>Question / Field Label</th><th>Injected Value</th></tr>
                </thead>
                <tbody>
                  {''.join(rows_html)}
                </tbody>
              </table>
            </div>
            <div class="shot-wrap">
              <div class="shot-caption">Full-Page Verification Snapshot (Click to Zoom)</div>
              {img_block}
            </div>
          </div>
        </div>
        """)

    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<title>Career Radar — Autonomous Overnight Applier Review Queue</title>
<style>
  :root {{
    --bg: #0b0f19;
    --panel: #131a2a;
    --border: #232f46;
    --text: #e2e8f0;
    --muted: #94a3b8;
    --accent: #10b981;
    --blue: #3b82f6;
    --purple: #8b5cf6;
    --amber: #f59e0b;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    padding: 32px;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: var(--bg);
    color: var(--text);
  }}
  header {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    border-bottom: 1px solid var(--border);
    padding-bottom: 20px;
    margin-bottom: 28px;
  }}
  h1 {{ margin: 0 0 6px 0; font-size: 24px; }}
  .sub {{ color: var(--muted); font-size: 14px; }}
  .kpi-row {{
    display: grid;
    grid-template-columns: repeat(5, 1fr);
    gap: 16px;
    margin-bottom: 28px;
  }}
  .kpi {{
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 16px 20px;
  }}
  .kpi .num {{ font-size: 28px; font-weight: 700; color: var(--accent); }}
  .kpi .lbl {{ font-size: 12px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.05em; margin-top: 4px; }}
  .job-card {{
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 24px;
    margin-bottom: 24px;
  }}
  .job-header {{
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    margin-bottom: 18px;
  }}
  .job-header h2 {{ margin: 8px 0; font-size: 20px; }}
  .meta {{ display: flex; gap: 20px; color: var(--muted); font-size: 13px; }}
  .ats-badge {{
    display: inline-block;
    padding: 3px 10px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.05em;
  }}
  .ats-greenhouse {{ background: rgba(16, 185, 129, 0.18); color: #34d399; border: 1px solid rgba(16,185,129,0.4); }}
  .ats-lever {{ background: rgba(59, 130, 246, 0.18); color: #60a5fa; border: 1px solid rgba(59,130,246,0.4); }}
  .ats-ashby {{ background: rgba(139, 92, 246, 0.18); color: #a78bfa; border: 1px solid rgba(139,92,246,0.4); }}
  .status-badge {{
    display: inline-block;
    padding: 3px 10px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 600;
    background: rgba(245, 158, 11, 0.15);
    color: var(--amber);
    margin-left: 6px;
  }}
  .btn-primary {{
    background: var(--blue);
    color: #fff;
    text-decoration: none;
    padding: 9px 16px;
    border-radius: 8px;
    font-size: 13px;
    font-weight: 600;
  }}
  .btn-submit {{
    background: var(--accent);
    color: #090d16;
    border: none;
    cursor: pointer;
    padding: 9px 16px;
    border-radius: 8px;
    font-size: 13px;
    font-weight: 800;
  }}
  .btn-ext {{
    background: rgba(16, 185, 129, 0.14);
    border: 1px solid var(--accent);
    color: var(--accent);
    text-decoration: none;
    padding: 9px 14px;
    border-radius: 8px;
    font-size: 13px;
    font-weight: 700;
  }}
  .job-grid {{
    display: grid;
    grid-template-columns: 1.35fr 0.65fr;
    gap: 20px;
    align-items: start;
  }}
  .table-wrap {{
    max-height: 540px;
    overflow-y: auto;
    border: 1px solid var(--border);
    border-radius: 8px;
  }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ padding: 9px 12px; border-bottom: 1px solid var(--border); text-align: left; vertical-align: top; }}
  th {{ background: #192236; color: var(--muted); position: sticky; top: 0; font-size: 11px; text-transform: uppercase; }}
  td.val {{ color: #a7f3d0; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; }}
  .tag {{
    background: #1e293b;
    color: #cbd5e1;
    padding: 2px 7px;
    border-radius: 4px;
    font-size: 11px;
    font-family: monospace;
  }}
  .shot-wrap {{
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 10px;
    background: #0d1322;
    max-height: 540px;
    overflow-y: auto;
  }}
  .shot-caption {{ font-size: 11px; color: var(--muted); margin-bottom: 8px; text-align: center; }}
  .shot-img {{ width: 100%; border-radius: 6px; display: block; }}
  .err-box {{
    background: rgba(239, 68, 68, 0.12);
    border: 1px solid rgba(239, 68, 68, 0.4);
    color: #fca5a5;
    padding: 12px 16px;
    border-radius: 8px;
    margin-bottom: 16px;
    font-size: 12px;
  }}
</style>
</head>
<body>
  <header>
    <div>
      <h1>🎯 Career Radar — Autonomous Applier Staging Queue</h1>
      <div class="sub">Persona Locked: <strong>Career Xpert v4.2 - The Hybrid Architect Edition</strong> | Isolated Prototype (Live Radar Untouched)</div>
    </div>
    <div class="sub">Generated: {datetime.now().strftime("%Y-%m-%d %I:%M:%S %p")}</div>
  </header>

  <div class="kpi-row">
    <div class="kpi"><div class="num">{staged_ok}/{total_jobs}</div><div class="lbl">Applications Staged Ready</div></div>
    <div class="kpi"><div class="num">{total_fields}</div><div class="lbl">Form Fields Auto-Populated</div></div>
    <div class="kpi"><div class="num">{avg_sec}s</div><div class="lbl">Avg Fill Time Per Role</div></div>
    <div class="kpi"><div class="num">{len(ledger_events)}</div><div class="lbl">Self-Healing Combobox Actions</div></div>
    <div class="kpi"><div class="num">{total_errors}</div><div class="lbl">Unresolved Field Errors</div></div>
  </div>

  {''.join(cards_html)}
  <script>
    async function approveAndSubmit(idx, url, company, title) {{
      const btn = document.getElementById('approveBtn_' + idx);
      if (btn) {{
        btn.disabled = true;
        btn.textContent = '🤖 Launching Live Auto-Submit...';
      }}
      try {{
        const res = await fetch('/api/auto-apply-by-url', {{
          method: 'POST',
          headers: {{ 'Content-Type': 'application/json' }},
          body: JSON.stringify({{ url, company, title, submit_mode: 'submit' }})
        }});
        const d = await res.json();
        const st = (d.report && d.report.status) || d.status || 'done';
        if (btn) {{
          btn.disabled = false;
          btn.textContent = st === 'submitted' ? '✅ Submitted Live!' : ('⚠️ ' + st);
        }}
      }} catch (e) {{
        if (btn) {{
          btn.disabled = false;
          btn.textContent = '❌ Error';
        }}
      }}
    }}
  </script>
</body>
</html>
"""
    with open(OUT_HTML_PATH, "w", encoding="utf-8") as f:
        f.write(doc)
    return OUT_HTML_PATH


if __name__ == "__main__":
    p = build_dashboard()
    print("Dashboard written to:", p)
