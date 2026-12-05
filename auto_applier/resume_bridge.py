import base64
import glob
import os
import re
import shutil
from typing import Dict, Optional, Tuple
import httpx
try:
    import persona
except ImportError:
    from auto_applier import persona

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
COMPILED_DIR = os.path.join(BASE_DIR, "compiled_resumes")
DOWNLOADS_DIR = os.path.expanduser("~/Downloads")

DEFAULT_APPS_SCRIPT_WEBHOOK = os.getenv("APPS_SCRIPT_WEBHOOK_URL", "").strip()


def format_clean_job_title(company: str, job_title: str) -> str:
    """
    Mirrors Career Radar's exact file naming normalization so that generated PDFs
    always follow 'Resume_<Full Name>_<Company> <Title>.pdf' (name from applicant_profile.json).
    """
    clean_title = re.sub(r"\s*[\(\[].*?[\)\]]", "", job_title or "Program Manager")
    clean_title = re.split(r"[,|/]|\s+[\-–—]\s+", clean_title)[0].strip()
    clean_title = re.sub(r"\s+(III|II|IV|I)\b", "", clean_title, flags=re.I)
    clean_title = re.sub(r"\s+", " ", clean_title).strip()

    if company:
        comp_clean = re.sub(r"(?i)\s+(Industries|LLC|Inc\.?|Corp\.?|Corporation|Systems)", "", company).strip()
        if comp_clean and comp_clean.lower() not in clean_title.lower():
            clean_title = f"{comp_clean} {clean_title}"

    clean_title = re.sub(r"[^a-zA-Z0-9\s-]", "", clean_title).strip()
    clean_title = re.sub(r"\s+", " ", clean_title)
    return clean_title or "Program Manager"


def resolve_resume_pdf(company: str, job_title: str, allow_fallback_copy: bool = True) -> Tuple[Optional[str], str]:
    """
    Locates the tailored PDF resume for (company, job_title).
    Returns (absolute_pdf_path, resolution_source).
    """
    os.makedirs(COMPILED_DIR, exist_ok=True)
    clean_title = format_clean_job_title(company, job_title)
    expected_filename = f"{persona.resume_file_prefix()}{clean_title}.pdf"

    # 1. Check exact match in compiled_resumes or ~/Downloads
    for directory in (COMPILED_DIR, DOWNLOADS_DIR):
        candidate = os.path.join(directory, expected_filename)
        if os.path.exists(candidate) and os.path.getsize(candidate) > 1000:
            return candidate, "exact_match"

    # 2. Check company + role-title keyword match across BOTH compiled_resumes/ and ~/Downloads/
    comp_token = re.sub(r"[^a-zA-Z0-9]", "", (company or "").split()[0]).lower() if company else ""
    title_words = [
        w.lower()
        for w in re.findall(r"[a-zA-Z]{4,}", job_title or "")
        if w.lower() not in ("manager", "senior", "lead", "principal", "director", "specialist", "associate", "staff", "head")
    ]
    all_resumes = sorted(
        glob.glob(os.path.join(COMPILED_DIR, persona.resume_file_prefix() + "*.pdf"))
        + glob.glob(os.path.join(DOWNLOADS_DIR, persona.resume_file_prefix() + "*.pdf")),
        key=os.path.getmtime,
        reverse=True
    )
    if comp_token and len(comp_token) >= 2:
        for path in all_resumes:
            base_low = os.path.basename(path).lower()
            base_alnum = re.sub(r"[^a-z0-9]", "", base_low)
            if comp_token in base_alnum and os.path.getsize(path) > 1000:
                if not title_words or any(tw in base_low for tw in title_words):
                    return path, f"company_role_match ({os.path.basename(path)})"

    # 3. Permanently block cross-company fallbacks: NEVER attach another company's tailored resume!
    return None, f"missing_company_resume ({company or 'unspecified'})"


def compile_markdown_via_webhook(
    markdown_text: str,
    company: str,
    job_title: str,
    webhook_url: str = DEFAULT_APPS_SCRIPT_WEBHOOK
) -> Dict[str, str]:
    """
    Sends Phase 6 markdown from Career Xpert v4.2 directly to the Google Apps Script
    webhook and saves the resulting PDF to both compiled_resumes/ and ~/Downloads/.
    """
    os.makedirs(COMPILED_DIR, exist_ok=True)
    clean_title = format_clean_job_title(company, job_title)
    out_filename = f"{persona.resume_file_prefix()}{clean_title}.pdf"
    out_path = os.path.join(COMPILED_DIR, out_filename)

    with httpx.Client(follow_redirects=True, timeout=90.0) as client:
        resp = client.post(
            webhook_url,
            json={"markdown": markdown_text.strip(), "jobTitle": clean_title},
            headers={"Content-Type": "application/json"}
        )
        resp.raise_for_status()
        data = resp.json()
        if data.get("status") != "success" or not data.get("pdfBase64"):
            raise RuntimeError(f"Webhook returned error: {data}")

        pdf_bytes = base64.b64decode(data["pdfBase64"])
        with open(out_path, "wb") as f:
            f.write(pdf_bytes)

        # Also mirror to ~/Downloads so user sees it alongside extension downloads
        dl_path = os.path.join(DOWNLOADS_DIR, out_filename)
        with open(dl_path, "wb") as f:
            f.write(pdf_bytes)

        return {
            "status": "success",
            "filename": out_filename,
            "path": out_path,
            "downloads_path": dl_path,
            "size_bytes": str(len(pdf_bytes))
        }
