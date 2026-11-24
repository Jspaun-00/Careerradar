import re
import os
import config_env

DEFAULT_CONFIG = {
    "schedule_time": "10:00",
    "auto_open_browser": True,
    "scan_on_startup": False,
    "candidate_name": os.getenv("CANDIDATE_NAME", "Candidate Name"),
    "lookback_hours": 24,  # Adjustable in UI: 24, 48, 72 (3d), 168 (7d), 336 (14d)
    "min_desired_salary": 130000,
    "include_remote_us": False,  # Default False so US-Remote jobs don't duplicate across every city hub!
    "serper_api_key": os.getenv("SERPER_API_KEY", ""),
    "enabled_tracks": [
        "Non-Tech / Business PM",
        "Process Improvement & Ops",
        "Technical PM (TPM)"
    ],
    "role_keywords": [
        "Program Manager",
        "Process Improvement",
        "Continuous Improvement",
        "Operational Excellence",
        "Business Operations",
        "Lean Six Sigma",
        "Business Process",
        "Transformation Manager",
        "Operations Program Manager",
        "Strategic Programs",
        "Strategy & Operations",
        "Strategy and Operations",
        "BizOps",
        "Chief of Staff",
        "Strategic Initiatives",
        "Operations Manager",
        "Director of Operations",
        "Head of Operations",
        "Business Architecture",
        "Delivery Manager",
        "Revenue Operations",
        "GTM Operations"
    ],
    "exclude_keywords": [
        "Intern", "Internship", "Cashier", "Barista", "Warehouse Associate",
        "Retail Associate", "Store Manager", "Account Executive", "Recruiter",
        "Assistant Store", "Shift Supervisor", "Store Operations", "Retail Store",
        "Field Service", "Technician", "Hourly", "Sales Associate",
        "Branch Manager", "Restaurant", "Clinic Manager", "Facility Manager",
        "Custodial", "Driver", "Material Handler", "Forklift", "Call Center",
        "Data Center Technician", "Culinary", "Hotel", "Valet"
    ],
    "technical_quarantine_keywords": [
        "technical program manager", "tpm", "asic", "silicon", "firmware", "sw/fw",
        "avionics", "embedded", "kernel", "compiler", "devops", "sre", "kubernetes",
        "tech infra", "hardware engineering", "machine learning", "ai research",
        "propulsion", "air vehicle", "maritime", "battlespace", "simulation",
        "connected warfare", "mission autonomy", "flight operations", "cybersecurity"
    ],
    "process_improvement_keywords": [
        "process improvement", "continuous improvement", "operational excellence",
        "lean", "six sigma", "black belt", "green belt", "kaizen", "value stream",
        "business process", "process excellence", "process transformation", "opex"
    ],
    "knowledge_bank_text": (
        "U.S. Citizen with unrestricted legal authorization to work in the United States for any employer; does NOT require visa sponsorship now or in the future. "
        "Based in Austin, TX and open to relocation, hybrid, or remote roles. "
        "Senior Program Manager and Process Improvement Leader with a Master of Business Administration (MBA) in Business (4.0 GPA), Lean Six Sigma Black Belt (LSSBB), and Certified Scrum Master. "
        "10 years of experience in cross-functional program management, operational excellence, Lean Six Sigma, continuous improvement, "
        "business operations, executive stakeholder alignment, end-to-end process re-engineering, KPI dashboards, change management, "
        "cost optimization, and strategic roadmap execution across Amazon, Employer B, Employer C, and Boeing. "
        "Background is business leadership and operational excellence (MBA in Business); "
        "does not hold an undergraduate technical/engineering degree (e.g. BS in Engineering, Computer Science, or STEM)."
    ),
    "apps_script_webhook_url": os.getenv("APPS_SCRIPT_WEBHOOK_URL", "https://script.google.com/macros/s/YOUR_APPS_SCRIPT_WEBHOOK_URL/exec"),
    "gemini_gem_url": os.getenv("GEMINI_GEM_URL", "https://gemini.google.com/gem/ed42d7de8afc"),
    "profiles": [
        {
            "id": "seattle_wa",
            "name": "Seattle / Bellevue / Redmond, WA",
            "enabled": True,
            "primary_location": "Seattle, WA",
            "state_code": "WA",
            "state_full": "washington",
            "city_tokens": ["seattle", "bellevue", "redmond", "kirkland", "issaquah", "renton", "bothell", "kent", "tacoma", "everett", "tukwila", "woodinville"],
            "forbidden_tokens": ["washington, dc", "washington, d.c.", "district of columbia", "new south wales", "sydney", "waltham", "dallas", "austin", "canada", "uk", "india"]
        },
        {
            "id": "denver_co",
            "name": "Denver / Boulder / DTC, CO",
            "enabled": True,
            "primary_location": "Denver, CO",
            "state_code": "CO",
            "state_full": "colorado",
            "city_tokens": ["denver", "boulder", "aurora", "englewood", "littleton", "broomfield", "centennial", "greenwood village", "lone tree", "golden", "louisville", "westminster", "thornton", "lakewood"],
            "forbidden_tokens": ["washington, dc", "dallas", "austin", "seattle", "canada", "uk"]
        },
        {
            "id": "portland_or",
            "name": "Portland / Beaverton / Hillsboro, OR",
            "enabled": True,
            "primary_location": "Portland, OR",
            "state_code": "OR",
            "state_full": "oregon",
            "city_tokens": ["portland", "beaverton", "hillsboro", "lake oswego", "tigard", "tualatin", "wilsonville", "gresham", "vancouver, wa", "camas"],
            "forbidden_tokens": ["portland, me", "maine", "uk", "canada"]
        },
        {
            "id": "austin_tx",
            "name": "Austin / Round Rock, TX",
            "enabled": True,
            "primary_location": "Austin, TX",
            "state_code": "TX",
            "state_full": "texas",
            "city_tokens": ["austin", "round rock", "cedar park", "pflugerville", "georgetown", "san marcos", "westlake", "bee cave"],
            "forbidden_tokens": ["dallas", "houston", "san antonio", "fort worth", "plano", "irving", "richardson", "washington, dc"]
        },
        {
            "id": "us_national",
            "name": "⚡ All USA Recent (National Sweep)",
            "enabled": True,
            "primary_location": "United States",
            "state_code": "US",
            "state_full": "united states",
            "city_tokens": ["united states", "remote", "us", "usa", "san francisco", "new york", "seattle", "austin", "denver", "chicago", "boston", "los angeles", "atlanta"],
            "forbidden_tokens": ["canada", "uk", "india", "europe", "germany", "australia", "sydney", "london", "singapore", "tokyo"]
        }
    ]
}

# Canonical Brand & Tier Dictionary
COMPANY_REGISTRY = {
    '15FIVE': {"canonical": '15Five', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    '3M': {"canonical": '3M', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'ABACUS': {"canonical": 'Abacus.AI', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'ABBYY': {"canonical": 'Abbyy', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'ABNORMAL SECURITY': {"canonical": 'Abnormal Security', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'ABNORMALSECURITY': {"canonical": 'Abnormal Security', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$150k - $210k'},
    'ADVERUM': {"canonical": 'Adverum', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'ADYEN': {"canonical": 'Adyen', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'AFFIRM': {"canonical": 'Affirm', "tier": 'Tier 2: Public Tech Leader', "est_base": '$150k - $195k'},
    'AFLAC': {"canonical": 'Aflac', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'AIRBNB': {"canonical": 'Airbnb', "tier": 'Tier 2: Public Tech Leader', "est_base": 'Not Listed'},
    'AIRBYTE': {"canonical": 'Airbyte', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'AIRTABLE': {"canonical": 'Airtable', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'ALASKA AIRLINES': {"canonical": 'Alaska Airlines', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$130k - $175k'},
    'ALBEDO': {"canonical": 'Albedo', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'ALCHEMY': {"canonical": 'Alchemy', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'ALGOLIA': {"canonical": 'Algolia', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'ALLOY': {"canonical": 'Alloy', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'ALPHABET': {"canonical": 'Google', "tier": 'Tier 1: FAANG / Big Tech', "est_base": '$160k - $220k'},
    'AMAZON': {"canonical": 'Amazon', "tier": 'Tier 1: FAANG / Big Tech', "est_base": '$150k - $210k'},
    'AMEREN': {"canonical": 'Ameren', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'AMERICAN FAMILY INSURANCE': {"canonical": 'American Family Insurance', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'AMERIPRISE': {"canonical": 'Ameriprise', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'AMGEN': {"canonical": 'Amgen', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'AMPLITUDE': {"canonical": 'Amplitude', "tier": 'Tier 2: Public Tech Leader', "est_base": 'Not Listed'},
    'ANDURIL': {"canonical": 'Anduril Industries', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$150k - $205k'},
    'ANDURILINDUSTRIES': {"canonical": 'Anduril Industries', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$150k - $205k'},
    'ANTHROPIC': {"canonical": 'Anthropic', "tier": 'Tier 1: FAANG / Big Tech', "est_base": '$180k - $250k'},
    'ANYSCALE': {"canonical": 'Anyscale', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'ANYSPHERE': {"canonical": 'Cursor / Anysphere', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$160k - $220k'},
    'APEX': {"canonical": 'Apex', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'APOLLO': {"canonical": 'Apollo', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'APPEN': {"canonical": 'Appen', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'APPLE': {"canonical": 'Apple', "tier": 'Tier 1: FAANG / Big Tech', "est_base": '$160k - $220k'},
    'APPLIED MATERIALS': {"canonical": 'Applied Materials', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'APPSFLYER': {"canonical": 'AppsFlyer', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'ARCHER': {"canonical": 'Archer Aviation', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'ARIZE': {"canonical": 'Arize AI', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'ARIZEAI': {"canonical": 'Arize AI', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $200k'},
    'ARMADA': {"canonical": 'Armada', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'ARROW ELECTRONICS': {"canonical": 'Arrow Electronics', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$125k - $170k'},
    'ARTHUR': {"canonical": 'Arthur', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'ASANA': {"canonical": 'Asana', "tier": 'Tier 2: Public Tech Leader', "est_base": 'Not Listed'},
    'ASHBY': {"canonical": 'Ashby', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'ASSEMBLYAI': {"canonical": 'AssemblyAI', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $200k'},
    'ASTRANIS': {"canonical": 'Astranis', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'ASTRONOMER': {"canonical": 'Astronomer', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'ATTENTIVE': {"canonical": 'Attentive', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'ATTIO': {"canonical": 'Attio', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'AURORA': {"canonical": 'Aurora Innovation', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$150k - $205k'},
    'AUTODESK': {"canonical": 'Autodesk', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'AVALARA': {"canonical": 'Avalara', "tier": 'Tier 2: Public Tech Leader', "est_base": '$135k - $180k'},
    'AWS': {"canonical": 'Amazon', "tier": 'Tier 1: FAANG / Big Tech', "est_base": '$155k - $215k'},
    'AXIOM': {"canonical": 'Axiom', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'AXONIUS': {"canonical": 'Axonius', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'BALL': {"canonical": 'Ball / BAE Aerospace', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$130k - $175k'},
    'BANDWIDTH': {"canonical": 'Bandwidth', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'BASETEN': {"canonical": 'Baseten', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$150k - $210k'},
    'BENCHLING': {"canonical": 'Benchling', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'BENCHSCI': {"canonical": 'Benchsci', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'BENEPASS': {"canonical": 'Benepass', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'BEYONDTRUST': {"canonical": 'Beyondtrust', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'BIGID': {"canonical": 'Bigid', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'BITGO': {"canonical": 'Bitgo', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'BITWARDEN': {"canonical": 'Bitwarden', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'BLACKDUCK': {"canonical": 'Black Duck', "tier": 'Tier 2: Public Tech Leader', "est_base": '$140k - $190k'},
    'BLACKROCK': {"canonical": 'BlackRock', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'BLACKSKY': {"canonical": 'BlackSky', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$140k - $185k'},
    'BLEND': {"canonical": 'Blend', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'BLOCK': {"canonical": 'Block', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'BLUE ORIGIN': {"canonical": 'Blue Origin', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$140k - $190k'},
    'BOEING': {"canonical": 'Boeing', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$130k - $180k'},
    'BOOM SUPERSONIC': {"canonical": 'Boom Supersonic', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$140k - $185k'},
    'BOOZ ALLEN HAMILTON': {"canonical": 'Booz Allen Hamilton', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'BOSCHGROUP': {"canonical": 'Bosch Group', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$130k - $175k'},
    'BRANCH': {"canonical": 'Branch', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'BRAZE': {"canonical": 'Braze', "tier": 'Tier 2: Public Tech Leader', "est_base": 'Not Listed'},
    'BREX': {"canonical": 'Brex', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$150k - $200k'},
    'BROADCOM': {"canonical": 'Broadcom', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'BROADRIDGE': {"canonical": 'Broadridge', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'BUILDKITE': {"canonical": 'Buildkite', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'CACI': {"canonical": 'CACI', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'CADENCE': {"canonical": 'Cadence', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'CALENDLY': {"canonical": 'Calendly', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'CALM': {"canonical": 'Calm', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'CAPITAL ONE': {"canonical": 'Capital One', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'CARBONHEALTH': {"canonical": 'Carbonhealth', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'CARDINAL HEALTH': {"canonical": 'Cardinal Health', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'CARTA': {"canonical": 'Carta', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'CATO NETWORKS': {"canonical": 'Cato Networks', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'CATONETWORKS': {"canonical": 'Cato Networks', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $195k'},
    'CAUSAL': {"canonical": 'Causal', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'CELONIS': {"canonical": 'Celonis', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$150k - $205k'},
    'CENTIVO': {"canonical": 'Centivo', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'CEREBRAS': {"canonical": 'Cerebras Systems', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'CHAIDISCOVERY': {"canonical": 'Chaidiscovery', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'CHAINGUARD': {"canonical": 'Chainguard', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$150k - $210k'},
    'CHAOS INDUSTRIES': {"canonical": 'Chaos Industries', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'CHAOSINDUSTRIES': {"canonical": 'Chaos Industries', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$150k - $205k'},
    'CHARACTER': {"canonical": 'Character', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'CHARLES SCHWAB': {"canonical": 'Charles Schwab', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'CHECKR': {"canonical": 'Checkr', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $190k'},
    'CHIME': {"canonical": 'Chime', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'CHRONOSPHERE': {"canonical": 'Chronosphere', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$150k - $205k'},
    'CHUBB': {"canonical": 'Chubb', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'CIRCLE': {"canonical": 'Circle', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'CIRCLECI': {"canonical": 'CircleCI', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $195k'},
    'CLEAR': {"canonical": 'Clear', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'CLICKHOUSE': {"canonical": 'Clickhouse', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'CLICKUP': {"canonical": 'ClickUp', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'CLOUDFLARE': {"canonical": 'Cloudflare', "tier": 'Tier 2: Public Tech Leader', "est_base": '$145k - $195k'},
    'COCKROACH LABS': {"canonical": 'Cockroach Labs', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'COCKROACHLABS': {"canonical": 'Cockroach Labs', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$150k - $205k'},
    'CODER': {"canonical": 'Coder', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'COGNITION': {"canonical": 'Cognition (Devin)', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'COHERE': {"canonical": 'Cohere', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$150k - $205k'},
    'COINBASE': {"canonical": 'Coinbase', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'COLLIBRA': {"canonical": 'Collibra', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'COLLIERS': {"canonical": 'Colliers', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$125k - $170k'},
    'COLORHEALTH': {"canonical": 'Color Health', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $195k'},
    'COLUMBIA SPORTSWEAR': {"canonical": 'Columbia Sportswear', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$125k - $165k'},
    'COMET': {"canonical": 'Comet', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'COMMERCETOOLS': {"canonical": 'Commercetools', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'COMMURE': {"canonical": 'Commure', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'CONSENSYS': {"canonical": 'Consensys', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'CONTENTFUL': {"canonical": 'Contentful', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'CORELIGHT': {"canonical": 'Corelight', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'COREWEAVE': {"canonical": 'CoreWeave', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$160k - $220k'},
    'COSTAR': {"canonical": 'Costar', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'COSTAR GROUP': {"canonical": 'CoStar Group', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'COSTCO': {"canonical": 'Costco Wholesale', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'COUCHBASE': {"canonical": 'Couchbase', "tier": 'Tier 2: Public Tech Leader', "est_base": 'Not Listed'},
    'COUCHBASEINC': {"canonical": 'Couchbase', "tier": 'Tier 2: Public Tech Leader', "est_base": '$145k - $195k'},
    'COURSERA': {"canonical": 'Coursera', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'CREDAL': {"canonical": 'Credal', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'CRESTA': {"canonical": 'Cresta', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'CREXI': {"canonical": 'Crexi', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'CRIBL': {"canonical": 'Cribl', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$150k - $205k'},
    'CROWDSTRIKE': {"canonical": 'CrowdStrike', "tier": 'Tier 2: Public Tech Leader', "est_base": '$145k - $195k'},
    'CROWE': {"canonical": 'Crowe', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'CRUSOE': {"canonical": 'Crusoe Energy', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $190k'},
    'CUBE': {"canonical": 'Cube', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'CULTURE AMP': {"canonical": 'Culture Amp', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'CULTUREAMP': {"canonical": 'Culture Amp', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$140k - $185k'},
    'CURSOR': {"canonical": 'Cursor / Anysphere', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$160k - $220k'},
    'D-MATRIX': {"canonical": 'D-Matrix', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'DAIMLER': {"canonical": 'Daimler Truck NA', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$125k - $170k'},
    'DAIMLER TRUCK NA': {"canonical": 'Daimler Truck NA', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'DASHLANE': {"canonical": 'Dashlane', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'DATABRICKS': {"canonical": 'Databricks', "tier": 'Tier 2: Public Tech Leader', "est_base": '$165k - $225k'},
    'DATADOG': {"canonical": 'Datadog', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'DAVITA': {"canonical": 'DaVita', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$125k - $170k'},
    'DEALPATH': {"canonical": 'Dealpath', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'DECAGON': {"canonical": 'Decagon', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'DEEL': {"canonical": 'Deel', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$150k - $205k'},
    'DEEPGENOMICS': {"canonical": 'Deepgenomics', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'DEEPGRAM': {"canonical": 'Deepgram', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'DEFENSEUNICORNS': {"canonical": 'Defenseunicorns', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'DELL': {"canonical": 'Dell Technologies', "tier": 'Tier 2: Public Tech Leader', "est_base": '$135k - $180k'},
    'DELL TECHNOLOGIES': {"canonical": 'Dell Technologies', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'DELPHI': {"canonical": 'Delphi', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'DESCOPE': {"canonical": 'Descope', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'DIALPAD': {"canonical": 'Dialpad', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'DISCO': {"canonical": 'DISCO', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'DISCORD': {"canonical": 'Discord', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'DOCUSIGN': {"canonical": 'DocuSign', "tier": 'Tier 2: Public Tech Leader', "est_base": '$145k - $195k'},
    'DOMA': {"canonical": 'Doma', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'DOW JONES': {"canonical": 'Dow Jones', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'DRAGOS': {"canonical": 'Dragos', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'DROPBOX': {"canonical": 'Dropbox', "tier": 'Tier 2: Public Tech Leader', "est_base": 'Not Listed'},
    'DUOLINGO': {"canonical": 'Duolingo', "tier": 'Tier 2: Public Tech Leader', "est_base": 'Not Listed'},
    'DUST': {"canonical": 'Dust', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'ECOLAB': {"canonical": 'Ecolab', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'EDWARD JONES': {"canonical": 'Edward Jones', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'ELASTIC': {"canonical": 'Elastic', "tier": 'Tier 2: Public Tech Leader', "est_base": 'Not Listed'},
    'ELEVENLABS': {"canonical": 'ElevenLabs', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$150k - $210k'},
    'ENTEGRIS': {"canonical": 'Entegris', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'EPIRUS': {"canonical": 'Epirus', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'EQUIFAX': {"canonical": 'Equifax', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'EQUINIX': {"canonical": 'Equinix', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'EQUIP': {"canonical": 'Equip', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'EVE': {"canonical": 'Eve', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'EVERLAW': {"canonical": 'Everlaw', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'EXPEDIA': {"canonical": 'Expedia Group', "tier": 'Tier 2: Public Tech Leader', "est_base": '$140k - $185k'},
    'EXPEDIA GROUP': {"canonical": 'Expedia Group', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'EXPERIAN': {"canonical": 'Experian', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $180k'},
    'F5': {"canonical": 'F5', "tier": 'Tier 2: Public Tech Leader', "est_base": '$140k - $185k'},
    'FAIRE': {"canonical": 'Faire', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'FASTLY': {"canonical": 'Fastly', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'FATHOM': {"canonical": 'Fathom', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'FERMAT': {"canonical": 'Fermat', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'FIGMA': {"canonical": 'Figma', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$155k - $210k'},
    'FIGURE': {"canonical": 'Figure', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'FIGURE AI': {"canonical": 'Figure AI', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'FIGUREAI': {"canonical": 'Figure AI', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$160k - $220k'},
    'FIREBLOCKS': {"canonical": 'Fireblocks', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'FIREWORKS': {"canonical": 'Fireworks AI', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'FIS': {"canonical": 'FIS', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'FISERV': {"canonical": 'Fiserv', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'FIVE9': {"canonical": 'Five9', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'FIVETRAN': {"canonical": 'Fivetran', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'FLEXPORT': {"canonical": 'Flexport', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'FORMA': {"canonical": 'Forma', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'FORMATIONBIO': {"canonical": 'Formationbio', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'FORTER': {"canonical": 'Forter', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'FOURKITES': {"canonical": 'Fourkites', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'FREENOME': {"canonical": 'Freenome', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'FRONT': {"canonical": 'Front', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'FRONTCAREERS': {"canonical": 'Front', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$140k - $185k'},
    'FULLSTORY': {"canonical": 'FullStory', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'GALILEO': {"canonical": 'Galileo', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'GARTNER': {"canonical": 'Gartner', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'GEMINI': {"canonical": 'Gemini', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'GENERAL MILLS': {"canonical": 'General Mills', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'GENWORTH FINANCIAL': {"canonical": 'Genworth Financial', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'GEOTAB': {"canonical": 'Geotab', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'GETTYIMAGES': {"canonical": 'Gettyimages', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'GILEAD': {"canonical": 'Gilead', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'GITAI': {"canonical": 'Gitai', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'GITLAB': {"canonical": 'GitLab', "tier": 'Tier 2: Public Tech Leader', "est_base": 'Not Listed'},
    'GLEAN': {"canonical": 'Glean', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$160k - $220k'},
    'GLEANWORK': {"canonical": 'Glean', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$160k - $220k'},
    'GLOBAL PAYMENTS': {"canonical": 'Global Payments', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'GONG': {"canonical": 'Gong', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$150k - $205k'},
    'GONGIO': {"canonical": 'Gongio', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'GOOGLE': {"canonical": 'Google', "tier": 'Tier 1: FAANG / Big Tech', "est_base": '$160k - $220k'},
    'GOPUFF': {"canonical": 'Gopuff', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'GORGIAS': {"canonical": 'Gorgias', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'GRAFANA': {"canonical": 'Grafana Labs', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'GRAFANALABS': {"canonical": 'Grafana Labs', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $195k'},
    'GRAVIE': {"canonical": 'Gravie', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'GUIDEHOUSE': {"canonical": 'Guidehouse', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'GUILD': {"canonical": 'Guild', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$140k - $185k'},
    'GUSTO': {"canonical": 'Gusto', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $190k'},
    'HARVEY': {"canonical": 'Harvey', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$160k - $220k'},
    'HASHICORP': {"canonical": 'HashiCorp', "tier": 'Tier 2: Public Tech Leader', "est_base": '$150k - $205k'},
    'HAWKEYE360': {"canonical": 'Hawkeye360', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'HEBBIA': {"canonical": 'Hebbia', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$155k - $215k'},
    'HENRY SCHEIN': {"canonical": 'Henry Schein', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'HEX': {"canonical": 'Hex', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'HIGHSPOT': {"canonical": 'Highspot', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$140k - $185k'},
    'HIGHTOUCH': {"canonical": 'Hightouch', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $195k'},
    'HILTON CORPORATE': {"canonical": 'Hilton Corporate', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'HOMELIGHT': {"canonical": 'Homelight', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'HOOTSUITE': {"canonical": 'Hootsuite', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'HOUZZ': {"canonical": 'Houzz', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'HUMAANS': {"canonical": 'Humaans', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'HYPERPROOF': {"canonical": 'Hyperproof', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'IBOTTA': {"canonical": 'Ibotta', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$135k - $180k'},
    'ICON': {"canonical": 'Icon', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'IDEALS': {"canonical": 'Ideals', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'IDME': {"canonical": 'Idme', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'ILLUMINA': {"canonical": 'Illumina', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'INFLUXDATA': {"canonical": 'InfluxData', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'INKEEP': {"canonical": 'Inkeep', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'INNGEST': {"canonical": 'Inngest', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'INSITRO': {"canonical": 'insitro', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'INSTACART': {"canonical": 'Instacart', "tier": 'Tier 2: Public Tech Leader', "est_base": 'Not Listed'},
    'INTEL': {"canonical": 'Intel', "tier": 'Tier 2: Public Tech Leader', "est_base": '$140k - $190k'},
    'INTERCOM': {"canonical": 'Intercom', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'IRONCLAD': {"canonical": 'Ironclad', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'IRONCLADHQ': {"canonical": 'Ironclad', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $195k'},
    'ITERABLE': {"canonical": 'Iterable', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'IVALUA': {"canonical": 'Ivalua', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'JFROG': {"canonical": 'Jfrog', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'JOHN DEERE': {"canonical": 'John Deere', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'JUMIO': {"canonical": 'Jumio', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'JUMPCLOUD': {"canonical": 'Jumpcloud', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'KLA': {"canonical": 'KLA', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'KLAVIYO': {"canonical": 'Klaviyo', "tier": 'Tier 2: Public Tech Leader', "est_base": '$145k - $195k'},
    'KNOCK': {"canonical": 'Knock', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'KPMG': {"canonical": 'Kpmg', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'KRAKEN': {"canonical": 'Kraken', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'KUSTOMER': {"canonical": 'Kustomer', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'LABELBOX': {"canonical": 'Labelbox', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'LANGCHAIN': {"canonical": 'LangChain', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$150k - $210k'},
    'LANGFUSE': {"canonical": 'Langfuse', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'LATCHBIO': {"canonical": 'Latchbio', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'LATTICE': {"canonical": 'Lattice', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'LAUNCHDARKLY': {"canonical": 'LaunchDarkly', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $195k'},
    'LEVER': {"canonical": 'Lever', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'LIGHTDASH': {"canonical": 'Lightdash', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'LINEAR': {"canonical": 'Linear', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$155k - $210k'},
    'LITHIC': {"canonical": 'Lithic', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'LOCKHEED': {"canonical": 'Lockheed Martin', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'LOFT': {"canonical": 'Loft', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'LOVABLE': {"canonical": 'Lovable', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$150k - $210k'},
    'LPL FINANCIAL': {"canonical": 'LPL Financial', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'LYFT': {"canonical": 'Lyft', "tier": 'Tier 2: Public Tech Leader', "est_base": 'Not Listed'},
    'MACH INDUSTRIES': {"canonical": 'Mach Industries', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'MACHINDUSTRIES': {"canonical": 'Mach Industries', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $195k'},
    'MAGIC': {"canonical": 'Magic', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'MAKE': {"canonical": 'Make', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'MARSH MCLENNAN': {"canonical": 'Marsh McLennan', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'MARVELL': {"canonical": 'Marvell', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'MASTERCARD': {"canonical": 'Mastercard', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'MATERIALIZE': {"canonical": 'Materialize', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'MAVEN': {"canonical": 'Maven', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'MCKESSON': {"canonical": 'McKesson', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'MEDTRONIC': {"canonical": 'Medtronic', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'MELIO': {"canonical": 'Melio', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'MERCOR': {"canonical": 'Mercor', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$155k - $215k'},
    'MERCURY': {"canonical": 'Mercury', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'MESSARI': {"canonical": 'Messari', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'META': {"canonical": 'Meta', "tier": 'Tier 1: FAANG / Big Tech', "est_base": '$165k - $225k'},
    'MICRON': {"canonical": 'Micron', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'MICROSOFT': {"canonical": 'Microsoft', "tier": 'Tier 1: FAANG / Big Tech', "est_base": '$150k - $210k'},
    'MIRAKL': {"canonical": 'Mirakl', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'MIRO': {"canonical": 'Miro', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'MISTRAL': {"canonical": 'Mistral AI', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$160k - $220k'},
    'MISTRAL AI': {"canonical": 'Mistral AI', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$160k - $220k'},
    'MIXPANEL': {"canonical": 'Mixpanel', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'MIZUHO AMERICAS': {"canonical": 'Mizuho Americas', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'MODAL': {"canonical": 'Modal', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$155k - $215k'},
    'MODERN HEALTH': {"canonical": 'Modern Health', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'MODERN TREASURY': {"canonical": 'Modern Treasury', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'MODERNHEALTH': {"canonical": 'Modern Health', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$140k - $185k'},
    'MODERNTREASURY': {"canonical": 'Modern Treasury', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $195k'},
    'MONGODB': {"canonical": 'MongoDB', "tier": 'Tier 2: Public Tech Leader', "est_base": 'Not Listed'},
    'MONOLITHIC POWER SYSTEMS': {"canonical": 'Monolithic Power Systems', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'MONTE CARLO': {"canonical": 'Monte Carlo', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'MONTECARLODATA': {"canonical": 'Monte Carlo', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $195k'},
    'MONZO': {"canonical": 'Monzo', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'MOODYS': {"canonical": 'Moodys', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'MORNINGSTAR': {"canonical": 'Morningstar', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'MOTHERDUCK': {"canonical": 'MotherDuck', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$150k - $210k'},
    'MOTIVE': {"canonical": 'Motive', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'N26': {"canonical": 'N26', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'NAVAN': {"canonical": 'Navan', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $195k'},
    'NEO4J': {"canonical": 'Neo4J', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'NEON': {"canonical": 'Neon', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'NEPTUNE': {"canonical": 'Neptune', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'NETLIFY': {"canonical": 'Netlify', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'NETRADYNE': {"canonical": 'Netradyne', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'NETSKOPE': {"canonical": 'Netskope', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'NEWMONT': {"canonical": 'Newmont Corporation', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $180k'},
    'NEWRELIC': {"canonical": 'Newrelic', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'NIELSEN': {"canonical": 'Nielsen', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'NIKE': {"canonical": 'Nike', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$140k - $190k'},
    'NOODLE': {"canonical": 'Noodle', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'NORDSTROM': {"canonical": 'Nordstrom', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$130k - $170k'},
    'NORTHROP GRUMMAN': {"canonical": 'Northrop Grumman', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'NOTION': {"canonical": 'Notion', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$150k - $205k'},
    'NOYO': {"canonical": 'Noyo', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'NURO': {"canonical": 'Nuro', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'NVIDIA': {"canonical": 'Nvidia', "tier": 'Tier 1: FAANG / Big Tech', "est_base": '$165k - $230k'},
    'OBSERVEAI': {"canonical": 'Observeai', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'OCTOPUSDEPLOY': {"canonical": 'Octopusdeploy', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'OKTA': {"canonical": 'Okta', "tier": 'Tier 2: Public Tech Leader', "est_base": '$145k - $195k'},
    'OLIVERWYMAN': {"canonical": 'Oliverwyman', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'OLLAMA': {"canonical": 'Ollama', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'OMNI': {"canonical": 'Omni', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'ONETRUST': {"canonical": 'OneTrust', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'OPENAI': {"canonical": 'OpenAI', "tier": 'Tier 1: FAANG / Big Tech', "est_base": '$180k - $260k'},
    'ORACLE': {"canonical": 'Oracle', "tier": 'Tier 1: FAANG / Big Tech', "est_base": '$140k - $195k'},
    'ORCA': {"canonical": 'Orca', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'ORCA SECURITY': {"canonical": 'Orca Security', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'ORCASECURITY': {"canonical": 'Orca Security', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $195k'},
    'ORCHARD': {"canonical": 'Orchard', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'OUTREACH': {"canonical": 'Outreach', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$140k - $185k'},
    'OWKIN': {"canonical": 'Owkin', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'OYSTER': {"canonical": 'Oyster', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'PACCAR': {"canonical": 'PACCAR', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$125k - $170k'},
    'PAGAYA': {"canonical": 'Pagaya', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'PAGERDUTY': {"canonical": 'PagerDuty', "tier": 'Tier 2: Public Tech Leader', "est_base": 'Not Listed'},
    'PALANTIR': {"canonical": 'Palantir', "tier": 'Tier 2: Public Tech Leader', "est_base": '$155k - $205k'},
    'PATRONUS': {"canonical": 'Patronus', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'PAYPAL': {"canonical": 'PayPal', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'PELOTON': {"canonical": 'Peloton', "tier": 'Tier 2: Public Tech Leader', "est_base": 'Not Listed'},
    'PENDO': {"canonical": 'Pendo', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'PERPLEXITY': {"canonical": 'Perplexity AI', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$160k - $220k'},
    'PFIZER': {"canonical": 'Pfizer', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'PHOENIX': {"canonical": 'Phoenix', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'PIKA': {"canonical": 'Pika', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'PINECONE': {"canonical": 'Pinecone', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'PINTEREST': {"canonical": 'Pinterest', "tier": 'Tier 2: Public Tech Leader', "est_base": 'Not Listed'},
    'PIVOTAL': {"canonical": 'Pivotal', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'PLAID': {"canonical": 'Plaid', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'PLANE': {"canonical": 'Plane', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'PLANETSCALE': {"canonical": 'PlanetScale', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $195k'},
    'PLATFORMSCIENCE': {"canonical": 'Platformscience', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'POOLSIDE': {"canonical": 'Poolside', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'PORT OF PORTLAND': {"canonical": 'Port of Portland (PDX)', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$130k - $185k'},
    'PORT OF SEATTLE': {"canonical": 'Port of Seattle (SEA)', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $195k'},
    'POSTHOG': {"canonical": 'Posthog', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'POSTMAN': {"canonical": 'Postman', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $195k'},
    'PREFECT': {"canonical": 'Prefect', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'PROJECT44': {"canonical": 'Project44', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'PROOF': {"canonical": 'Proof', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'PRUDENTIAL': {"canonical": 'Prudential', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'QUALIA': {"canonical": 'Qualia', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'QUALTRICS': {"canonical": 'Qualtrics', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'QUICKNODE': {"canonical": 'QuickNode', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$140k - $185k'},
    'RACKSPACE': {"canonical": 'Rackspace', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'RAFT': {"canonical": 'Raft', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'RAIN': {"canonical": 'Rain', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'RAMP': {"canonical": 'Ramp', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$155k - $210k'},
    'RAYCAST': {"canonical": 'Raycast', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'RAYMOND JAMES': {"canonical": 'Raymond James', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'REDDIT': {"canonical": 'Reddit', "tier": 'Tier 2: Public Tech Leader', "est_base": 'Not Listed'},
    'REGENERON': {"canonical": 'Regeneron', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'REGENXBIO': {"canonical": 'Regenxbio', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'REI': {"canonical": 'REI Co-op', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$125k - $165k'},
    'RELATIVITY': {"canonical": 'Relativity Space', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'RELATIVITYSPACE': {"canonical": 'Relativity Space', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$150k - $205k'},
    'REMITLY': {"canonical": 'Remitly', "tier": 'Tier 2: Public Tech Leader', "est_base": '$140k - $185k'},
    'REMOTE': {"canonical": 'Remote', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'RENDER': {"canonical": 'Render', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'REPLIT': {"canonical": 'Replit', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $195k'},
    'RESEND': {"canonical": 'Resend', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'RETOOL': {"canonical": 'Retool', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$155k - $210k'},
    'REV': {"canonical": 'Rev', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'RIGETTI': {"canonical": 'Rigetti Computing', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'RINGCENTRAL': {"canonical": 'RingCentral', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'RIPPLE': {"canonical": 'Ripple', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'RIPPLING': {"canonical": 'Rippling', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$160k - $220k'},
    'RISE8': {"canonical": 'Rise8', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'RISKIFIED': {"canonical": 'Riskified', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'RO': {"canonical": 'Ro', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'ROBINHOOD': {"canonical": 'Robinhood', "tier": 'Tier 2: Public Tech Leader', "est_base": 'Not Listed'},
    'ROCKETLAB': {"canonical": 'Rocketlab', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'ROOFSTOCK': {"canonical": 'Roofstock', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'ROVER': {"canonical": 'Rover', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'RUBRIK': {"canonical": 'Rubrik', "tier": 'Tier 2: Public Tech Leader', "est_base": 'Not Listed'},
    'RUNWAY': {"canonical": 'Runway', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'S&P GLOBAL': {"canonical": 'S&P Global', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'SAFE': {"canonical": 'Safe', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'SALESFORCE': {"canonical": 'Salesforce (Tableau)', "tier": 'Tier 2: Public Tech Leader', "est_base": '$150k - $205k'},
    'SAMSARA': {"canonical": 'Samsara', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $195k'},
    'SANTANDER': {"canonical": 'Santander', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'SARONIC': {"canonical": 'Saronic', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'SAYARI': {"canonical": 'Sayari', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'SCALE': {"canonical": 'Scale AI', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$160k - $220k'},
    'SCALE AI': {"canonical": 'Scale AI', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$160k - $215k'},
    'SCALEAI': {"canonical": 'Scale AI', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$160k - $220k'},
    'SEATGEEK': {"canonical": 'SeatGeek', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$140k - $185k'},
    'SELDON': {"canonical": 'Seldon', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'SENDBIRD': {"canonical": 'Sendbird', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'SENTRY': {"canonical": 'Sentry', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'SEQUOIA': {"canonical": 'Sequoia', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'SERVICENOW': {"canonical": 'ServiceNow', "tier": 'Tier 2: Public Tech Leader', "est_base": '$150k - $205k'},
    'SEZZLE': {"canonical": 'Sezzle', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'SGS': {"canonical": 'SGS', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$125k - $170k'},
    'SHIELD AI': {"canonical": 'Shield AI', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $195k'},
    'SHIELDAI': {"canonical": 'Shield AI', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$150k - $205k'},
    'SIERRA': {"canonical": 'Sierra', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$160k - $220k'},
    'SIERRA SPACE': {"canonical": 'Sierra Space', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$140k - $190k'},
    'SINGLESTORE': {"canonical": 'Singlestore', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'SKYDIO': {"canonical": 'Skydio', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'SMARTSHEET': {"canonical": 'Smartsheet', "tier": 'Tier 2: Public Tech Leader', "est_base": '$140k - $185k'},
    'SNOWFLAKE': {"canonical": 'Snowflake', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'SOFI': {"canonical": 'Sofi', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'SOPHOS': {"canonical": 'Sophos', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'SOVOS': {"canonical": 'Sovos', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$130k - $175k'},
    'SPACEX': {"canonical": 'SpaceX', "tier": 'Tier 1: FAANG / Big Tech', "est_base": 'Not Listed'},
    'SPEAKEASY': {"canonical": 'Speakeasy', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'SPIRE': {"canonical": 'Spire', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'SPOTIFY': {"canonical": 'Spotify', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'SPRIG': {"canonical": 'Sprig', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'SPROUTSOCIAL': {"canonical": 'Sproutsocial', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'SQUARESPACE': {"canonical": 'Squarespace', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'STARBUCKS': {"canonical": 'Starbucks', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $180k'},
    'STARBURST': {"canonical": 'Starburst', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'STEWART': {"canonical": 'Stewart', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'STRATOLAUNCH': {"canonical": 'Stratolaunch', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'STRAVA': {"canonical": 'Strava', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$140k - $185k'},
    'STRIPE': {"canonical": 'Stripe', "tier": 'Tier 2: Public Tech Leader', "est_base": '$160k - $215k'},
    'STRYKER': {"canonical": 'Stryker', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'SUMOLOGIC': {"canonical": 'Sumologic', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'SUPABASE': {"canonical": 'Supabase', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'SURVEYMONKEY': {"canonical": 'Surveymonkey', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'SWEEP': {"canonical": 'Sweep', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'SYNTHEGO': {"canonical": 'Synthego', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'SYNTHESIA': {"canonical": 'Synthesia', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'T-MOBILE': {"canonical": 'T-Mobile', "tier": 'Tier 2: Public Tech Leader', "est_base": '$135k - $180k'},
    'T. ROWE PRICE': {"canonical": 'T. Rowe Price', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'TABLEAU': {"canonical": 'Salesforce (Tableau)', "tier": 'Tier 2: Public Tech Leader', "est_base": '$150k - $205k'},
    'TAILSCALE': {"canonical": 'Tailscale', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'TANIUM': {"canonical": 'Tanium', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'TASKUS': {"canonical": 'TaskUs', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'TAVUS': {"canonical": 'Tavus', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'TAXBIT': {"canonical": 'Taxbit', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'TEKION': {"canonical": 'Tekion', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $195k'},
    'TELEDYNE FLIR': {"canonical": 'Teledyne FLIR', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'TEMPORAL': {"canonical": 'Temporal', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'TEREX': {"canonical": 'Terex', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'TESLA': {"canonical": 'Tesla', "tier": 'Tier 1: FAANG / Big Tech', "est_base": '$135k - $185k'},
    'THOROPASS': {"canonical": 'Thoropass', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'THUMBTACK': {"canonical": 'Thumbtack', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $195k'},
    'TOAST': {"canonical": 'Toast', "tier": 'Tier 2: Public Tech Leader', "est_base": '$135k - $180k'},
    'TOGETHER AI': {"canonical": 'Together AI', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'TOGETHERAI': {"canonical": 'Together AI', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$160k - $220k'},
    'TOPDESK': {"canonical": 'Topdesk', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'TRANSUNION': {"canonical": 'TransUnion', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'TRAVELERS': {"canonical": 'Travelers', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'TREND MICRO': {"canonical": 'Trend Micro', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'TRIMBLE': {"canonical": 'Trimble', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'TRINET': {"canonical": 'Trinet', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'TRIPACTIONS': {"canonical": 'Tripactions', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'TRUIST': {"canonical": 'Truist', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'TRUVETA': {"canonical": 'Truveta', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$140k - $185k'},
    'TWILIO': {"canonical": 'Twilio', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'TYPEFORM': {"canonical": 'Typeform', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'UDEMY': {"canonical": 'Udemy', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'UNIT': {"canonical": 'Unit', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'UNITED AIRLINES': {"canonical": 'United Airlines', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'UNSTRUCTURED': {"canonical": 'Unstructured', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'UNUM': {"canonical": 'Unum', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'UPGRADE': {"canonical": 'Upgrade', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'UPLIFT': {"canonical": 'Uplift', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'UPSTART': {"canonical": 'Upstart', "tier": 'Tier 2: Public Tech Leader', "est_base": '$145k - $195k'},
    'VAIL RESORTS': {"canonical": 'Vail Resorts', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$120k - $160k'},
    'VANGUARD': {"canonical": 'Vanguard', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'VANTA': {"canonical": 'Vanta', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $195k'},
    'VAST': {"canonical": 'Vast', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'VEEVA': {"canonical": 'Veeva Systems', "tier": 'Tier 2: Public Tech Leader', "est_base": '$145k - $195k'},
    'VERACODE': {"canonical": 'Veracode', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'VERCEL': {"canonical": 'Vercel', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$155k - $215k'},
    'VERIFF': {"canonical": 'Veriff', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'VERISK': {"canonical": 'Verisk', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'VERKADA': {"canonical": 'Verkada', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $195k'},
    'VF CORP': {"canonical": 'VF Corp (Vans/North Face)', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$125k - $170k'},
    'VISA': {"canonical": 'Visa', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$140k - $190k'},
    'VONAGE': {"canonical": 'Vonage', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'VTEX': {"canonical": 'Vtex', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'VTS': {"canonical": 'Vts', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'WARP': {"canonical": 'Warp', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$155k - $210k'},
    'WAYMO': {"canonical": 'Waymo', "tier": 'Tier 1: FAANG / Big Tech', "est_base": 'Not Listed'},
    'WEALTHFRONT': {"canonical": 'Wealthfront', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'WEAVIATE': {"canonical": 'Weaviate', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'WEBFLOW': {"canonical": 'Webflow', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'WESTERNDIGITAL': {"canonical": 'Western Digital', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $180k'},
    'WEYERHAEUSER': {"canonical": 'Weyerhaeuser', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$125k - $170k'},
    'WHOOP': {"canonical": 'WHOOP', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'WING': {"canonical": 'Wing', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'WIZ': {"canonical": 'Wiz', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'WIZINC': {"canonical": 'Wiz', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$155k - $215k'},
    'WORKATO': {"canonical": 'Workato', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'WORKDAY': {"canonical": 'Workday', "tier": 'Tier 4: Enterprise, Retail & Aero', "est_base": '$135k - $185k'},
    'WORKSOME': {"canonical": 'Worksome', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'WRIKE': {"canonical": 'Wrike', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'WRITER': {"canonical": 'Writer', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'YOTPO': {"canonical": 'Yotpo', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'YUBICO': {"canonical": 'Yubico', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'ZAPIER': {"canonical": 'Zapier', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
    'ZED': {"canonical": 'Zed', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": '$145k - $205k'},
    'ZILLOW': {"canonical": 'Zillow', "tier": 'Tier 2: Public Tech Leader', "est_base": '$145k - $195k'},
    'ZOOMINFO': {"canonical": 'ZoomInfo', "tier": 'Tier 2: Public Tech Leader', "est_base": 'Not Listed'},
    'ZOOX': {"canonical": 'Zoox', "tier": 'Tier 1: FAANG / Big Tech', "est_base": 'Not Listed'},
    'ZSCALER': {"canonical": 'Zscaler', "tier": 'Tier 2: Public Tech Leader', "est_base": 'Not Listed'},
    'ZWIFT': {"canonical": 'Zwift', "tier": 'Tier 3: Unicorn & High-Growth', "est_base": 'Not Listed'},
}

def normalize_company(raw_name: str):
    if not raw_name:
        return "Unknown", "", "Tier 5: Regional Employer", "Not Listed"
    upper = raw_name.upper().strip()
    for key in sorted(COMPANY_REGISTRY.keys(), key=len, reverse=True):
        if key == "RO" and not re.match(r"^RO([,\.]?\s+(CO|INC|PHARMACY|HEALTH|CARE|CORP|LLC)\.?)?$", upper):
            continue
        info = COMPANY_REGISTRY[key]
        if re.search(rf"(?:^|\b){re.escape(key)}(?:\b|$)", upper):
            sub = raw_name.strip() if raw_name.strip().upper() != info["canonical"].upper() else ""
            est = info.get("est_base", "Not Listed")
            if not est or "k - k" in est.lower():
                est = "Not Listed"
            return info["canonical"], sub, info["tier"], est
    clean = re.sub(r"\b(LLC|Inc\.?|Corp\.?|Corporation|Industries|Company)\b", "", raw_name, flags=re.IGNORECASE).strip(" ,.")
    return clean or raw_name, "", "Tier 5: Regional Employer", "Not Listed"

# Direct Multi-ATS Endpoints Across Seattle, Denver, Portland, Austin, & National Tech Leaders
ATS_TARGETS = {
    "eightfold": [
        {"name": "Microsoft", "host": "apply.careers.microsoft.com", "domain": "microsoft.com"},
        {"name": "Starbucks", "host": "starbucks.eightfold.ai", "domain": "starbucks.com"},
        {"name": "Qualcomm", "host": "qualcomm.eightfold.ai", "domain": "qualcomm.com"}
    ],
    "greenhouse": [
        "abbyy",
        "abnormalsecurity",
        "adyen",
        "affirm",
        "airtable",
        "albedo",
        "algolia",
        "alloy",
        "andurilindustries",
        "apex",
        "archer",
        "armada",
        "asana",
        "attentive",
        "axiom",
        "axonius",
        "bandwidth",
        "beyondtrust",
        "bigid",
        "bitgo",
        "bitwarden",
        "blackduck",
        "blacksky",
        "blend",
        "block",
        "braze",
        "brex",
        "buildkite",
        "calendly",
        "carta",
        "catonetworks",
        "celonis",
        "chainguard",
        "checkr",
        "chime",
        "circleci",
        "clear",
        "cloudflare",
        "cockroachlabs",
        "coinbase",
        "collibra",
        "commercetools",
        "contentful",
        "corelight",
        "coreweave",
        "costar",
        "coursera",
        "cresta",
        "crexi",
        "cribl",
        "dashlane",
        "databricks",
        "datadog",
        "dealpath",
        "defenseunicorns",
        "descope",
        "dialpad",
        "doma",
        "dragos",
        "elastic",
        "epirus",
        "eve",
        "faire",
        "fastly",
        "fermat",
        "figma",
        "figure",
        "fireblocks",
        "five9",
        "fivetran",
        "flexport",
        "forter",
        "fourkites",
        "galileo",
        "gemini",
        "geotab",
        "gitai",
        "gitlab",
        "gleanwork",
        "gongio",
        "grafanalabs",
        "gusto",
        "hawkeye360",
        "homelight",
        "hootsuite",
        "hyperproof",
        "icon",
        "idme",
        "intercom",
        "ivalua",
        "jfrog",
        "jumio",
        "klaviyo",
        "knock",
        "launchdarkly",
        "lithic",
        "machindustries",
        "make",
        "messari",
        "mirakl",
        "mixpanel",
        "mongodb",
        "motive",
        "neo4j",
        "netlify",
        "netradyne",
        "netskope",
        "newrelic",
        "observeai",
        "octopusdeploy",
        "okta",
        "onetrust",
        "orca",
        "orcasecurity",
        "orchard",
        "pagaya",
        "pagerduty",
        "pendo",
        "planetscale",
        "platformscience",
        "project44",
        "proof",
        "qualia",
        "qualtrics",
        "raft",
        "relativity",
        "ripple",
        "rise8",
        "riskified",
        "rocketlab",
        "roofstock",
        "samsara",
        "sayari",
        "seatgeek",
        "sendbird",
        "sezzle",
        "singlestore",
        "sofi",
        "spire",
        "sproutsocial",
        "squarespace",
        "starburst",
        "stratolaunch",
        "stripe",
        "sumologic",
        "surveymonkey",
        "tailscale",
        "tanium",
        "taxbit",
        "thoropass",
        "toast",
        "tripactions",
        "twilio",
        "typeform",
        "udemy",
        "upgrade",
        "uplift",
        "upstart",
        "vast",
        "veracode",
        "vercel",
        "veriff",
        "vonage",
        "vtex",
        "vts",
        "webflow",
        "wing",
        "wizinc",
        "workato",
        "yotpo",
        "yubico",
        "zscaler"
],
    "lever": [
        "15five",
        "adverum",
        "appen",
        "deepgenomics",
        "docusign",
        "gettyimages",
        "gopuff",
        "highspot",
        "houzz",
        "jumpcloud",
        "kpmg",
        "kraken",
        "lever",
        "nielsen",
        "noodle",
        "oliverwyman",
        "outreach",
        "palantir",
        "pivotal",
        "regenxbio",
        "rigetti",
        "ro",
        "rover",
        "safe",
        "shieldai",
        "sophos",
        "spotify",
        "synthego",
        "topdesk",
        "trinet",
        "veeva",
        "wealthfront",
        "zoox"
],
    "ashby": [
        "airbyte",
        "alchemy",
        "amplitude",
        "anyscale",
        "apollo",
        "arthur",
        "ashby",
        "astronomer",
        "attio",
        "axiom",
        "baseten",
        "benchling",
        "benchsci",
        "benepass",
        "carbonhealth",
        "causal",
        "centivo",
        "cerebras",
        "chaidiscovery",
        "character",
        "circle",
        "clickhouse",
        "clickup",
        "coder",
        "cognition",
        "cohere",
        "comet",
        "commure",
        "credal",
        "crusoe",
        "cube",
        "cursor",
        "d-matrix",
        "decagon",
        "deel",
        "deepgram",
        "delphi",
        "dust",
        "elevenlabs",
        "equip",
        "fathom",
        "fireworks",
        "forma",
        "formationbio",
        "frontcareers",
        "fullstory",
        "gorgias",
        "gravie",
        "harvey",
        "hex",
        "hightouch",
        "humaans",
        "ideals",
        "influxdata",
        "inkeep",
        "inngest",
        "insitro",
        "ironcladhq",
        "iterable",
        "kustomer",
        "langchain",
        "langfuse",
        "latchbio",
        "lightdash",
        "linear",
        "loft",
        "lovable",
        "magic",
        "materialize",
        "maven",
        "mercor",
        "miro",
        "modal",
        "moderntreasury",
        "montecarlodata",
        "motherduck",
        "neon",
        "neptune",
        "notion",
        "noyo",
        "ollama",
        "omni",
        "openai",
        "owkin",
        "oyster",
        "patronus",
        "perplexity",
        "phoenix",
        "pika",
        "pinecone",
        "plaid",
        "plane",
        "poolside",
        "posthog",
        "prefect",
        "rain",
        "ramp",
        "raycast",
        "render",
        "replit",
        "resend",
        "rev",
        "runway",
        "saronic",
        "seldon",
        "sentry",
        "sequoia",
        "sierra",
        "skydio",
        "snowflake",
        "speakeasy",
        "sprig",
        "strava",
        "supabase",
        "sweep",
        "synthesia",
        "tavus",
        "temporal",
        "unit",
        "unstructured",
        "vanta",
        "warp",
        "weaviate",
        "webflow",
        "whoop",
        "worksome",
        "writer",
        "zapier",
        "zed"
],
    "smartrecruiters": [
        "ServiceNow",
        "WesternDigital",
        "Experian",
        "BoschGroup",
        "SGS",
        "Colliers"
],
    "workday": [
        {
                "name": "Micron",
                "host": "micron.wd1.myworkdayjobs.com",
                "tenant": "micron",
                "site": "External"
        },
        {
                "name": "Capital One",
                "host": "capitalone.wd12.myworkdayjobs.com",
                "tenant": "capitalone",
                "site": "Capital_One"
        },
        {
                "name": "Broadcom",
                "host": "broadcom.wd1.myworkdayjobs.com",
                "tenant": "broadcom",
                "site": "External_Career"
        },
        {
                "name": "BlackRock",
                "host": "blackrock.wd1.myworkdayjobs.com",
                "tenant": "blackrock",
                "site": "BlackRock_Professional"
        },
        {
                "name": "DaVita",
                "host": "davita.wd1.myworkdayjobs.com",
                "tenant": "davita",
                "site": "DKC_External"
        },
        {
                "name": "Columbia Sportswear",
                "host": "columbiasportswearcompany.wd5.myworkdayjobs.com",
                "tenant": "columbiasportswearcompany",
                "site": "Columbia_Career_Site"
        },
        {
                "name": "Blue Origin",
                "host": "blueorigin.wd5.myworkdayjobs.com",
                "tenant": "blueorigin",
                "site": "BlueOrigin"
        },
        {
                "name": "Marvell",
                "host": "marvell.wd1.myworkdayjobs.com",
                "tenant": "marvell",
                "site": "MarvellCareers"
        },
        {
                "name": "Salesforce (Tableau)",
                "host": "salesforce.wd12.myworkdayjobs.com",
                "tenant": "salesforce",
                "site": "External_Career_Site"
        },
        {
                "name": "Daimler Truck NA",
                "host": "dtna.wd5.myworkdayjobs.com",
                "tenant": "dtna",
                "site": "DTNA_external"
        },
        {
                "name": "Autodesk",
                "host": "autodesk.wd1.myworkdayjobs.com",
                "tenant": "autodesk",
                "site": "Ext"
        },
        {
                "name": "Cadence",
                "host": "cadence.wd1.myworkdayjobs.com",
                "tenant": "cadence",
                "site": "External_Careers"
        },
        {
                "name": "VF Corp",
                "host": "vfc.wd5.myworkdayjobs.com",
                "tenant": "vfc",
                "site": "vfc_careers"
        },
        {
                "name": "Ecolab",
                "host": "ecolab.wd1.myworkdayjobs.com",
                "tenant": "ecolab",
                "site": "Ecolab_External"
        },
        {
                "name": "F5",
                "host": "ffive.wd5.myworkdayjobs.com",
                "tenant": "ffive",
                "site": "f5jobs"
        },
        {
                "name": "Regeneron",
                "host": "regeneron.wd1.myworkdayjobs.com",
                "tenant": "regeneron",
                "site": "Careers"
        },
        {
                "name": "Mastercard",
                "host": "mastercard.wd1.myworkdayjobs.com",
                "tenant": "mastercard",
                "site": "CorporateCareers"
        },
        {
                "name": "CACI",
                "host": "caci.wd1.myworkdayjobs.com",
                "tenant": "caci",
                "site": "External"
        },
        {
                "name": "Gilead",
                "host": "gilead.wd1.myworkdayjobs.com",
                "tenant": "gilead",
                "site": "gileadcareers"
        },
        {
                "name": "Intel",
                "host": "intel.wd1.myworkdayjobs.com",
                "tenant": "intel",
                "site": "External"
        },
        {
                "name": "Illumina",
                "host": "illumina.wd1.myworkdayjobs.com",
                "tenant": "illumina",
                "site": "illumina-careers"
        },
        {
                "name": "Monolithic Power Systems",
                "host": "monolithicpower.wd12.myworkdayjobs.com",
                "tenant": "monolithicpower",
                "site": "MPS_Careers"
        },
        {
                "name": "T-Mobile",
                "host": "tmobile.wd1.myworkdayjobs.com",
                "tenant": "tmobile",
                "site": "External"
        },
        {
                "name": "Boeing",
                "host": "boeing.wd1.myworkdayjobs.com",
                "tenant": "boeing",
                "site": "EXTERNAL_CAREERS"
        },
        {
                "name": "Applied Materials",
                "host": "amat.wd1.myworkdayjobs.com",
                "tenant": "amat",
                "site": "External"
        },
        {
                "name": "Rackspace",
                "host": "rackspace.wd1.myworkdayjobs.com",
                "tenant": "rackspace",
                "site": "External"
        },
        {
                "name": "Stryker",
                "host": "stryker.wd1.myworkdayjobs.com",
                "tenant": "stryker",
                "site": "StrykerCareers"
        },
        {
                "name": "Crowe",
                "host": "crowe.wd12.myworkdayjobs.com",
                "tenant": "crowe",
                "site": "External_Careers"
        },
        {
                "name": "Trimble",
                "host": "trimble.wd1.myworkdayjobs.com",
                "tenant": "trimble",
                "site": "TrimbleCareers"
        },
        {
                "name": "Amgen",
                "host": "amgen.wd1.myworkdayjobs.com",
                "tenant": "amgen",
                "site": "Careers"
        },
        {
                "name": "Entegris",
                "host": "entegris.wd1.myworkdayjobs.com",
                "tenant": "entegris",
                "site": "entegriscareers"
        },
        {
                "name": "Equinix",
                "host": "equinix.wd1.myworkdayjobs.com",
                "tenant": "equinix",
                "site": "External"
        },
        {
                "name": "Ameren",
                "host": "ameren.wd1.myworkdayjobs.com",
                "tenant": "ameren",
                "site": "External"
        },
        {
                "name": "Booz Allen Hamilton",
                "host": "bah.wd1.myworkdayjobs.com",
                "tenant": "bah",
                "site": "BAH_Jobs"
        },
        {
                "name": "KLA",
                "host": "kla.wd1.myworkdayjobs.com",
                "tenant": "kla",
                "site": "search"
        },
        {
                "name": "Henry Schein",
                "host": "henryschein.wd1.myworkdayjobs.com",
                "tenant": "henryschein",
                "site": "External_Careers"
        },
        {
                "name": "Pfizer",
                "host": "pfizer.wd1.myworkdayjobs.com",
                "tenant": "pfizer",
                "site": "PfizerCareers"
        },
        {
                "name": "PayPal",
                "host": "paypal.wd1.myworkdayjobs.com",
                "tenant": "paypal",
                "site": "Jobs"
        },
        {
                "name": "Terex",
                "host": "terex.wd1.myworkdayjobs.com",
                "tenant": "terex",
                "site": "terexcareers"
        },
        {
                "name": "Stewart",
                "host": "stewart.wd1.myworkdayjobs.com",
                "tenant": "stewart",
                "site": "External"
        },
        {
                "name": "Northrop Grumman",
                "host": "ngc.wd1.myworkdayjobs.com",
                "tenant": "ngc",
                "site": "Northrop_Grumman_External_Site"
        },
        {
                "name": "Teledyne FLIR",
                "host": "flir.wd1.myworkdayjobs.com",
                "tenant": "flir",
                "site": "flircareers"
        },
        {
                "name": "Guidehouse",
                "host": "guidehouse.wd1.myworkdayjobs.com",
                "tenant": "guidehouse",
                "site": "External"
        },
        {
                "name": "Marsh McLennan",
                "host": "mmc.wd1.myworkdayjobs.com",
                "tenant": "mmc",
                "site": "Careers"
        },
        {
                "name": "Medtronic",
                "host": "medtronic.wd1.myworkdayjobs.com",
                "tenant": "medtronic",
                "site": "MedtronicCareers"
        },
        {
                "name": "RingCentral",
                "host": "ringcentral.wd1.myworkdayjobs.com",
                "tenant": "ringcentral",
                "site": "RingCentral_Careers"
        },
        {
                "name": "Relativity",
                "host": "kcura.wd1.myworkdayjobs.com",
                "tenant": "kcura",
                "site": "external_career_site"
        },
        {
                "name": "Unum",
                "host": "unum.wd1.myworkdayjobs.com",
                "tenant": "unum",
                "site": "External"
        },
        {
                "name": "3M",
                "host": "3m.wd1.myworkdayjobs.com",
                "tenant": "3m",
                "site": "search"
        },
        {
                "name": "Global Payments",
                "host": "tsys.wd1.myworkdayjobs.com",
                "tenant": "tsys",
                "site": "TSYS"
        },
        {
                "name": "American Family Insurance",
                "host": "amfam.wd1.myworkdayjobs.com",
                "tenant": "amfam",
                "site": "Careers"
        },
        {
                "name": "Mizuho Americas",
                "host": "mizuho.wd1.myworkdayjobs.com",
                "tenant": "mizuho",
                "site": "mizuhoamericas"
        },
        {
                "name": "Dow Jones",
                "host": "dowjones.wd1.myworkdayjobs.com",
                "tenant": "dowjones",
                "site": "Dow_Jones_Career"
        },
        {
                "name": "TaskUs",
                "host": "taskus.wd1.myworkdayjobs.com",
                "tenant": "taskus",
                "site": "Careers"
        },
        {
                "name": "Genworth Financial",
                "host": "gnw.wd1.myworkdayjobs.com",
                "tenant": "gnw",
                "site": "GNW"
        },
        {
                "name": "Trend Micro",
                "host": "trendmicro.wd3.myworkdayjobs.com",
                "tenant": "trendmicro",
                "site": "External"
        },
        {
                "name": "Truist",
                "host": "truist.wd1.myworkdayjobs.com",
                "tenant": "truist",
                "site": "Careers"
        },
        {
                "name": "Cardinal Health",
                "host": "cardinalhealth.wd1.myworkdayjobs.com",
                "tenant": "cardinalhealth",
                "site": "EXT"
        },
        {
                "name": "CoStar Group",
                "host": "costar.wd1.myworkdayjobs.com",
                "tenant": "costar",
                "site": "CoStarCareers"
        },
        {
                "name": "Santander",
                "host": "santander.wd3.myworkdayjobs.com",
                "tenant": "santander",
                "site": "SantanderCareers"
        },
        {
                "name": "McKesson",
                "host": "mckesson.wd3.myworkdayjobs.com",
                "tenant": "mckesson",
                "site": "External_Careers"
        },
        {
                "name": "Workday",
                "host": "workday.wd5.myworkdayjobs.com",
                "tenant": "workday",
                "site": "Workday"
        },
        {
                "name": "Ansira",
                "host": "ansira.wd1.myworkdayjobs.com",
                "tenant": "ansira",
                "site": "Ansira_Careers"
        },
        {
                "name": "Ares Management",
                "host": "aresmgmt.wd1.myworkdayjobs.com",
                "tenant": "aresmgmt",
                "site": "External"
        },
        {
                "name": "ASML",
                "host": "asml.wd3.myworkdayjobs.com",
                "tenant": "asml",
                "site": "ASMLEXT1"
        },
        {
                "name": "Assurant",
                "host": "assurant.wd1.myworkdayjobs.com",
                "tenant": "assurant",
                "site": "Assurant_Careers"
        },
        {
                "name": "Astreya",
                "host": "astreya.wd5.myworkdayjobs.com",
                "tenant": "astreya",
                "site": "life-at-astreya-opportunities"
        },
        {
                "name": "athenahealth",
                "host": "athenahealth.wd1.myworkdayjobs.com",
                "tenant": "athenahealth",
                "site": "External"
        },
        {
                "name": "AT&T",
                "host": "att.wd1.myworkdayjobs.com",
                "tenant": "att",
                "site": "attgeneral"
        },
        {
                "name": "AeroVironment",
                "host": "avav.wd1.myworkdayjobs.com",
                "tenant": "avav",
                "site": "avav"
        },
        {
                "name": "Baker Hughes",
                "host": "bakerhughes.wd5.myworkdayjobs.com",
                "tenant": "bakerhughes",
                "site": "BakerHughes"
        },
        {
                "name": "BlackBerry",
                "host": "bb.wd3.myworkdayjobs.com",
                "tenant": "bb",
                "site": "BlackBerry"
        },
        {
                "name": "BECU",
                "host": "becu.wd1.myworkdayjobs.com",
                "tenant": "becu",
                "site": "External"
        },
        {
                "name": "Bio-Techne",
                "host": "biotechne.wd5.myworkdayjobs.com",
                "tenant": "biotechne",
                "site": "Biotechne"
        },
        {
                "name": "Bristol Myers Squibb",
                "host": "bristolmyerssquibb.wd5.myworkdayjobs.com",
                "tenant": "bristolmyerssquibb",
                "site": "BMS"
        },
        {
                "name": "Capital Group",
                "host": "capgroup.wd1.myworkdayjobs.com",
                "tenant": "capgroup",
                "site": "capitalgroupcareers"
        },
        {
                "name": "Constellation Brands",
                "host": "cbrands.wd5.myworkdayjobs.com",
                "tenant": "cbrands",
                "site": "CBI_External_Careers"
        },
        {
                "name": "CDK Global",
                "host": "cdk.wd1.myworkdayjobs.com",
                "tenant": "cdk",
                "site": "CDK"
        },
        {
                "name": "Centene",
                "host": "centene.wd5.myworkdayjobs.com",
                "tenant": "centene",
                "site": "Centene_External"
        },
        {
                "name": "Citi",
                "host": "citi.wd5.myworkdayjobs.com",
                "tenant": "citi",
                "site": "2"
        },
        {
                "name": "Cox Enterprises",
                "host": "cox.wd1.myworkdayjobs.com",
                "tenant": "cox",
                "site": "Cox_External_Career_Site_1"
        },
        {
                "name": "Credit Acceptance",
                "host": "creditacceptance.wd5.myworkdayjobs.com",
                "tenant": "creditacceptance",
                "site": "Credit_Acceptance"
        },
        {
                "name": "CrowdStrike",
                "host": "crowdstrike.wd5.myworkdayjobs.com",
                "tenant": "crowdstrike",
                "site": "crowdstrikecareers"
        },
        {
                "name": "CVS Health",
                "host": "cvshealth.wd1.myworkdayjobs.com",
                "tenant": "cvshealth",
                "site": "CVS_Health_Careers"
        },
        {
                "name": "Cushman & Wakefield",
                "host": "cw.wd1.myworkdayjobs.com",
                "tenant": "cw",
                "site": "External"
        },
        {
                "name": "Deckers Brands (HOKA)",
                "host": "deckers.wd5.myworkdayjobs.com",
                "tenant": "deckers",
                "site": "Deckers"
        },
        {
                "name": "Deluxe",
                "host": "deluxe.wd5.myworkdayjobs.com",
                "tenant": "deluxe",
                "site": "USA_CAN"
        },
        {
                "name": "Dexcom",
                "host": "dexcom.wd1.myworkdayjobs.com",
                "tenant": "dexcom",
                "site": "Dexcom"
        },
        {
                "name": "Disney",
                "host": "disney.wd5.myworkdayjobs.com",
                "tenant": "disney",
                "site": "disneycareer"
        },
        {
                "name": "Enovis",
                "host": "enovis.wd5.myworkdayjobs.com",
                "tenant": "enovis",
                "site": "enovis"
        },
        {
                "name": "Epicor Software",
                "host": "epicorsoftware.wd5.myworkdayjobs.com",
                "tenant": "epicorsoftware",
                "site": "epicorjobs"
        },
        {
                "name": "Equiniti",
                "host": "equiniti.wd3.myworkdayjobs.com",
                "tenant": "equiniti",
                "site": "Opportunities"
        },
        {
                "name": "ERCOT",
                "host": "ercot.wd1.myworkdayjobs.com",
                "tenant": "ercot",
                "site": "ercot_careers"
        },
        {
                "name": "Exact Sciences",
                "host": "exactsciences.wd1.myworkdayjobs.com",
                "tenant": "exactsciences",
                "site": "Exact_Sciences"
        },
        {
                "name": "Expedia Group",
                "host": "expedia.wd108.myworkdayjobs.com",
                "tenant": "expedia",
                "site": "search"
        },
        {
                "name": "Fiserv",
                "host": "fiserv.wd5.myworkdayjobs.com",
                "tenant": "fiserv",
                "site": "EXT"
        },
        {
                "name": "Forcepoint",
                "host": "forcepoint.wd1.myworkdayjobs.com",
                "tenant": "forcepoint",
                "site": "external-careers"
        },
        {
                "name": "Gartner",
                "host": "gartner.wd5.myworkdayjobs.com",
                "tenant": "gartner",
                "site": "EXT"
        },
        {
                "name": "Gates Foundation",
                "host": "gatesfoundation.wd1.myworkdayjobs.com",
                "tenant": "gatesfoundation",
                "site": "Gates"
        },
        {
                "name": "GEICO",
                "host": "geico.wd1.myworkdayjobs.com",
                "tenant": "geico",
                "site": "External"
        },
        {
                "name": "General Motors",
                "host": "generalmotors.wd5.myworkdayjobs.com",
                "tenant": "generalmotors",
                "site": "Careers_GM"
        },
        {
                "name": "Global Infrastructure Partners",
                "host": "gi.wd1.myworkdayjobs.com",
                "tenant": "gi",
                "site": "Global_Infrastructure"
        },
        {
                "name": "GlobalFoundries",
                "host": "globalfoundries.wd1.myworkdayjobs.com",
                "tenant": "globalfoundries",
                "site": "External"
        },
        {
                "name": "RTX (Raytheon)",
                "host": "globalhr.wd5.myworkdayjobs.com",
                "tenant": "globalhr",
                "site": "REC_RTX_Ext_Gateway"
        },
        {
                "name": "Greystar",
                "host": "greystar.wd1.myworkdayjobs.com",
                "tenant": "greystar",
                "site": "External"
        },
        {
                "name": "GSK",
                "host": "gsk.wd5.myworkdayjobs.com",
                "tenant": "gsk",
                "site": "GSKCareers"
        },
        {
                "name": "Greenberg Traurig",
                "host": "gtlaw.wd1.myworkdayjobs.com",
                "tenant": "gtlaw",
                "site": "GTLAW"
        },
        {
                "name": "GTT Communications",
                "host": "gtt.wd3.myworkdayjobs.com",
                "tenant": "gtt",
                "site": "external"
        },
        {
                "name": "Guardian Life",
                "host": "guardianlife.wd5.myworkdayjobs.com",
                "tenant": "guardianlife",
                "site": "guardian-life-careers"
        },
        {
                "name": "Holman",
                "host": "holmanautogroup.wd1.myworkdayjobs.com",
                "tenant": "holmanautogroup",
                "site": "HolmanEnterprisesCareers"
        },
        {
                "name": "HP",
                "host": "hp.wd5.myworkdayjobs.com",
                "tenant": "hp",
                "site": "ExternalCareerSite"
        },
        {
                "name": "ICF",
                "host": "icf.wd5.myworkdayjobs.com",
                "tenant": "icf",
                "site": "ICFExternal_Career_Site"
        },
        {
                "name": "Invenergy",
                "host": "invenergyllc.wd1.myworkdayjobs.com",
                "tenant": "invenergyllc",
                "site": "invenergycareers"
        },
        {
                "name": "IQVIA",
                "host": "iqvia.wd1.myworkdayjobs.com",
                "tenant": "iqvia",
                "site": "IQVIA"
        },
        {
                "name": "Iron Mountain",
                "host": "ironmountain.wd5.myworkdayjobs.com",
                "tenant": "ironmountain",
                "site": "iron-mountain-jobs"
        },
        {
                "name": "Itron",
                "host": "itron.wd5.myworkdayjobs.com",
                "tenant": "itron",
                "site": "Itron"
        },
        {
                "name": "Blue Yonder (JDA)",
                "host": "jda.wd5.myworkdayjobs.com",
                "tenant": "jda",
                "site": "JDA_Careers"
        },
        {
                "name": "Johnson & Johnson",
                "host": "jj.wd5.myworkdayjobs.com",
                "tenant": "jj",
                "site": "JJ"
        },
        {
                "name": "JLL",
                "host": "jll.wd1.myworkdayjobs.com",
                "tenant": "jll",
                "site": "jllcareers"
        },
        {
                "name": "Root Insurance",
                "host": "joinroot.wd1.myworkdayjobs.com",
                "tenant": "joinroot",
                "site": "joinroot"
        },
        {
                "name": "Leidos",
                "host": "leidos.wd5.myworkdayjobs.com",
                "tenant": "leidos",
                "site": "External"
        },
        {
                "name": "LivaNova",
                "host": "livanova.wd5.myworkdayjobs.com",
                "tenant": "livanova",
                "site": "Search"
        },
        {
                "name": "Lowe's",
                "host": "lowes.wd5.myworkdayjobs.com",
                "tenant": "lowes",
                "site": "LWS_External_CS"
        },
        {
                "name": "LPL Financial",
                "host": "lplfinancial.wd1.myworkdayjobs.com",
                "tenant": "lplfinancial",
                "site": "External"
        },
        {
                "name": "Lytx",
                "host": "lytx.wd1.myworkdayjobs.com",
                "tenant": "lytx",
                "site": "Lytx"
        },
        {
                "name": "Dotdash Meredith",
                "host": "meredith.wd5.myworkdayjobs.com",
                "tenant": "meredith",
                "site": "EXT"
        },
        {
                "name": "Reece USA (MORSCO)",
                "host": "morsco.wd5.myworkdayjobs.com",
                "tenant": "morsco",
                "site": "Reece_Careers"
        },
        {
                "name": "Motorola Solutions",
                "host": "motorolasolutions.wd5.myworkdayjobs.com",
                "tenant": "motorolasolutions",
                "site": "Careers"
        },
        {
                "name": "McDermott Will & Emery",
                "host": "mwe.wd5.myworkdayjobs.com",
                "tenant": "mwe",
                "site": "mwe_careers"
        },
        {
                "name": "AmerisourceBergen (Cencora)",
                "host": "myhrabc.wd5.myworkdayjobs.com",
                "tenant": "myhrabc",
                "site": "Global"
        },
        {
                "name": "North American Bancard",
                "host": "nabancard.wd1.myworkdayjobs.com",
                "tenant": "nabancard",
                "site": "nab"
        },
        {
                "name": "Nordstrom",
                "host": "nordstrom.wd501.myworkdayjobs.com",
                "tenant": "nordstrom",
                "site": "nordstrom_careers"
        },
        {
                "name": "NVIDIA",
                "host": "nvidia.wd5.myworkdayjobs.com",
                "tenant": "nvidia",
                "site": "NVIDIAExternalCareerSite"
        },
        {
                "name": "Old Republic Title",
                "host": "oldrepublic.wd1.myworkdayjobs.com",
                "tenant": "oldrepublic",
                "site": "oldrepublictitle"
        },
        {
                "name": "Yahoo",
                "host": "ouryahoo.wd5.myworkdayjobs.com",
                "tenant": "ouryahoo",
                "site": "careers"
        },
        {
                "name": "Oxford Industries (Tommy Bahama)",
                "host": "oxford.wd5.myworkdayjobs.com",
                "tenant": "oxford",
                "site": "TommyBahamaUS"
        },
        {
                "name": "Parsons",
                "host": "parsons.wd5.myworkdayjobs.com",
                "tenant": "parsons",
                "site": "Search"
        },
        {
                "name": "Philips",
                "host": "philips.wd3.myworkdayjobs.com",
                "tenant": "philips",
                "site": "jobs-and-careers"
        },
        {
                "name": "PIMCO",
                "host": "pimco.wd1.myworkdayjobs.com",
                "tenant": "pimco",
                "site": "pimco-careers"
        },
        {
                "name": "Polaris",
                "host": "polaris.wd5.myworkdayjobs.com",
                "tenant": "polaris",
                "site": "PolarisJobs"
        },
        {
                "name": "Premera Blue Cross",
                "host": "premera.wd5.myworkdayjobs.com",
                "tenant": "premera",
                "site": "Premera"
        },
        {
                "name": "Prologis",
                "host": "prologis.wd5.myworkdayjobs.com",
                "tenant": "prologis",
                "site": "Prologis_External_Careers"
        },
        {
                "name": "PwC",
                "host": "pwc.wd3.myworkdayjobs.com",
                "tenant": "pwc",
                "site": "US_Experienced_Careers"
        },
        {
                "name": "Q2",
                "host": "q2ebanking.wd5.myworkdayjobs.com",
                "tenant": "q2ebanking",
                "site": "Q2"
        },
        {
                "name": "Qurate Retail Group (QVC)",
                "host": "qvc.wd5.myworkdayjobs.com",
                "tenant": "qvc",
                "site": "QRG"
        },
        {
                "name": "RAND Corporation",
                "host": "rand.wd5.myworkdayjobs.com",
                "tenant": "rand",
                "site": "External_Career_Site"
        },
        {
                "name": "Remitly",
                "host": "remitly.wd5.myworkdayjobs.com",
                "tenant": "remitly",
                "site": "Remitly_Careers"
        },
        {
                "name": "SailPoint",
                "host": "sailpoint.wd1.myworkdayjobs.com",
                "tenant": "sailpoint",
                "site": "SailPoint"
        },
        {
                "name": "Samsung Electronics",
                "host": "sec.wd3.myworkdayjobs.com",
                "tenant": "sec",
                "site": "Samsung_Careers"
        },
        {
                "name": "ServiceTitan",
                "host": "servicetitan.wd1.myworkdayjobs.com",
                "tenant": "servicetitan",
                "site": "ServiceTitan"
        },
        {
                "name": "Simon Property Group",
                "host": "simon.wd1.myworkdayjobs.com",
                "tenant": "simon",
                "site": "Simon"
        },
        {
                "name": "Sierra Nevada Corporation",
                "host": "snc.wd1.myworkdayjobs.com",
                "tenant": "snc",
                "site": "SNC_External_Career_Site"
        },
        {
                "name": "SOLV Energy",
                "host": "solvenergy.wd1.myworkdayjobs.com",
                "tenant": "solvenergy",
                "site": "SOLV_External_Career"
        },
        {
                "name": "Sprinklr",
                "host": "sprinklr.wd1.myworkdayjobs.com",
                "tenant": "sprinklr",
                "site": "careers"
        },
        {
                "name": "Starr Companies",
                "host": "starrcompanies.wd1.myworkdayjobs.com",
                "tenant": "starrcompanies",
                "site": "careers"
        },
        {
                "name": "Stride",
                "host": "strideinc.wd1.myworkdayjobs.com",
                "tenant": "strideinc",
                "site": "SK"
        },
        {
                "name": "SWBC",
                "host": "swbc.wd1.myworkdayjobs.com",
                "tenant": "swbc",
                "site": "Swivel"
        },
        {
                "name": "Texas Mutual",
                "host": "texasmutual.wd1.myworkdayjobs.com",
                "tenant": "texasmutual",
                "site": "texas_mutual_careers"
        },
        {
                "name": "Thomson Reuters",
                "host": "thomsonreuters.wd5.myworkdayjobs.com",
                "tenant": "thomsonreuters",
                "site": "External_Career_Site"
        },
        {
                "name": "TransUnion",
                "host": "transunion.wd5.myworkdayjobs.com",
                "tenant": "transunion",
                "site": "TransUnion"
        },
        {
                "name": "UCAR",
                "host": "ucar.wd5.myworkdayjobs.com",
                "tenant": "ucar",
                "site": "UCAR_Careers"
        },
        {
                "name": "UT Austin",
                "host": "utaustin.wd1.myworkdayjobs.com",
                "tenant": "utaustin",
                "site": "UTstaff"
        },
        {
                "name": "Vanguard",
                "host": "vanguard.wd5.myworkdayjobs.com",
                "tenant": "vanguard",
                "site": "vanguard_external"
        },
        {
                "name": "Verizon",
                "host": "verizon.wd12.myworkdayjobs.com",
                "tenant": "verizon",
                "site": "verizon-careers"
        },
        {
                "name": "Western Union",
                "host": "westernunion.wd5.myworkdayjobs.com",
                "tenant": "westernunion",
                "site": "WesternUnionJobs"
        },
        {
                "name": "WP Engine",
                "host": "wpengine.wd1.myworkdayjobs.com",
                "tenant": "wpengine",
                "site": "WP_Engine"
        },
        {
                "name": "Xcel Energy",
                "host": "xcelenergy.wd1.myworkdayjobs.com",
                "tenant": "xcelenergy",
                "site": "External"
        },
        {
                "name": "Xylem",
                "host": "xylem.wd5.myworkdayjobs.com",
                "tenant": "xylem",
                "site": "xylem-careers"
        },
        {
                "name": "YETI",
                "host": "yeticoolers.wd5.myworkdayjobs.com",
                "tenant": "yeticoolers",
                "site": "YETI"
        },
        {
                "name": "Zayo Group",
                "host": "zayo.wd1.myworkdayjobs.com",
                "tenant": "zayo",
                "site": "Zayo_Careers"
        },
        {
                "name": "Zendesk",
                "host": "zendesk.wd1.myworkdayjobs.com",
                "tenant": "zendesk",
                "site": "zendesk"
        },
        {
                "name": "Zillow Group",
                "host": "zillow.wd5.myworkdayjobs.com",
                "tenant": "zillow",
                "site": "Zillow_Group_External"
        },
        {
                "name": "Zoom",
                "host": "zoom.wd5.myworkdayjobs.com",
                "tenant": "zoom",
                "site": "Zoom"
        },
        {
                "name": "Pursuit Collection",
                "host": "pursuitcollection.wd501.myworkdayjobs.com",
                "tenant": "pursuitcollection",
                "site": "pursuit"
        }
],
    "targeted_company_sweeps": {
        "seattle_wa": ["Apple", "Meta", "Google", "Costco", "Avalara", "DocuSign", "REI", "Alaska Airlines", "Weyerhaeuser", "PACCAR", "Port of Seattle"],
        "denver_co": ["Apple", "Google", "Charles Schwab", "Arrow Electronics", "Lockheed Martin", "Ball Aerospace", "Newmont", "Vail Resorts", "United Airlines", "Western Union"],
        "portland_or": ["Nike", "Intel", "Apple", "Google", "Tektronix", "Daimler Truck", "Columbia Sportswear", "Port of Portland"],
        "austin_tx": ["Apple", "Meta", "Google", "Tesla", "Oracle", "Charles Schwab", "Visa", "CrowdStrike", "Atlassian", "Whole Foods", "AMD", "Nvidia"],
        "us_national": ["Apple", "Meta", "Google", "Microsoft", "Amazon", "Nvidia", "OpenAI", "Anthropic", "Palantir"]
    }
}
