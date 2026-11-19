"""Screening answers and cover letters drafted only from the confirmed profile.

Sensitive topics (work authorization, sponsorship, salary, availability, relocation, legal
attestations, voluntary self-identification) are answered only from the user's saved answers,
never inferred. Legal attestations are never pre-filled: the user answers them per application.
"""
from __future__ import annotations

import re

from .db import DB, jdump, jload, now
from .fit import build_features, match_requirement
from .profile import answer_bank, confirmed_facts, get_profile
from .textutil import LEXICON, PAST_VERBS, content_tokens, lower_first, months_between

PLACEHOLDER_RE = re.compile(r"\[\[[^\]]*\]\]")

CATEGORIES = [
    ("legal_attestation", r"\b(certify|attest|acknowledge|i agree|i understand|true and (complete|correct)|signature|"
                          r"under penalty|consent to|authorize .* (to|background)|falsification)\b"),
    ("sponsorship", r"\b(sponsor|sponsorship|visa|h-?1b)\b"),
    ("work_authorization", r"\b(authori[sz]ed to work|work authori[sz]ation|eligible to work|legally (able|permitted|authorized)|right to work|citizen)\b"),
    ("salary_expectation", r"\b(salary|compensation|pay (expectation|range|requirement)|desired pay|expected pay|rate)\b"),
    ("availability", r"\b(start date|when can you start|available to start|availability|notice period|earliest start)\b"),
    ("relocation", r"\b(relocat)"),
    ("onsite", r"\b(on-?site|in (the )?office|hybrid|commute)\b"),
    ("travel", r"\btravel\b"),
    ("clearance", r"\bclearance\b"),
    ("drivers_license", r"\bdriver'?s licen[sc]e\b"),
    ("background_check", r"\b(background check|drug (test|screen))\b"),
    ("age_18", r"\b(18 years|at least 18|over 18|age)\b"),
    ("eeo_gender", r"\b(gender|sex)\b"),
    ("eeo_race", r"\b(race|ethnicity|hispanic|latino)\b"),
    ("eeo_veteran", r"\bveteran\b"),
    ("eeo_disability", r"\bdisabilit"),
    ("pronouns", r"\bpronoun"),
    ("how_heard", r"\b(how did you hear|where did you (hear|find|learn)|referr(al|ed))\b"),
    ("links", r"\b(linkedin|github|portfolio|website|url)\b"),
    ("contact", r"^(full )?name\b|\b(email address|phone number)\b"),
    ("location", r"\b(where are you (located|based)|current location|city|state of residence)\b"),
    ("years_experience", r"\bhow many years\b|\byears of experience\b"),
    ("motivation", r"\b(why (are you|do you|this|our|us)|interest(ed)? in|what (excites|attracts|draws)|why do you want)\b"),
    ("example", r"\b(describe|tell us about|give an example|share an example|walk us through|a time (when|you))\b"),
]
BANK_ONLY = {"sponsorship", "work_authorization", "salary_expectation", "availability", "relocation", "onsite", "travel",
             "clearance", "drivers_license", "background_check", "age_18", "eeo_gender", "eeo_race", "eeo_veteran",
             "eeo_disability", "pronouns", "how_heard"}
SENSITIVE_LABELS = {
    "work_authorization": "work authorization", "sponsorship": "sponsorship", "salary_expectation": "salary expectations",
    "availability": "availability", "legal_attestation": "legal attestation",
}


def classify(question: str) -> str:
    q = question.strip()
    for cat, pat in CATEGORIES:
        if re.search(pat, q, re.I):
            return cat
    return "other"


def draft_answer(db: DB, question: str, job: dict) -> dict:
    """Return {category, answer, status, note, sources}. status: pending | drafted."""
    cat = classify(question)
    bank = answer_bank(db)
    prof = get_profile(db)
    if cat == "legal_attestation":
        return {"category": cat, "answer": "", "status": "pending", "sources": [],
                "note": "Legal attestation — answer this yourself for this application. It is never pre-filled."}
    if cat in BANK_ONLY:
        row = bank.get(cat) or {}
        if row.get("confirmed") and (row.get("answer") or "").strip():
            return {"category": cat, "answer": row["answer"].strip(), "status": "drafted", "sources": [f"answer_bank:{cat}"],
                    "note": "From your saved screening answers. Check it applies to this employer and location."}
        return {"category": cat, "answer": "", "status": "pending", "sources": [],
                "note": f"No saved answer for {SENSITIVE_LABELS.get(cat, cat.replace('_', ' '))}. Answer it here, or save a reusable answer in Profile."}
    if cat == "links":
        links = prof.get("links_list") or []
        q = question.lower()
        pick = [l for l in links if any(k in l.lower() and k in q for k in ("linkedin", "github", "portfolio", "behance", "dribbble"))] or links
        if pick:
            return {"category": cat, "answer": pick[0], "status": "drafted", "sources": ["profile:links"], "note": "From your profile links."}
        return {"category": cat, "answer": "", "status": "pending", "sources": [], "note": "No matching link in your profile."}
    if cat == "contact":
        q = question.lower()
        val = prof.get("email") if "email" in q else prof.get("phone") if "phone" in q else prof.get("full_name")
        if val:
            return {"category": cat, "answer": val, "status": "drafted", "sources": ["profile:contact"], "note": "From your profile."}
        return {"category": cat, "answer": "", "status": "pending", "sources": [], "note": "Missing from your profile."}
    if cat == "location":
        if prof.get("location"):
            return {"category": cat, "answer": prof["location"], "status": "drafted", "sources": ["profile:location"], "note": "From your profile."}
        return {"category": cat, "answer": "", "status": "pending", "sources": [], "note": "Add your location in Profile."}
    if cat == "years_experience":
        return _years_answer(db, question)
    if cat == "motivation":
        return {"category": cat, "answer": "", "status": "pending", "sources": [],
                "note": "Needs your own reasons — the profile has no verified facts about why you want this role."}
    # example / other → best-matching confirmed facts
    feats, exps = build_features(db)
    req = {"text": question, "terms": [], "level": "question"}
    from .textutil import find_terms
    req["terms"] = list(find_terms(question, strict=True))
    m = match_requirement(req, feats, exps)
    ev = [e for e in m["evidence"] if e["fact_id"]]
    if cat == "example" and ev:
        f = ev[0]
        frow = db.one("SELECT f.text, e.title, e.org FROM facts f LEFT JOIN experiences e ON e.id = f.experience_id WHERE f.id = ?", f["fact_id"])
        where = f" as {frow['title']} at {frow['org']}" if frow and frow["title"] and frow["org"] else ""
        sentence = _first_person(frow["text"] if frow else f["text"])
        ans = f"{('In my role' + where + ', ') if where else ''}{sentence}."
        if len(ev) > 1:
            ans += f" Related: {_first_person(ev[1]['text'])}."
        ans += " [[ADD: the context, what you decided, and the result in your own words]]"
        return {"category": cat, "answer": ans, "status": "drafted", "sources": [f"fact:{e['fact_id']}" for e in ev[:2]],
                "note": "Drafted from confirmed facts; finish the bracketed part yourself."}
    if ev and m["coverage"] >= 0.5:
        return {"category": cat, "answer": _first_person(ev[0]["text"]) + ".", "status": "drafted",
                "sources": [f"fact:{ev[0]['fact_id']}"], "note": "Drafted from the closest confirmed fact — review carefully."}
    return {"category": cat, "answer": "", "status": "pending", "sources": [], "note": "No confirmed fact answers this. Answer it yourself."}


def _first_person(text: str) -> str:
    t = text.strip().rstrip(".")
    w = t.split(" ", 1)[0].lower() if t else ""
    if w in PAST_VERBS or (w.endswith("ed") and len(w) > 4):
        return "I " + lower_first(t)
    return t


def _years_answer(db: DB, question: str) -> dict:
    from .textutil import find_terms
    terms = set(find_terms(question, strict=False))
    exps = db.all("SELECT * FROM experiences WHERE status = 'confirmed' AND kind = 'position'")
    facts = confirmed_facts(db)
    rel_ids = set()
    for f in facts:
        if f["experience_id"] and terms & set(find_terms(f["text"], strict=False)):
            rel_ids.add(f["experience_id"])
    skill_listed = any(terms & set(find_terms(f["text"], strict=False)) for f in facts if f["category"] == "skill")
    if not terms:
        rel = exps
    else:
        rel = [e for e in exps if e["id"] in rel_ids]
    from .fit import _merge_months
    months = _merge_months([(jload(e["start_ym"]), jload(e["end_ym"])) for e in rel])
    if not rel:
        note = "No confirmed role shows this skill." + (" It's listed in your skills — state your years yourself." if skill_listed else "")
        return {"category": "years_experience", "answer": "", "status": "pending", "sources": [], "note": note}
    yrs = months / 12
    roles = ", ".join(f"{e['title']} at {e['org']}" for e in rel)
    return {"category": "years_experience", "answer": f"{int(yrs)}" if yrs >= 1 else "Less than 1", "status": "drafted",
            "sources": [f"experience:{e['id']}" for e in rel],
            "note": f"Computed from confirmed roles with direct evidence: {roles} (~{yrs:.1f} years). Round as you see fit."}


def add_questions(db: DB, app_id: int, questions: list[str]) -> int:
    app = db.one("SELECT * FROM applications WHERE id = ?", app_id)
    job = db.one("SELECT * FROM jobs WHERE id = ?", app["job_id"])
    existing = {q["question"].strip().lower() for q in db.all("SELECT question FROM screening_answers WHERE application_id = ?", app_id)}
    pos = db.val("SELECT COALESCE(MAX(position), 0) FROM screening_answers WHERE application_id = ?", app_id) or 0
    n = 0
    for q in questions:
        q = q.strip()
        if not q or q.lower() in existing:
            continue
        d = draft_answer(db, q, job)
        pos += 1
        db.run("INSERT INTO screening_answers (application_id, position, question, category, answer, status, note, include, sources, updated_at) "
               "VALUES (?,?,?,?,?,?,?,?,?,?)", app_id, pos, q, d["category"], d["answer"], d["status"], d["note"], 1, jdump(d["sources"]), now())
        existing.add(q.lower())
        n += 1
    return n


def default_questions(parsed: dict) -> list[str]:
    """Questions implied by the posting's eligibility requirements."""
    out = []
    keys = {e["key"] for e in parsed.get("eligibility", [])}
    if "work_authorization" in keys or "citizenship" in keys:
        out.append("Are you legally authorized to work in the country where this job is located?")
    if "sponsorship" in keys:
        out.append("Will you now or in the future require visa sponsorship?")
    if parsed.get("salary_text") or "salary" in " ".join(e["text"].lower() for e in parsed.get("eligibility", [])):
        out.append("What are your salary expectations?")
    if "relocation" in keys or "location" in keys:
        out.append("Are you willing to relocate or are you located within commuting distance?")
    if "onsite" in keys:
        out.append("Are you able to work on-site as described in the posting?")
    return out


def update_answer(db: DB, ans_id: int, answer: str, include: bool) -> None:
    answer = (answer or "").strip()
    status = "confirmed" if answer and not PLACEHOLDER_RE.search(answer) else ("drafted" if answer else "pending")
    db.run("UPDATE screening_answers SET answer = ?, include = ?, status = ?, updated_at = ? WHERE id = ?",
           answer, 1 if include else 0, status, now(), ans_id)


def answers_for(db: DB, app_id: int) -> list[dict]:
    rows = db.all("SELECT * FROM screening_answers WHERE application_id = ? ORDER BY position", app_id)
    for r in rows:
        r["sources"] = jload(r["sources"], [])
        r["has_placeholder"] = bool(PLACEHOLDER_RE.search(r["answer"] or ""))
    return rows


# ---------------------------------------------------------------------------
# Cover letter
# ---------------------------------------------------------------------------

def draft_cover_letter(db: DB, app_id: int, fit: dict) -> str:
    app = db.one("SELECT * FROM applications WHERE id = ?", app_id)
    job = db.one("SELECT * FROM jobs WHERE id = ?", app["job_id"])
    prof = get_profile(db)
    name = prof.get("full_name") or "[[ADD: your name]]"
    ev = []
    seen = set()
    for r in fit.get("strongest", []) or []:
        for e in r["evidence"]:
            if e["fact_id"] and e["fact_id"] not in seen:
                seen.add(e["fact_id"])
                row = db.one("SELECT f.text, f.status, e.title, e.org FROM facts f LEFT JOIN experiences e ON e.id = f.experience_id WHERE f.id = ?", e["fact_id"])
                if row and row["status"] == "confirmed" and row["title"]:
                    ev.append((r["text"], row))
                break
    paras = [f"Dear {job['company']} hiring team,",
             f"I'm applying for the {job['title']} role at {job['company']}. "
             f"[[ADD: one or two sentences, in your own words, on why this role and {job['company']} interest you]]"]
    if ev:
        req, row = ev[0]
        p = f"In my role as {row['title']} at {row['org']}, {_first_person(row['text'])}."
        if len(ev) > 1:
            req2, row2 = ev[1]
            if row2["org"] == row["org"]:
                sec = _first_person(row2["text"])
                p += " I also " + sec[2:] + "." if sec.startswith("I ") else " " + sec + "."
            else:
                p += f" Before that, as {row2['title']} at {row2['org']}, {_first_person(row2['text'])}."
        paras.append(p)
    if len(ev) > 2:
        req3, row3 = ev[2]
        paras.append(f"Your posting also asks for {lower_first(req3.rstrip('.'))}. As {row3['title']} at {row3['org']}, {_first_person(row3['text'])}.")
    from .textutil import find_terms
    parsed = jload(job["parsed"], {}) or {}
    have = set()
    for f in confirmed_facts(db):
        have |= set(find_terms(f["text"], strict=False))
    surface = parsed.get("terms", {})
    # Only name skills the posting asks for AND your confirmed facts show.
    terms = [surface.get(t, LEXICON.get(t, t)) for t in parsed.get("essential_terms", []) if t in have
             and t not in ("communication", "leadership", "collaboration", "analytical", "problem solving")][:3]
    close = "I'd welcome the chance to discuss how my experience"
    close += f" with {', '.join(terms[:-1]) + (' and ' if len(terms) > 1 else '') + terms[-1]}" if terms else ""
    close += f" could support your team. Thank you for your consideration."
    paras.append(close)
    paras.append(f"Sincerely,\n{name}")
    return "\n\n".join(paras)


def current_cover_letter(db: DB, app_id: int) -> dict | None:
    return db.one("SELECT * FROM cover_letters WHERE application_id = ? ORDER BY version DESC LIMIT 1", app_id)


def save_cover_letter(db: DB, app_id: int, text: str, origin: str) -> int:
    n = (db.val("SELECT MAX(version) FROM cover_letters WHERE application_id = ?", app_id) or 0) + 1
    return db.run("INSERT INTO cover_letters (application_id, version, text, origin, created_at) VALUES (?,?,?,?,?)",
                  app_id, n, text.replace("\r\n", "\n").strip(), origin, now())


def cover_letter_numbers_check(db: DB, text: str) -> list[str]:
    """Numbers in the letter that don't appear in any confirmed fact."""
    from .textutil import numbers_in
    have = set()
    for f in confirmed_facts(db):
        have |= numbers_in(f["text"])
    return sorted(n for n in numbers_in(text) if n not in have)
