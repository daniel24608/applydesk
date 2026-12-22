"""Job description analysis: essential vs preferred qualifications, eligibility and location
requirements, responsibilities, and employer terminology."""
from __future__ import annotations

import re

from .textutil import LEXICON, clean, content_tokens, find_terms, norm

HEADING_CATS = [
    ("preferred", ["preferred", "nice to have", "nice-to-have", "bonus", "pluses", "a plus", "desired", "ideal candidate",
                   "would be great", "extra credit", "good to have", "additional qualifications", "preferred qualifications",
                   "preferred skills", "it's a plus", "bonus points", "even better", "competitive edge",
                   "set you apart", "stand out"]),
    ("essential", ["requirements", "required", "qualifications", "minimum qualifications", "basic qualifications",
                   "what you'll need", "what you will need", "what you bring", "who you are", "you have", "you will have",
                   "must have", "must-have", "skills and experience", "about you", "what we're looking for",
                   "what we are looking for", "required skills", "your background", "experience", "skills",
                   "what you need", "you should have", "key qualifications", "competencies", "qualification",
                   "what we look for", "looking for", "what it takes"]),
    ("responsibilities", ["responsibilities", "what you'll do", "what you will do", "the role", "duties", "day to day",
                          "day-to-day", "in this role", "your impact", "key responsibilities", "job duties",
                          "what you'll be doing", "the opportunity", "role overview", "your role", "about the role",
                          "position summary", "job summary", "overview"]),
    ("benefits", ["benefits", "perks", "what we offer", "compensation", "why join", "why you'll love", "pay", "salary"]),
    ("about", ["about us", "about the company", "who we are", "our company", "our mission", "company overview", "about"]),
    ("eeo", ["equal opportunity", "eeo", "diversity", "accommodation"]),
]

ELIGIBILITY_PATTERNS = [
    ("work_authorization", r"(authori[sz]ed to work|work authori[sz]ation|eligible to work|right to work|legally (able|permitted) to work)"),
    ("sponsorship", r"(sponsor(ship)?|visa|h-?1b|unable to sponsor|not able to sponsor|will not sponsor)"),
    ("citizenship", r"(u\.?s\.? citizen(ship)?|citizenship (is )?required|must be a citizen)"),
    ("clearance", r"(security clearance|secret clearance|ts/sci|top secret|clearance required|obtain (a )?clearance)"),
    ("onsite", r"(on-?site|in-?office|in the office|hybrid|\d\s*(days?|x) (per|a|each) week (in|on))"),
    ("location", r"(must (be )?(located|based|reside|live)|within commuting distance|relocat|time ?zone|located in)"),
    ("relocation", r"(relocat(e|ion))"),
    ("travel", r"(travel (up to|required|\d)|\d+\s?% travel|willing(ness)? to travel)"),
    ("background_check", r"(background check|drug (test|screen)|fingerprint)"),
    ("drivers_license", r"(driver'?s licen[sc]e|valid licen[sc]e|reliable transportation)"),
    ("age_18", r"(at least 18|18 years of age|over 18)"),
    ("degree", r"(bachelor|master'?s|ph\.?d|degree in|b\.?s\.? in|b\.?a\.? in|m\.?s\.? in|mba)"),
    ("certification", r"(certification required|must (hold|have) (a |an )?(active )?(certification|license)|licensed (as|in))"),
    ("schedule", r"(nights?|weekends?|shift work|on-?call|overtime)"),
]

YEARS_RE = re.compile(r"(\d{1,2})\s*(\+|-\s*\d{1,2})?\s*(\+)?\s*(years?|yrs?)", re.I)
SALARY_RE = re.compile(r"\$\s?\d[\d,]*(\.\d+)?\s?[kK]?(\s?(-|–|to)\s?\$?\s?\d[\d,]*(\.\d+)?\s?[kK]?)?(\s?(per|/)\s?(year|yr|hour|hr|annum))?")
SENIORITY_WORDS = ["intern", "junior", "entry", "associate", "mid", "senior", "staff", "principal", "lead", "manager",
                   "director", "head", "vp", "vice president", "chief"]
COVER_LETTER_RE = re.compile(r"cover letter", re.I)
COVER_REQUIRED_RE = re.compile(r"(include|attach|submit|required|must (include|provide|submit)|please (send|provide)).{0,30}cover letter|cover letter.{0,20}(required|is a must)", re.I)

_BULLET = re.compile(r"^\s*([•●▪■◦‣∙·*►▸➢✓]|[-–—](?=\s)|\d{1,2}[.)](?=\s))\s*")


def _heading_cat(line: str) -> str | None:
    if line.rstrip().endswith(":"):  # "Is this you? You should possess the following qualifications:"
        line = re.split(r"(?<=[.!?])\s+", line.strip())[-1]
    t = norm(line.rstrip(":")).strip()
    if not t or len(t) > 60:
        return None
    words = t.split()
    if len(words) > 8:
        return None
    for cat, keys in HEADING_CATS:
        for k in keys:
            kn = norm(k).strip()
            if t == kn or t.startswith(kn + " ") or t.endswith(" " + kn) or (kn in t and len(words) <= 5):
                return cat
    return None


def _looks_like_heading(raw: str) -> bool:
    s = raw.strip()
    if not s or _BULLET.match(s):
        return False
    return (s.endswith(":") and len(s) < 120) or (len(s) < 55 and not s.endswith(".") and len(s.split()) <= 8)


def _split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z])|;\s+", text)
    return [clean(p) for p in parts if len(clean(p)) > 3]


def parse_jd(text: str, title: str = "") -> dict:
    """Return a structured analysis of a job description."""
    text = text or ""
    lines = [l.rstrip() for l in text.splitlines()]
    blocks: dict[str, list[str]] = {"essential": [], "preferred": [], "responsibilities": [], "other": []}
    cat = None
    has_headings = False
    bullets_in_cat = False
    for raw in lines:
        s = clean(raw)
        if not s:
            continue
        hc = _heading_cat(s) if _looks_like_heading(s) else None
        if hc:
            cat = hc
            bullets_in_cat = False
            has_headings = has_headings or hc in ("essential", "preferred", "responsibilities")
            # "Requirements: Python, SQL" style inline content
            if ":" in s and len(s.split(":", 1)[1].strip()) > 3:
                rest = s.split(":", 1)[1].strip()
                blocks.setdefault(cat, []).append(rest)
            continue
        is_bullet = bool(_BULLET.match(s))
        if cat in ("essential", "preferred", "responsibilities") and bullets_in_cat and not is_bullet and len(s) > 40:
            cat = None  # a prose paragraph after a bullet list ends that list
        bullets_in_cat = bullets_in_cat or is_bullet
        item = _BULLET.sub("", s)
        if cat in ("essential", "preferred", "responsibilities"):
            for sent in (_split_sentences(item) if len(item) > 160 else [item]):
                blocks[cat].append(sent)
        else:
            blocks["other"].extend(_split_sentences(item))

    essential, preferred = [], []
    pref_cue = re.compile(r"\b(preferred|nice to have|a plus|is a plus|bonus|ideally|desired|desirable|would be great|helpful)\b", re.I)
    req_cue = re.compile(r"\b(required|must|need|minimum|at least|\d+\+? years|proficien|experience (with|in)|degree|expert|strong|advanced)\b", re.I)
    for item in blocks["essential"]:
        (preferred if pref_cue.search(item) else essential).append(item)
    preferred.extend(blocks["preferred"])
    if not has_headings:
        for item in blocks["other"]:
            if pref_cue.search(item):
                preferred.append(item)
            elif req_cue.search(item):
                essential.append(item)

    full = clean(text)
    eligibility = []
    sentences = [x for l in lines if l.strip() for x in _split_sentences(clean(l))]
    for sent in sentences:
        for key, pat in ELIGIBILITY_PATTERNS:
            if re.search(pat, sent, re.I) and len(sent) < 300:
                if key == "degree" and sent not in essential + preferred:
                    continue
                if not any(e["key"] == key and e["text"] == sent for e in eligibility):
                    eligibility.append({"key": key, "text": sent})
    # de-dup by key keeping the shortest sentence
    by_key: dict[str, dict] = {}
    for e in eligibility:
        if e["key"] not in by_key or len(e["text"]) < len(by_key[e["key"]]["text"]):
            by_key[e["key"]] = e
    eligibility = list(by_key.values())

    def req_obj(t: str, level: str) -> dict:
        terms = find_terms(t, strict=True)
        yrs = YEARS_RE.search(t)
        return {
            "text": t, "level": level,
            "terms": sorted(terms.keys()), "surface": terms,
            "years": int(yrs.group(1)) if yrs and int(yrs.group(1)) < 30 else None,
            "degree": bool(re.search(ELIGIBILITY_PATTERNS[11][1], t, re.I)),
        }

    ess = [req_obj(t, "essential") for t in _dedupe(essential)]
    pre = [req_obj(t, "preferred") for t in _dedupe(preferred) if t not in essential]
    resp = [req_obj(t, "responsibility") for t in _dedupe(blocks["responsibilities"])]

    all_terms: dict[str, str] = {}
    for r in ess + pre + resp:
        for c, sf in r["surface"].items():
            all_terms.setdefault(c, sf)
    whole_terms = find_terms(full, strict=True)
    for c, sf in whole_terms.items():
        all_terms.setdefault(c, sf)

    remote = None
    lower = full.lower()
    if re.search(r"\bfully remote\b|\bremote\b(?!-?\s*(not|isn't))", lower) and not re.search(r"not (a )?remote|no remote", lower):
        remote = "remote"
    if re.search(r"\bhybrid\b", lower):
        remote = "hybrid"
    if re.search(r"\bon-?site\b|\bin-?office\b|\bin person\b", lower) and remote is None:
        remote = "onsite"

    sal = SALARY_RE.search(full)
    seniority = [w for w in SENIORITY_WORDS if re.search(rf"\b{w}\b", (title or "").lower())]
    return {
        "essential": ess, "preferred": pre, "responsibilities": resp, "eligibility": eligibility,
        "terms": all_terms, "essential_terms": sorted({t for r in ess for t in r["terms"]}),
        "preferred_terms": sorted({t for r in pre for t in r["terms"]} - {t for r in ess for t in r["terms"]}),
        "remote": remote, "salary_text": sal.group(0).strip() if sal and re.search(r"\d{2}", sal.group(0)) else None,
        "seniority": seniority,
        "cover_letter_mentioned": bool(COVER_LETTER_RE.search(full)),
        "cover_letter_required": bool(COVER_REQUIRED_RE.search(full)),
        "headings_found": has_headings,
    }


def _dedupe(items: list[str]) -> list[str]:
    seen, out = set(), []
    for i in items:
        k = norm(i)
        if k not in seen and len(i) > 2:
            seen.add(k)
            out.append(i)
    return out


def guess_title_company(text: str) -> tuple[str, str, str]:
    """Best-effort extraction of title / company / location from the first lines of a pasted posting."""
    lines = [clean(l) for l in (text or "").splitlines() if clean(l)][:6]
    title = company = location = ""
    if lines:
        first = lines[0]
        m = re.match(r"(.+?)\s+(?:—|–|-|at|@|\|)\s+(.+)", first)
        if m:
            title, company = m.group(1).strip(), re.sub(r"\s*\(.*?\)\s*$", "", m.group(2)).strip()
        else:
            title = first
    for l in lines:
        m = re.match(r"(?i)location\s*[:\-]\s*(.+)", l)
        if m:
            location = m.group(1).strip()
            break
    return title[:120], company[:120], location[:120]


def term_display(canon: str, surface: dict | None = None) -> str:
    if surface and canon in surface:
        return surface[canon]
    return LEXICON.get(canon, canon)


def tokens_of(text: str) -> set[str]:
    return content_tokens(text)
