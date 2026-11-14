import os
import re
import json
import logging
import httpx
from taxonomy import ATS_TARGETS

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("discover_new_ats")

SERPER_ENDPOINT = "https://google.serper.dev/search"

METRO_QUERIES = [
    'site:boards.greenhouse.io ("Program Manager" OR "BizOps" OR "Strategy & Operations" OR "Chief of Staff") ("Seattle" OR "Austin" OR "Denver" OR "Portland")',
    'site:jobs.ashbyhq.com ("Program Manager" OR "BizOps" OR "Strategy & Operations" OR "Chief of Staff") ("Seattle" OR "Austin" OR "Denver" OR "Portland")',
    'site:jobs.lever.co ("Program Manager" OR "BizOps" OR "Strategy & Operations" OR "Chief of Staff") ("Seattle" OR "Austin" OR "Denver" OR "Portland")',
]

def extract_slug(ats_type: str, url: str) -> str:
    if not url:
        return ""
    if ats_type == "greenhouse":
        m = re.search(r"boards(?:\.eu)?\.greenhouse\.io/(?:embed/job_board\?for=)?([a-zA-Z0-9_\-]+)", url)
        if m:
            return m.group(1).lower()
    elif ats_type == "ashby":
        m = re.search(r"jobs\.ashbyhq\.com/([a-zA-Z0-9_\-]+)", url)
        if m:
            return m.group(1).lower()
    elif ats_type == "lever":
        m = re.search(r"jobs\.lever\.co/([a-zA-Z0-9_\-]+)", url)
        if m:
            return m.group(1).lower()
    return ""

async def verify_slug(client: httpx.AsyncClient, ats_type: str, slug: str) -> bool:
    if not slug or len(slug) < 2 or slug in ("embed", "jobs", "search", "apply"):
        return False
    try:
        if ats_type == "greenhouse":
            r = await client.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", timeout=5.0)
            return r.status_code == 200
        elif ats_type == "ashby":
            r = await client.get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}", timeout=5.0)
            return r.status_code == 200
        elif ats_type == "lever":
            r = await client.get(f"https://api.lever.co/v0/postings/{slug}?mode=json", timeout=5.0)
            return r.status_code == 200
    except Exception:
        pass
    return False

async def discover_new_slugs(api_key: str = None):
    key = api_key or os.getenv("SERPER_API_KEY", "")
    if not key:
        logger.info("SERPER_API_KEY is not set. Skipping live Google Serper ATS slug harvesting safely.")
        return {"greenhouse": [], "ashby": [], "lever": []}

    discovered = {"greenhouse": set(), "ashby": set(), "lever": set()}
    existing = {
        "greenhouse": set(ATS_TARGETS.get("greenhouse", [])),
        "ashby": set(ATS_TARGETS.get("ashby", [])),
        "lever": set(ATS_TARGETS.get("lever", [])),
    }

    async with httpx.AsyncClient(headers={"X-API-KEY": key, "Content-Type": "application/json"}) as serper_client:
        for q in METRO_QUERIES:
            ats_type = "greenhouse" if "greenhouse.io" in q else "ashby" if "ashbyhq.com" in q else "lever"
            try:
                logger.info(f"Querying Serper for {ats_type} leadership roles...")
                resp = await serper_client.post(SERPER_ENDPOINT, json={"q": q, "num": 40}, timeout=10.0)
                if resp.status_code == 200:
                    data = resp.json()
                    for item in data.get("organic", []):
                        link = item.get("link", "")
                        slug = extract_slug(ats_type, link)
                        if slug and slug not in existing[ats_type]:
                            discovered[ats_type].add(slug)
            except Exception as e:
                logger.warning(f"Serper query failed for {ats_type}: {e}")

    # Verify newly discovered slugs
    verified_new = {"greenhouse": [], "ashby": [], "lever": []}
    async with httpx.AsyncClient(headers={"User-Agent": "Mozilla/5.0"}) as verify_client:
        for ats_type, slugs in discovered.items():
            for slug in slugs:
                is_valid = await verify_slug(verify_client, ats_type, slug)
                if is_valid:
                    verified_new[ats_type].append(slug)
                    logger.info(f"Verified new {ats_type} slug: {slug}")

    return verified_new

if __name__ == "__main__":
    import asyncio
    results = asyncio.run(discover_new_slugs())
    print("Discovered results:", results)
