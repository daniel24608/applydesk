"""Text helpers: normalization, skill lexicon, synonyms, dates, verbs.

Everything here is deterministic and offline. The lexicon is intentionally
broad but not exhaustive; unknown technical terms are still matched through
content-token overlap.
"""
from __future__ import annotations

import re
from datetime import date

# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------

_DASHES = re.compile(r"[‐-―−]")
_QUOTES = {"‘": "'", "’": "'", "“": '"', "”": '"'}


def clean(text: str) -> str:
    """Normalize unicode punctuation and whitespace, keep case."""
    if not text:
        return ""
    for k, v in _QUOTES.items():
        text = text.replace(k, v)
    text = text.replace(" ", " ").replace("\t", " ")
    return re.sub(r"[ ]{2,}", " ", text).strip()


def norm(text: str) -> str:
    """Lowercase matching form. Keeps + # / & - . only inside tokens."""
    t = clean(text).lower()
    t = _DASHES.sub("-", t)
    t = re.sub(r"(?<![a-z0-9])\.net\b", " dotnet ", t)
    t = re.sub(r"[^a-z0-9+#/&.\- ]", " ", t)
    # strip . / & - unless between alphanumerics
    t = re.sub(r"(?<![a-z0-9])[./&\-]|[./&\-](?![a-z0-9+#])", " ", t)
    return " " + re.sub(r"\s+", " ", t).strip() + " "


STOPWORDS = set(
    """a an the and or of to in on for with by at from as is are be been being was were will would
    can could should may might must shall do does did done have has had having this that these those
    it its we our you your they their them he she his her i me my us who whom which what when where
    why how all any both each few more most other some such no nor not only own same so than too very
    s t just into over under about above below up down out off again further then once here there also
    etc ie eg via per across within without between through during before after while including include
    includes ability able experience experienced strong excellent good great work working works years
    year plus skills skill knowledge understanding proficiency proficient familiarity familiar demonstrated
    proven track record role team teams candidate ideal position job company new using use used well
    preferred required requirement requirements qualification qualifications minimum basic bonus nice
    least degree equivalent related field environment fast paced ensure help helps like etc."""
    .split()
)


def stem(w: str) -> str:
    if len(w) > 5 and w.endswith("ing"):
        return w[:-3]
    if len(w) > 4 and w.endswith("ied"):
        return w[:-3] + "y"
    if len(w) > 4 and w.endswith("ed"):
        return w[:-2]
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def content_tokens(text: str) -> set[str]:
    toks = norm(text).split()
    out = set()
    for t in toks:
        t = t.strip(".-/&")
        if len(t) < 2 or t in STOPWORDS or t.isdigit():
            continue
        out.add(stem(t))
    return out


# ---------------------------------------------------------------------------
# Lexicon: canonical key -> (display, [variants])
# ---------------------------------------------------------------------------

_LEX_RAW = {
    # languages
    "python": ("Python", []), "java": ("Java", []), "javascript": ("JavaScript", ["js", "java script", "ecmascript"]),
    "typescript": ("TypeScript", ["ts"]), "c++": ("C++", ["cpp"]), "c#": ("C#", ["csharp", "c sharp"]),
    "dotnet": (".NET", ["dot net"]), "go": ("Go", ["golang"]), "rust": ("Rust", []), "ruby": ("Ruby", []),
    "php": ("PHP", []), "swift": ("Swift", []), "kotlin": ("Kotlin", []), "scala": ("Scala", []), "r": ("R", []),
    "matlab": ("MATLAB", []), "sql": ("SQL", ["structured query language"]), "bash": ("Bash", ["shell scripting"]),
    "html": ("HTML", ["html5"]), "css": ("CSS", ["css3"]), "vba": ("VBA", []),
    # frameworks / tools
    "react": ("React", ["react.js", "reactjs"]), "angular": ("Angular", []), "angularjs": ("AngularJS", []),
    "vue": ("Vue", ["vue.js", "vuejs"]),
    "node.js": ("Node.js", ["nodejs", "node"]), "django": ("Django", []), "flask": ("Flask", []),
    "fastapi": ("FastAPI", []), "spring": ("Spring", ["spring boot"]), "rails": ("Rails", ["ruby on rails"]),
    "pandas": ("pandas", []), "numpy": ("NumPy", []), "scikit-learn": ("scikit-learn", ["sklearn", "scikit learn"]),
    "tensorflow": ("TensorFlow", []), "pytorch": ("PyTorch", ["torch"]), "spark": ("Spark", ["apache spark", "pyspark"]),
    "hadoop": ("Hadoop", []), "kafka": ("Kafka", ["apache kafka"]), "airflow": ("Airflow", ["apache airflow"]),
    "dbt": ("dbt", []), "snowflake": ("Snowflake", []), "bigquery": ("BigQuery", ["big query"]),
    "redshift": ("Redshift", []), "databricks": ("Databricks", []),
    "postgresql": ("PostgreSQL", ["postgres", "psql"]), "mysql": ("MySQL", []), "mongodb": ("MongoDB", ["mongo"]),
    "redis": ("Redis", []), "elasticsearch": ("Elasticsearch", ["elastic search"]), "graphql": ("GraphQL", []),
    "rest api": ("REST APIs", ["rest", "restful", "restful api", "rest apis", "apis", "api"]),
    "microservices": ("microservices", ["microservice", "micro-services"]),
    "docker": ("Docker", ["containers", "containerization"]), "kubernetes": ("Kubernetes", ["k8s"]),
    "terraform": ("Terraform", []), "ansible": ("Ansible", []), "jenkins": ("Jenkins", []),
    "ci/cd": ("CI/CD", ["cicd", "continuous integration", "continuous delivery", "continuous deployment"]),
    "git": ("Git", ["github", "gitlab", "version control"]), "linux": ("Linux", ["unix"]),
    "aws": ("AWS", ["amazon web services"]), "gcp": ("GCP", ["google cloud", "google cloud platform"]),
    "azure": ("Azure", ["microsoft azure"]), "cloud": ("cloud", ["cloud computing"]),
    "tableau": ("Tableau", []), "power bi": ("Power BI", ["powerbi"]), "looker": ("Looker", []),
    "excel": ("Excel", ["microsoft excel", "ms excel", "spreadsheets", "spreadsheet"]),
    "google sheets": ("Google Sheets", []), "salesforce": ("Salesforce", ["sfdc"]), "hubspot": ("HubSpot", []),
    "jira": ("Jira", []), "confluence": ("Confluence", []), "figma": ("Figma", []), "sketch": ("Sketch", []),
    "adobe creative suite": ("Adobe Creative Suite", ["photoshop", "illustrator", "indesign"]),
    "sap": ("SAP", []), "quickbooks": ("QuickBooks", []), "netsuite": ("NetSuite", []), "workday": ("Workday", []),
    "google analytics": ("Google Analytics", ["ga4"]), "sas": ("SAS", []), "spss": ("SPSS", []), "stata": ("Stata", []),
    "selenium": ("Selenium", []), "cypress": ("Cypress", []), "pytest": ("pytest", []),
    # methods / domains
    "machine learning": ("machine learning", ["ml"]), "deep learning": ("deep learning", []),
    "artificial intelligence": ("artificial intelligence", ["ai"]),
    "natural language processing": ("natural language processing", ["nlp"]),
    "computer vision": ("computer vision", []), "large language models": ("large language models", ["llm", "llms"]),
    "data analysis": ("data analysis", ["data analytics", "analytics", "analyzing data", "analyze data", "data analyst", "analyzed data"]),
    "data visualization": ("data visualization", ["dashboards", "dashboard", "visualization", "visualizations"]),
    "data modeling": ("data modeling", ["data modelling", "data models"]),
    "data pipelines": ("data pipelines", ["etl", "elt", "data pipeline", "pipelines"]),
    "data engineering": ("data engineering", []), "data warehousing": ("data warehousing", ["data warehouse"]),
    "statistics": ("statistics", ["statistical analysis", "statistical"]),
    "a/b testing": ("A/B testing", ["ab testing", "split testing", "experimentation", "experiments"]),
    "forecasting": ("forecasting", ["forecasts", "forecast"]), "financial modeling": ("financial modeling", ["financial models", "financial modelling"]),
    "budgeting": ("budgeting", ["budgets", "budget management"]), "accounting": ("accounting", []),
    "auditing": ("auditing", ["audit", "audits"]), "compliance": ("compliance", ["regulatory compliance"]),
    "risk management": ("risk management", ["risk assessment"]), "supply chain": ("supply chain", ["logistics"]),
    "inventory management": ("inventory management", ["inventory"]), "procurement": ("procurement", ["purchasing", "sourcing"]),
    "operations": ("operations", ["ops"]), "process improvement": ("process improvement", ["continuous improvement", "process optimization"]),
    "lean": ("Lean", ["lean six sigma"]), "six sigma": ("Six Sigma", []),
    "project management": ("project management", ["managing projects", "program management"]),
    "product management": ("product management", ["product manager"]),
    "agile": ("Agile", ["scrum", "kanban", "sprint planning"]), "roadmap": ("roadmapping", ["roadmaps", "product roadmap"]),
    "requirements gathering": ("requirements gathering", ["business requirements", "requirements analysis"]),
    "user research": ("user research", ["usability testing", "user interviews"]),
    "user experience": ("user experience", ["ux"]), "user interface": ("user interface", ["ui"]),
    "wireframing": ("wireframing", ["wireframes", "prototyping", "prototypes"]),
    "seo": ("SEO", ["search engine optimization"]), "sem": ("SEM", ["search engine marketing", "paid search"]),
    "digital marketing": ("digital marketing", ["online marketing"]), "content marketing": ("content marketing", ["content strategy"]),
    "social media": ("social media", ["social media marketing"]), "email marketing": ("email marketing", ["email campaigns"]),
    "marketing analytics": ("marketing analytics", []), "brand management": ("brand management", ["branding"]),
    "crm": ("CRM", ["customer relationship management"]), "sales": ("sales", ["selling"]),
    "business development": ("business development", ["biz dev"]), "account management": ("account management", ["key accounts"]),
    "customer success": ("customer success", ["client success"]), "customer service": ("customer service", ["customer support"]),
    "lead generation": ("lead generation", ["pipeline generation"]), "negotiation": ("negotiation", ["negotiating", "negotiated"]),
    "market research": ("market research", ["competitive analysis"]), "strategy": ("strategy", ["strategic planning"]),
    "p&l": ("P&L", ["profit and loss"]), "kpis": ("KPIs", ["kpi", "key performance indicators", "metrics"]),
    "okrs": ("OKRs", ["okr"]), "reporting": ("reporting", ["reports"]),
    "recruiting": ("recruiting", ["recruitment", "talent acquisition", "hiring"]), "onboarding": ("onboarding", []),
    "training": ("training", ["trained", "workshops"]), "human resources": ("human resources", ["hr"]),
    "cybersecurity": ("cybersecurity", ["information security", "infosec", "security"]),
    "networking": ("networking", ["tcp/ip", "network administration"]), "testing": ("testing", ["qa", "quality assurance", "test automation", "unit testing"]),
    "system design": ("system design", ["distributed systems", "architecture"]),
    "mobile development": ("mobile development", ["ios", "android", "mobile apps"]),
    "web development": ("web development", ["front-end", "frontend", "back-end", "backend", "full-stack", "full stack"]),
    "technical writing": ("technical writing", ["documentation"]), "research": ("research", []),
    "grant writing": ("grant writing", []), "event planning": ("event planning", ["events"]),
    "public speaking": ("public speaking", ["presentations", "presenting", "presented", "present findings"]),
    "healthcare": ("healthcare", ["clinical"]), "hipaa": ("HIPAA", []), "gaap": ("GAAP", []), "sox": ("SOX", ["sarbanes-oxley"]),
    "cad": ("CAD", ["autocad", "solidworks"]),
    # competencies
    "leadership": ("leadership", ["led", "lead", "leading"]), "mentoring": ("mentoring", ["mentored", "mentor", "coaching", "coached"]),
    "communication": ("communication", ["communications", "communicating", "written and verbal"]),
    "stakeholder management": ("stakeholder management", ["stakeholders", "stakeholder engagement", "stakeholder"]),
    "cross-functional": ("cross-functional", ["cross functional", "cross-functionally"]),
    "collaboration": ("collaboration", ["collaborated", "collaborative", "teamwork", "partnered"]),
    "problem solving": ("problem solving", ["problem-solving", "troubleshooting", "troubleshoot", "root cause"]),
    "analytical": ("analytical skills", ["analytical", "analysis"]),
    "attention to detail": ("attention to detail", ["detail-oriented", "detail oriented"]),
    "time management": ("time management", ["prioritization", "prioritize"]),
    "people management": ("people management", ["direct reports", "managed a team", "team management"]),
}

LEXICON: dict[str, str] = {}          # canonical -> display
VARIANT_TO_CANON: dict[str, str] = {}  # normalized phrase -> canonical
for _canon, (_disp, _vars) in _LEX_RAW.items():
    LEXICON[_canon] = _disp
    for _v in [_canon, _disp] + _vars:
        _n = norm(_v).strip()
        if _n:
            VARIANT_TO_CANON.setdefault(_n, _canon)

# Short or ambiguous variants that should only match as exact words and never in prose like
# "go to market" — we skip a few that cause false positives unless context suggests otherwise.
_AMBIGUOUS = {"go", "r", "node", "rest", "lead", "led", "leading", "ops", "ts", "js", "ai", "ui", "ux",
              "api", "apis", "audit", "events", "reports", "security", "training", "sales", "research",
              "analysis", "analytical", "inventory", "forecast", "metrics", "hiring", "statistical",
              "pipelines", "experiments", "trained", "stakeholder", "selling", "budgets", "hr", "qa", "cloud"}

_PHRASES_BY_LEN = sorted(VARIANT_TO_CANON.keys(), key=lambda s: -len(s))


def find_terms(text: str, strict: bool = True) -> dict[str, str]:
    """Return {canonical: surface_form_as_written} for lexicon terms present in text.

    strict=True skips short/ambiguous variants (e.g. "lead", "api") unless they are the
    canonical term itself. Use strict for job descriptions, loose for the candidate's facts."""
    n = norm(text)
    found: dict[str, str] = {}
    original = clean(text)
    for phrase in _PHRASES_BY_LEN:
        canon = VARIANT_TO_CANON[phrase]
        if canon in found:
            continue
        if strict and phrase in _AMBIGUOUS and phrase != norm(canon).strip():
            continue
        pat = " " + phrase + " "
        hit = pat in n or (" " + phrase + "s ") in n
        if not hit:
            continue
        if phrase in ("go", "r") and not re.search(r"\b(go|golang|r)\b\s*(,|/|and|programming|language)", original, re.I):
            # avoid matching the verb "go" / stray letter "r"
            if not re.search(r"(python|java|sql|c\+\+)[^.]{0,30}\b(go|r)\b", original, re.I):
                continue
        m = re.search(r"(?<![A-Za-z0-9])" + re.escape(phrase).replace(r"\ ", r"[\s\-]+") + r"s?(?![A-Za-z0-9])", original, re.I)
        found[canon] = m.group(0) if m else LEXICON[canon]
    return found


def is_ambiguous(phrase: str) -> bool:
    return norm(phrase).strip() in _AMBIGUOUS


# ---------------------------------------------------------------------------
# Dates
# ---------------------------------------------------------------------------

MONTHS = {m: i + 1 for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
MONTHS["sept"] = 9
SEASONS = {"spring": 3, "summer": 6, "fall": 9, "autumn": 9, "winter": 12}
MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

_MON = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|spring|summer|fall|autumn|winter)"
_ONE = rf"(?:{_MON}\.?,?\s+\d{{4}}|\d{{1,2}}/\d{{4}}|\d{{4}}-\d{{2}}|\d{{4}})"
_END = rf"(?:{_ONE}|present|current|now|ongoing|today)"
DATE_RANGE_RE = re.compile(rf"({_ONE})\s*(?:-|–|—|to|until|through)\s*({_END})", re.I)
SINGLE_DATE_RE = re.compile(rf"(?<![\d/])({_ONE})(?![\d/])", re.I)


def parse_one_date(s: str):
    """Return (year, month or None) or None for present."""
    s = s.strip().lower().rstrip(".,")
    if s in ("present", "current", "now", "ongoing", "today"):
        return None
    m = re.match(r"(\d{1,2})/(\d{4})", s)
    if m:
        return int(m.group(2)), int(m.group(1))
    m = re.match(r"(\d{4})-(\d{2})", s)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.match(rf"({_MON})\.?,?\s+(\d{{4}})", s, re.I)
    if m:
        w = m.group(1).lower()
        mon = SEASONS.get(w) or MONTHS.get(w[:4] if w.startswith("sept") else w[:3])
        return int(m.group(2)), mon
    m = re.match(r"(\d{4})", s)
    if m:
        return int(m.group(1)), None
    return ("?", None)


def fmt_date(d, present_word="Present") -> str:
    if d is None:
        return present_word
    if d[0] == "?":
        return ""
    y, m = d
    return f"{MONTH_NAMES[m - 1]} {y}" if m else str(y)


def extract_date_range(text: str):
    """Find a date range or single date. Returns (start, end, matched_text) where start/end are
    parsed tuples (None end == present). Returns (None, None, '') when nothing found."""
    m = DATE_RANGE_RE.search(text)
    if m:
        return parse_one_date(m.group(1)), parse_one_date(m.group(2)), m.group(0)
    m = SINGLE_DATE_RE.search(text)
    if m:
        d = parse_one_date(m.group(1))
        return d, d, m.group(0)
    return None, None, ""


def months_between(start, end) -> int:
    if not start or start[0] == "?":
        return 0
    today = date.today()
    ey, em = (today.year, today.month) if end is None else (end[0], end[1] or 12)
    sy, sm = start[0], start[1] or 1
    if ey == "?":
        return 0
    return max(0, (ey - sy) * 12 + (em - sm) + 1)


# ---------------------------------------------------------------------------
# Verbs and wording
# ---------------------------------------------------------------------------

# base -> past. Used to convert "Responsible for managing" -> "Managed" faithfully.
VERBS = {
    "manage": "managed", "lead": "led", "build": "built", "develop": "developed", "design": "designed",
    "create": "created", "coordinate": "coordinated", "oversee": "oversaw", "maintain": "maintained",
    "analyze": "analyzed", "prepare": "prepared", "write": "wrote", "run": "ran", "train": "trained",
    "mentor": "mentored", "supervise": "supervised", "handle": "handled", "monitor": "monitored",
    "track": "tracked", "process": "processed", "review": "reviewed", "organize": "organized",
    "plan": "planned", "schedule": "scheduled", "implement": "implemented", "support": "supported",
    "conduct": "conducted", "deliver": "delivered", "launch": "launched", "own": "owned", "test": "tested",
    "document": "documented", "present": "presented", "report": "reported", "research": "researched",
    "recruit": "recruited", "hire": "hired", "onboard": "onboarded", "negotiate": "negotiated",
    "sell": "sold", "teach": "taught", "drive": "drove", "set": "set", "facilitate": "facilitated",
    "administer": "administered", "audit": "audited", "reconcile": "reconciled", "forecast": "forecasted",
    "budget": "budgeted", "evaluate": "evaluated", "assess": "assessed", "resolve": "resolved",
    "triage": "triaged", "answer": "answered", "respond": "responded", "communicate": "communicated",
    "draft": "drafted", "edit": "edited", "update": "updated", "operate": "operated", "direct": "directed",
    "execute": "executed", "ensure": "ensured", "collect": "collected", "compile": "compiled",
    "deploy": "deployed", "automate": "automated", "optimize": "optimized", "migrate": "migrated",
    "integrate": "integrated", "configure": "configured", "establish": "established", "define": "defined",
    "ship": "shipped", "scope": "scoped", "model": "modeled", "map": "mapped", "host": "hosted",
}


def _gerund(base: str) -> str:
    irregular = {"run": "running", "plan": "planning", "set": "setting", "ship": "shipping", "map": "mapping",
                 "audit": "auditing", "model": "modeling"}
    if base in irregular:
        return irregular[base]
    if base.endswith("ie"):
        return base[:-2] + "ying"
    if base.endswith("e") and not base.endswith("ee"):
        return base[:-1] + "ing"
    return base + "ing"


GERUND_TO_PAST = {_gerund(b): p for b, p in VERBS.items()}
PAST_VERBS = set(VERBS.values()) | {
    "achieved", "accelerated", "advised", "architected", "authored", "boosted", "championed", "consolidated",
    "cut", "decreased", "diagnosed", "doubled", "earned", "eliminated", "engineered", "expanded", "founded",
    "generated", "grew", "identified", "improved", "increased", "initiated", "instituted", "introduced",
    "investigated", "modernized", "pioneered", "proposed", "published", "reduced", "redesigned", "refactored",
    "restructured", "revamped", "saved", "secured", "simplified", "spearheaded", "standardized", "streamlined",
    "tripled", "won", "partnered", "collaborated", "co-led", "co-founded", "served", "volunteered", "used",
    "quantified", "surveyed", "interviewed", "prioritized", "piloted", "mobilized", "translated", "won",
}

WEAK_OPENERS = [
    (r"^responsible for\b", "Responsibility phrasing — state what you did."),
    (r"^duties included\b", "Duty phrasing — state what you did."),
    (r"^tasked with\b", "Task phrasing — state what you did."),
    (r"^helped( to)?\b", "'Helped' hides your contribution — what part did you personally do?"),
    (r"^assisted( with| in)?\b", "'Assisted' hides your contribution — what part did you personally do?"),
    (r"^worked on\b", "'Worked on' is vague — what did you build, analyze, or decide?"),
    (r"^worked with\b", "'Worked with' is vague — what did you do together and what changed?"),
    (r"^involved in\b", "'Involved in' is vague — what was your role?"),
    (r"^participated in\b", "'Participated in' is vague — what did you contribute?"),
    (r"^contributed to\b", "'Contributed to' — what specifically did you contribute?"),
    (r"^in charge of\b", "State the action you took rather than the charge."),
    (r"^was\b|^were\b", "Starts with a passive/state verb — lead with an action verb."),
]

SAFE_REWRITES = [
    (r"\bin order to\b", "to", "filler"),
    (r"\bsuccessfully\s+", "", "filler"),
    (r"\butiliz(e|ed|es|ing)\b", None, "filler"),  # handled specially
    (r"\bvery\s+", "", "filler"),
    (r"\breally\s+", "", "filler"),
]

DEFAULT_AVOID_WORDS = [
    "synergy", "synergize", "go-getter", "hard-working", "hardworking", "team player", "detail-oriented",
    "results-driven", "results-oriented", "self-starter", "dynamic", "passionate", "think outside the box",
    "best of breed", "rockstar", "ninja", "guru", "thought leader", "proven track record", "various",
    "duties included", "responsible for", "a number of", "etc.",
]

COMPETENCY_CUES = {
    "analytical thinking": ["analyz", "diagnos", "root cause", "model", "evaluat", "investigat", "identif",
                            "assess", "quantif", "forecast", "hypothes", "measur", "benchmark", "audit", "research",
                            "troubleshoot", "structur", "compar", "tested", "experiment"],
    "communication": ["present", "wrote", "write", "document", "brief", "train", "taught", "teach", "publish",
                      "communicat", "report", "pitch", "explain", "facilitat", "workshop", "authored", "edited"],
    "leadership": ["led ", "lead ", "manag", "mentor", "supervis", "direct", "own", "head", "chair", "president",
                   "captain", "coach", "oversaw", "spearhead", "champion"],
    "teamwork": ["collaborat", "partner", "coordinat", "cross-functional", "cross functional", "with engineering",
                 "with design", "with product", "with sales", "team of", "co-", "together", "joint"],
    "initiative": ["initiat", "propos", "launch", "founded", "found ", "creat", "start", "pilot", "introduc",
                   "volunteer", "self-taught", "independently", "on my own", "pioneer", "establish", "built"],
}

RESPONSIBILITY_CUES = ["led", "lead ", "owned", "own ", "managed", "manage ", "mentored", "supervised", "coordinated",
                       "directed", "oversaw", "chaired", "headed", "president", "captain", "trained", "hired",
                       "team of", "direct reports", "point of contact", "accountable"]

METRIC_RE = re.compile(r"(\$\s?\d[\d,.]*\s?[kmb]?|\d[\d,.]*\s?%|\b\d[\d,.]*\s?(x|k|m|mm|bn)\b|\b\d[\d,]*(\.\d+)?\b)", re.I)


def numbers_in(text: str) -> set[str]:
    """Numeric tokens in text, normalized (commas removed). Years like 2021 are included."""
    out = set()
    for m in re.finditer(r"\d[\d,]*(\.\d+)?", text or ""):
        out.add(m.group(0).replace(",", "").rstrip("."))
    return out


_NUMBER_WORDS = r"\b(two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|dozen|dozens|hundred|hundreds|thousand|thousands|million|millions|half|double|doubled|tripled|triple)\b"


def has_metric(text: str) -> bool:
    t = text or ""
    # ignore bare years
    stripped = re.sub(r"\b(19|20)\d{2}\b", "", t)
    return bool(re.search(r"\d", stripped)) or bool(re.search(_NUMBER_WORDS, t, re.I))


def lower_first(s: str) -> str:
    return s[:1].lower() + s[1:] if s and not (len(s) > 1 and s[1].isupper()) else s


def upper_first(s: str) -> str:
    return s[:1].upper() + s[1:] if s else s
