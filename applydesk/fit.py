"""Job-fit assessment. Uses only *confirmed* profile facts and the user's preferences.

This is deliberately separate from the ATS assessment: fit answers "should I apply, and
what evidence do I have?", ATS answers "will the resume text parse and match keywords?".
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .db import DB, jload, now
from .profile import answer_bank, confirmed_facts, get_preferences
from .textutil import LEXICON, content_tokens, find_terms, months_between, norm

STRENGTH_VALUE = {"strong": 1.0, "partial": 0.5, "none": 0.0, "unknown": 0.5}
DEGREE_LEVELS = [("phd", r"ph\.?d|doctorate|doctoral"), ("master", r"master|m\.?s\.?\b|m\.?a\.?\b|mba|m\.?eng|msc"),
                 ("bachelor", r"bachelor|b\.?s\.?\b|b\.?a\.?\b|b\.?eng|bsc|undergraduate"), ("associate", r"associate'?s? degree")]
LEVEL_RANK = {"associate": 1, "bachelor": 2, "master": 3, "phd": 4}


@dataclass
class Feat:
    fact_id: int | None
    text: str
    where: str
    terms: set = field(default_factory=set)
    tokens: set = field(default_factory=set)
    experience_id: int | None = None


def build_features(db: DB) -> tuple[list[Feat], list[dict]]:
    facts = confirmed_facts(db)
    exps = db.all("SELECT * FROM experiences WHERE status = 'confirmed' ORDER BY position")
    feats = []
    for f in facts:
        where = "Skills" if f["category"] == "skill" else (
            ", ".join(x for x in (f.get("exp_title"), f.get("exp_org")) if x) or (f["category"] or "Profile").title())
        feats.append(Feat(f["id"], f["text"], where, set(find_terms(f["text"], strict=False)), content_tokens(f["text"]), f["experience_id"]))
    for e in exps:
        label = " ".join(x for x in (e["title"], e["org"]) if x)
        feats.append(Feat(None, label, f"{e['kind'].title()} title", set(find_terms(label, strict=False)), content_tokens(label), e["id"]))
    return feats, exps


def _merge_months(intervals: list[tuple]) -> int:
    """Total months covered by possibly overlapping (start, end) intervals."""
    spans = []
    from datetime import date
    today = date.today()
    for s, e in intervals:
        if not s or s[0] == "?":
            continue
        sv = s[0] * 12 + (s[1] or 1)
        ev = (today.year * 12 + today.month) if e is None else (e[0] * 12 + (e[1] or 12)) if e[0] != "?" else sv
        if ev >= sv:
            spans.append((sv, ev))
    spans.sort()
    total, cur = 0, None
    for s, e in spans:
        if cur and s <= cur[1] + 1:
            cur = (cur[0], max(cur[1], e))
        else:
            if cur:
                total += cur[1] - cur[0] + 1
            cur = (s, e)
    if cur:
        total += cur[1] - cur[0] + 1
    return total


def _degree_level(text: str) -> str | None:
    for lvl, pat in DEGREE_LEVELS:
        if re.search(pat, text or "", re.I):
            return lvl
    return None


def match_requirement(req: dict, feats: list[Feat], exps: list[dict]) -> dict:
    rterms = set(req["terms"])
    rtoks = content_tokens(req["text"])
    scored = []
    covered: set = set()
    best_tok = 0.0
    for f in feats:
        tc = rterms & f.terms
        tk = rtoks & f.tokens
        tok_cov = len(tk) / len(rtoks) if rtoks else 0.0
        best_tok = max(best_tok, tok_cov)
        s = (len(tc) / len(rterms) * 0.75 + tok_cov * 0.25) if rterms else tok_cov
        if s > 0:
            covered |= tc
            scored.append((s, f, tc))
    scored.sort(key=lambda x: -x[0])
    if rterms:
        coverage = len(covered) / len(rterms) * 0.8 + min(best_tok, 1.0) * 0.2
    else:
        coverage = best_tok
    strength = "strong" if coverage >= 0.7 else "partial" if coverage >= 0.3 else "none"
    note = ""
    questions = []

    if req.get("years"):
        need = req["years"]
        positions = [e for e in exps if e["kind"] == "position"]
        total = _merge_months([(jload(e["start_ym"]), jload(e["end_ym"])) for e in positions]) / 12
        relevant_ids = {f.experience_id for _, f, tc in scored if tc and f.experience_id}
        relevant = _merge_months([(jload(e["start_ym"]), jload(e["end_ym"])) for e in positions if e["id"] in relevant_ids]) / 12
        if rterms and relevant >= need:
            years_strength = "strong"
            note = f"~{relevant:.1f} yrs in roles with matching evidence (needs {need}+)."
        elif total >= need:
            years_strength = "partial" if rterms else "strong"
            note = f"~{total:.1f} yrs total experience; ~{relevant:.1f} yrs with direct evidence (needs {need}+)."
            if rterms:
                questions.append(f"The posting asks for {need}+ years in {', '.join(LEXICON.get(t, t) for t in sorted(rterms))}. "
                                 f"Your confirmed facts show about {relevant:.1f} years with direct evidence. Do other roles count?")
        else:
            years_strength = "none"
            note = f"~{total:.1f} yrs total confirmed experience (needs {need}+)."
        order = ["none", "partial", "strong"]
        strength = order[min(order.index(strength) if rterms else 2, order.index(years_strength))]

    if req.get("degree"):
        need_lvl = _degree_level(req["text"])
        edu = [e for e in exps if e["kind"] == "education"]
        best = None
        for e in edu:
            lvl = _degree_level(e["title"] or "")
            if lvl and (best is None or LEVEL_RANK[lvl] > LEVEL_RANK[best[0]]):
                best = (lvl, e)
        if best and need_lvl:
            field_ok = bool(rterms & set(find_terms(best[1]["title"] or "", strict=False))) or bool(
                (rtoks - {"bachelor", "master", "degree", "statistic"}) & content_tokens(best[1]["title"] or "")) or bool(
                re.search(r"related field|equivalent|or similar", req["text"], re.I))
            if LEVEL_RANK[best[0]] >= LEVEL_RANK[need_lvl]:
                strength = "strong" if field_ok else "partial"
                note = f"{best[1]['title']} — {best[1]['org']}"
                scored.insert(0, (1.0, Feat(None, f"{best[1]['title']}, {best[1]['org']}", "Education", experience_id=best[1]["id"]), set()))
            else:
                strength = "partial" if re.search(r"equivalent|or experience", req["text"], re.I) else "none"
                note = f"Highest confirmed degree: {best[1]['title']}."
        elif need_lvl and not best:
            strength = "partial" if re.search(r"equivalent|or experience", req["text"], re.I) else "none"
            note = "No confirmed degree in your profile."
            questions.append("The posting lists a degree requirement. Add and confirm your education entry if applicable.")

    missing = sorted(rterms - covered)
    if missing and strength != "strong":
        for t in missing:
            questions.append(f"The posting mentions {LEXICON.get(t, t)}. If you have verified experience with it, add it as a fact.")
    evidence = []
    seen = set()
    for s, f, tc in scored[:6]:
        key = (f.fact_id, f.text)
        if key in seen:
            continue
        seen.add(key)
        evidence.append({"fact_id": f.fact_id, "text": f.text, "where": f.where, "terms": sorted(tc), "score": round(s, 2)})
        if len(evidence) >= 3:
            break
    if strength == "none":
        evidence = [e for e in evidence if e["score"] >= 0.5][:1]
    return {"text": req["text"], "level": req["level"], "strength": strength, "coverage": round(coverage, 2),
            "evidence": evidence, "missing_terms": [LEXICON.get(t, t) for t in missing], "note": note, "questions": questions}


ELIG_TO_BANK = {"work_authorization": "work_authorization", "citizenship": "work_authorization", "sponsorship": "sponsorship",
                "clearance": "clearance", "onsite": "onsite", "relocation": "relocation", "travel": "travel",
                "background_check": "background_check", "drivers_license": "drivers_license", "age_18": "age_18",
                "location": None, "degree": None, "certification": None, "schedule": None}


def assess_eligibility(items: list[dict], bank: dict, prefs: dict, job: dict) -> tuple[list[dict], list[str], list[str]]:
    out, questions, blockers = [], [], []
    for it in items:
        key = it["key"]
        if key == "degree":
            continue
        bank_key = ELIG_TO_BANK.get(key)
        ans = bank.get(bank_key, {}) if bank_key else {}
        answer = (ans.get("answer") or "").strip() if ans.get("confirmed") else ""
        status, detail = "unresolved", ""
        if key == "location":
            locs = [l.lower() for l in prefs["locations"]]
            jl = (job.get("location") or "").lower()
            if locs and any(l.split(",")[0].strip() in jl or l.split(",")[0].strip() in it["text"].lower() for l in locs):
                status, detail = "met", "Matches a preferred location."
            else:
                status, detail = "unresolved", "Check whether you meet this location requirement."
        elif answer:
            yes = re.match(r"(?i)\s*(yes|y\b|true|i am|i do|i can|authori[sz]ed|willing)", answer)
            no = re.match(r"(?i)\s*(no|n\b|false|i am not|i do not|i can't|not)", answer)
            if key == "sponsorship":
                no_sponsor = re.search(r"(unable|not able|cannot|can't|will not|won't|no|not)\s+(to\s+)?(provide\s+)?sponsor", it["text"], re.I)
                if yes and no_sponsor:
                    status, detail = "conflict", "You need sponsorship; the posting says it cannot sponsor."
                    blockers.append(f"Sponsorship: {it['text']}")
                elif no:
                    status, detail = "met", "You do not need sponsorship."
                else:
                    status, detail = "review", "Review your answer against the posting."
            elif no:
                status, detail = "conflict", "Your saved answer appears to conflict with this requirement."
                blockers.append(f"{key.replace('_', ' ').title()}: {it['text']}")
            elif yes:
                status, detail = "met", "Covered by your saved answer."
            else:
                status, detail = "review", "Review your saved answer against the posting."
        elif key == "onsite" and prefs["remote_pref"] == "remote" and re.search(r"on-?site|in-?office|hybrid", it["text"], re.I):
            status, detail = "conflict", "You prefer remote-only; this posting requires on-site time."
        if status == "unresolved":
            questions.append(f"{key.replace('_', ' ').title()}: the posting says “{it['text']}”. "
                             + ("Add your answer under Profile → Screening answers." if bank_key else "Confirm whether you meet it."))
        out.append({"key": key, "text": it["text"], "status": status, "detail": detail, "answer": answer})
    return out, questions, blockers


def assess_preferences(job: dict, parsed: dict, prefs: dict) -> dict:
    res = {}
    title = job.get("title") or ""
    tt = content_tokens(title)
    if prefs["target_titles"]:
        best = 0.0
        for t in prefs["target_titles"]:
            tk = content_tokens(t)
            if tk:
                best = max(best, len(tk & tt) / len(tk))
        res["title"] = {"score": 1.0 if best >= 0.99 else 0.5 if best >= 0.5 else 0.0, "detail": f"Closest target-title overlap {best:.0%}"}
    else:
        res["title"] = {"score": None, "detail": "No target titles set"}
    if prefs["seniority"]:
        js = parsed.get("seniority") or []
        if not js:
            res["seniority"] = {"score": 0.5, "detail": "Seniority not stated in title"}
        else:
            ok = any(s in prefs["seniority"] for s in js)
            res["seniority"] = {"score": 1.0 if ok else 0.0, "detail": f"Title seniority: {', '.join(js)}"}
    else:
        res["seniority"] = {"score": None, "detail": "No seniority preference set"}
    remote = job.get("remote_type") or parsed.get("remote")
    loc_text = f"{job.get('location') or ''}".lower()
    locs = [l.lower() for l in prefs["locations"]]
    loc_match = any(l.split(",")[0].strip() and l.split(",")[0].strip() in loc_text for l in locs)
    rp = prefs["remote_pref"]
    if rp == "remote":
        score = 1.0 if remote == "remote" else 0.0
        detail = f"Posting is {remote or 'unspecified'}; you prefer remote"
        if remote is None:
            score = 0.5
    elif rp in ("hybrid", "onsite"):
        score = 1.0 if (loc_match or remote == "remote") else 0.0 if locs else 0.5
        detail = f"Posting location: {job.get('location') or 'unspecified'} ({remote or 'arrangement unspecified'})"
    else:
        score = 1.0 if (remote == "remote" or loc_match) else (0.5 if not locs else 0.25)
        detail = f"Posting location: {job.get('location') or 'unspecified'} ({remote or 'arrangement unspecified'})"
    res["location"] = {"score": score, "detail": detail}
    if prefs.get("min_salary") and parsed.get("salary_text"):
        nums = [int(n.replace(",", "")) * (1000 if k.lower() == "k" else 1)
                for n, k in re.findall(r"(\d[\d,]*)(?:\.\d+)?\s?([kK]?)", parsed["salary_text"]) if n.replace(",", "").isdigit()]
        nums = [n for n in nums if n > 1000]
        if nums:
            top = max(nums)
            res["salary"] = {"score": 1.0 if top >= prefs["min_salary"] else 0.0,
                             "detail": f"Posted {parsed['salary_text']} vs your minimum ${prefs['min_salary']:,}"}
    return res


def dealbreaker_hits(job: dict, prefs: dict) -> list[str]:
    hay = norm(" ".join([job.get("title") or "", job.get("company") or "", job.get("location") or "", job.get("description") or ""]))
    return [d for d in prefs["dealbreakers"] if norm(d).strip() and (" " + norm(d).strip() + " ") in hay]


def assess_fit(db: DB, job: dict) -> dict:
    parsed = jload(job["parsed"], {}) if isinstance(job.get("parsed"), str) else (job.get("parsed") or {})
    feats, exps = build_features(db)
    prefs = get_preferences(db)
    bank = answer_bank(db)

    reqs = [match_requirement(r, feats, exps) for r in parsed.get("essential", [])]
    preqs = [match_requirement(r, feats, exps) for r in parsed.get("preferred", [])]
    elig, elig_q, blockers = assess_eligibility(parsed.get("eligibility", []), bank, prefs, job)
    prefres = assess_preferences(job, parsed, prefs)
    hits = dealbreaker_hits(job, prefs)

    def mean(xs, default):
        return sum(xs) / len(xs) if xs else default

    E = mean([STRENGTH_VALUE[r["strength"]] for r in reqs], None)
    if E is None:
        resp = [match_requirement(r, feats, exps) for r in parsed.get("responsibilities", [])]
        E = mean([STRENGTH_VALUE[r["strength"]] for r in resp], 0.5)
    P = mean([STRENGTH_VALUE[r["strength"]] for r in preqs], E)
    known = [v["score"] for v in prefres.values() if v["score"] is not None]
    Pref = mean(known, 0.5)
    score = round(100 * (0.6 * E + 0.15 * P + 0.25 * Pref))

    strongest = sorted([r for r in reqs + preqs if r["strength"] == "strong" and r["evidence"]],
                       key=lambda r: (r["level"] != "essential", -r["coverage"]))[:5]
    gaps = [r for r in reqs if r["strength"] == "none"]
    partial = [r for r in reqs if r["strength"] == "partial"]
    questions = []
    for r in reqs + preqs:
        for q in r["questions"]:
            if q not in questions:
                questions.append(q)
    questions = elig_q + questions
    if not feats:
        questions.insert(0, "No confirmed facts yet — confirm facts in your profile to get a meaningful assessment.")
    label = "Strong fit" if score >= 75 else "Possible fit" if score >= 55 else "Weak fit"
    if hits or blockers:
        label = "Excluded" if hits else "Blocked"
    return {
        "score": score, "label": label, "essential_coverage": round(E, 2), "preferred_coverage": round(P, 2),
        "preference_score": round(Pref, 2), "requirements": reqs, "preferred": preqs, "strongest": strongest,
        "gaps": gaps, "partial": partial, "questions": questions, "eligibility": elig, "preferences": prefres,
        "dealbreakers": hits, "blockers": blockers, "facts_used": len([f for f in feats if f.fact_id]),
        "computed_at": now(),
    }


def rank_key(job: dict) -> tuple:
    fit = jload(job.get("fit"), {}) or {}
    excluded = bool(fit.get("dealbreakers") or fit.get("blockers"))
    return (excluded, -(job.get("fit_score") or 0))
