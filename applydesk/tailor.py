"""Build a tailored resume version for an application from the master structure and
confirmed facts only. The master resume and facts are never modified here."""
from __future__ import annotations

import re

from .db import DB, jdump, jload, now
from .fit import build_features, match_requirement  # noqa: F401  (match used for relevance)
from .profile import active_fact, current_master, get_preferences, get_profile
from .resume_parser import standard_heading
from .rubric import (check_bullet, competencies_of, is_responsibility, repeated_openers, safe_rewrite,
                     unverified_numbers)
from .textutil import LEXICON, VARIANT_TO_CANON, content_tokens, find_terms, fmt_date, norm

ENTRY_SECTIONS = {"experience", "projects", "leadership", "education"}

BROAD_CANONS = {
    "leadership", "collaboration", "analytical", "data analysis", "communication", "problem solving", "public speaking",
    "rest api", "cloud", "testing", "reporting", "kpis", "operations", "training", "research", "data visualization",
    "data pipelines", "statistics", "git", "excel", "agile", "adobe creative suite", "mobile development",
    "web development", "cybersecurity", "sales", "recruiting", "stakeholder management", "time management",
    "people management", "mentoring", "supply chain", "inventory management", "procurement", "a/b testing",
    "forecasting", "docker", "system design", "networking", "event planning", "budgeting", "auditing", "user research",
    "wireframing", "customer service", "market research", "strategy", "roadmap", "project management",
    "process improvement", "lead generation", "negotiation", "requirements gathering", "data modeling", "ci/cd",
    "attention to detail", "cross-functional", "human resources", "compliance", "risk management", "lean",
    "digital marketing", "content marketing", "social media", "email marketing", "brand management",
    "account management", "customer success", "healthcare", "cad", "technical writing", "training", "onboarding",
    "product management", "machine learning", "artificial intelligence", "large language models", "financial modeling",
    "data warehousing", "data engineering", "deep learning", "accounting", "bash", "linux", "spring", "rails", "sap",
}


class TailorError(Exception):
    pass


# ---------------------------------------------------------------------------
# Content helpers
# ---------------------------------------------------------------------------

from .pagefit import fit_to_pages, master_page_target, undo_fit  # noqa: E402
from .render import bullet_on, entry_on  # noqa: E402  (render does not import tailor)


def iter_bullets(content: dict):
    for si, s in enumerate(content.get("sections", [])):
        for ei, e in enumerate(s.get("entries", []) or []):
            for bi, b in enumerate(e.get("bullets", [])):
                yield si, ei, bi, s, e, b


def entry_dates(e: dict) -> str:
    s, en = e.get("start_date") or "", e.get("end_date") or ""
    if s and en:
        return f"{s} – {en}"
    return s or en


def date_text(exp: dict) -> tuple[str, str]:
    s = jload(exp.get("start_ym"))
    e = jload(exp.get("end_ym"))
    if not s or s[0] == "?":
        return exp.get("start_date") or "", exp.get("end_date") or ""
    start = fmt_date(tuple(s))
    end_raw = (exp.get("end_date") or "").strip().lower()
    if e is None:
        end = "Present" if end_raw in ("present", "current", "now", "ongoing", "today") else ""
    else:
        end = "" if tuple(e) == tuple(s) else fmt_date(tuple(e))
    return start, end


def content_text(content: dict) -> str:
    from .render import resume_lines
    return "\n".join(resume_lines(content))


# ---------------------------------------------------------------------------
# Terminology
# ---------------------------------------------------------------------------

def apply_terminology(text: str, jd_surface: dict, equivalences: list[dict]) -> tuple[str, list[dict]]:
    """Swap a term for the employer's wording only when both refer to the same thing:
    lexicon synonyms (e.g. 'Postgres' → 'PostgreSQL') or equivalences the user confirmed."""
    changes = []
    t = text
    for eq in equivalences:
        mine, theirs = eq["my_term"], eq["employer_term"]
        if not mine or not theirs:
            continue
        pat = re.compile(r"(?<![A-Za-z0-9])" + re.escape(mine) + r"(?![A-Za-z0-9])", re.I)
        if pat.search(t) and theirs.lower() not in t.lower():
            new = pat.sub(theirs, t, count=1)
            changes.append({"type": "terminology", "before": t, "after": new,
                            "reason": f"Your confirmed equivalence: '{mine}' = employer's '{theirs}'."})
            t = new
    mine_terms = find_terms(t, strict=False)
    for canon, surface in mine_terms.items():
        theirs = jd_surface.get(canon)
        if not theirs or norm(theirs) == norm(surface):
            continue
        # Only swap true synonyms/abbreviations (Postgres → PostgreSQL, JS → JavaScript). Skip lexicon groups
        # whose variants are broader, narrower or just related (e.g. 'analyzed' vs 'analytics').
        if canon in BROAD_CANONS:
            continue
        if len(theirs) > 40:
            continue
        pat = re.compile(r"(?<![A-Za-z0-9])" + re.escape(surface) + r"(?![A-Za-z0-9])")
        if not pat.search(t):
            continue
        new = pat.sub(theirs, t, count=1)
        changes.append({"type": "terminology", "before": t, "after": new,
                        "reason": f"Employer says '{theirs}'; '{surface}' is the same thing."})
        t = new
    return t, changes


# ---------------------------------------------------------------------------
# Relevance
# ---------------------------------------------------------------------------

def requirement_index(parsed: dict) -> list[tuple[float, set, set]]:
    idx = []
    for level, w in (("essential", 3.0), ("preferred", 1.5), ("responsibilities", 1.0)):
        for r in parsed.get(level, []):
            idx.append((w, set(r["terms"]), content_tokens(r["text"])))
    return idx


def relevance(text: str, idx) -> float:
    terms = set(find_terms(text, strict=False))
    toks = content_tokens(text)
    score = 0.0
    for w, rterms, rtoks in idx:
        tc = len(rterms & terms) / len(rterms) if rterms else 0
        tk = len(rtoks & toks) / len(rtoks) if rtoks else 0
        score += w * (0.75 * tc + 0.25 * tk if rterms else tk)
    return round(score, 3)


# ---------------------------------------------------------------------------
# Tailor
# ---------------------------------------------------------------------------

def build_contact(db: DB, master: dict) -> dict:
    p = get_profile(db)
    mc = master["structure"].get("contact", {}) if master else {}
    return {"name": p.get("full_name") or mc.get("name", ""), "email": p.get("email") or mc.get("email", ""),
            "phone": p.get("phone") or mc.get("phone", ""), "location": p.get("location") or mc.get("location", ""),
            "links": p.get("links_list") or mc.get("links", [])}


def tailor(db: DB, app_id: int, max_bullets: int = 6, origin: str = "generated", fit_pages: bool = True, cfg=None) -> int:
    master = current_master(db)
    if master and (master.get("structure") or {}).get("tex"):
        from .textailor import build_version  # LaTeX master: tailor in its own template, fitted to the page target
        return build_version(db, cfg, app_id, origin=origin)
    app = db.one("SELECT * FROM applications WHERE id = ?", app_id)
    job = db.one("SELECT * FROM jobs WHERE id = ?", app["job_id"])
    parsed = jload(job["parsed"], {})
    master = current_master(db)
    if not master:
        raise TailorError("Upload a master resume first.")
    prefs = get_preferences(db)
    equivalences = db.all("SELECT * FROM term_equivalences")
    jd_surface = parsed.get("terms", {})
    idx = requirement_index(parsed)
    changes: list[dict] = []
    content = {"contact": build_contact(db, master), "sections": [], "job_id": job["id"],
               "master_resume_id": master["id"], "generated_at": now()}
    used_fact_ids: set[int] = set()
    excluded_unconfirmed = 0

    exps = {e["id"]: e for e in db.all("SELECT * FROM experiences")}
    for sec in master["structure"].get("sections", []):
        kind = sec["kind"]
        std = standard_heading(kind, sec["heading"])
        heading = sec["heading"]
        if kind != "other" and heading != std:
            changes.append({"type": "heading", "before": heading, "after": std, "reason": "Standard section heading for ATS parsing."})
            heading = std
        out = {"heading": heading, "orig_heading": sec["heading"], "kind": kind}
        if kind in ENTRY_SECTIONS:
            out["entries"] = []
            for item in sec["items"]:
                exp = exps.get(item.get("experience_id"))
                if exp and exp["status"] in ("rejected", "retired"):
                    continue  # removed from the profile on purpose
                if not exp or exp["status"] != "confirmed":
                    excluded_unconfirmed += 1
                    changes.append({"type": "excluded_unconfirmed", "before": (exp or {}).get("header_raw", "entry"), "after": "",
                                    "reason": "Entry details not confirmed in your profile — confirm to include."})
                    continue
                cands = []
                for fid in item.get("fact_ids", []):
                    f = active_fact(db, fid)
                    if f and f["status"] in ("rejected", "retired"):
                        continue
                    if not f or f["status"] != "confirmed":
                        excluded_unconfirmed += 1
                        changes.append({"type": "excluded_unconfirmed", "before": (f or {}).get("text", ""), "after": "",
                                        "reason": "Fact not confirmed in your profile — confirm it to include.", "fact_ids": [fid]})
                        continue
                    cands.append((f, fid, False))
                linked = {c[0]["id"] for c in cands} | set(item.get("fact_ids", []))
                extras = db.all(
                    "SELECT * FROM facts f WHERE experience_id = ? AND status = 'confirmed' AND category NOT IN ('skill','summary') "
                    "AND NOT EXISTS (SELECT 1 FROM facts g WHERE g.supersedes_id = f.id AND g.status = 'confirmed') ORDER BY id", exp["id"])
                for f in extras:
                    if f["id"] in linked or (f["supersedes_id"] and f["supersedes_id"] in linked):
                        continue
                    cands.append((f, f["id"], True))
                scored = []
                for pos, (f, orig_id, added) in enumerate(cands):
                    rel = round(relevance(f["text"], idx) + (0.3 if is_responsibility(f["text"]) else 0), 2)
                    scored.append((rel, pos, f, orig_id, added))
                ordered = sorted(scored, key=lambda x: (-x[0], x[1])) if kind != "education" else scored
                if [x[1] for x in ordered] != [x[1] for x in scored] and len(ordered) > 1:
                    changes.append({"type": "reorder", "where": exp["title"] + " — " + (exp["org"] or ""), "before": "", "after": "",
                                    "reason": "Bullets reordered so evidence for the role's requirements comes first."})
                start, end = date_text(exp)
                if exp.get("header_raw") and start and start not in (exp.get("header_raw") or ""):
                    changes.append({"type": "date_format", "where": exp["title"] + " — " + (exp["org"] or ""), "before": exp["header_raw"], "after": f"{start} – {end}".strip(" –"),
                                    "reason": "Consistent 'Mon YYYY – Mon YYYY' date format."})
                entry = {"experience_id": exp["id"], "kind": exp["kind"], "title": exp["title"], "org": exp["org"],
                         "location": exp["location"], "start_date": start, "end_date": end, "bullets": []}
                for n, (rel, pos, f, orig_id, added) in enumerate(ordered):
                    text, ch = safe_rewrite(f["text"])
                    for c in ch:
                        c["fact_ids"] = [f["id"]]
                    text, ch2 = apply_terminology(text, jd_surface, equivalences)
                    for c in ch2:
                        c["fact_ids"] = [f["id"]]
                    changes.extend(ch + ch2)
                    include = n < max_bullets
                    if not include:
                        changes.append({"type": "trimmed", "before": text, "after": "", "fact_ids": [f["id"]],
                                        "reason": f"Kept the {max_bullets} most relevant bullets for this entry; re-include it in the editor if you want it."})
                    if added:
                        changes.append({"type": "added_profile_fact", "before": "", "after": text, "fact_ids": [f["id"]],
                                        "reason": "Confirmed profile fact not in your master resume, relevant to this role."})
                        include = include and rel > 0
                    used_fact_ids.add(f["id"])
                    entry["bullets"].append({
                        "text": text, "fact_ids": [f["id"]], "master_fact_id": orig_id, "orig_text": f["text"],
                        "include": include, "relevance": rel, "added": added, "edited": False,
                        "notes": check_bullet(text, prefs["avoid_words"], kind),
                        "competencies": competencies_of(text), "responsibility": is_responsibility(text),
                    })
                rep = repeated_openers([b["text"] for b in entry["bullets"] if b["include"]])
                if rep:
                    entry["notes"] = [{"code": "repeated_verb", "severity": "warn",
                                       "message": "Repeated opening verb(s): " + ", ".join(rep) + ". Vary them if accurate."}]
                out["entries"].append(entry)
        elif kind == "skills":
            out["skills"] = []
            all_master_skill_ids = set()
            for item in sec["items"]:
                items = []
                for fid in item.get("fact_ids", []):
                    all_master_skill_ids.add(fid)
                    f = active_fact(db, fid)
                    if f and f["status"] in ("rejected", "retired"):
                        continue
                    if not f or f["status"] != "confirmed":
                        excluded_unconfirmed += 1
                        changes.append({"type": "excluded_unconfirmed", "before": (f or {}).get("text", ""), "after": "",
                                        "reason": "Skill not confirmed in your profile.", "fact_ids": [fid]})
                        continue
                    name, ch = apply_terminology(f["text"], jd_surface, equivalences)
                    for c in ch:
                        c["fact_ids"] = [f["id"]]
                    changes.extend(ch)
                    matched = bool(set(find_terms(name, strict=False)) & set(jd_surface))
                    items.append({"text": name, "fact_ids": [f["id"]], "matched": matched})
                    used_fact_ids.add(f["id"])
                ordered = sorted(items, key=lambda x: not x["matched"])
                if [i["text"] for i in ordered] != [i["text"] for i in items]:
                    changes.append({"type": "skills_reorder", "before": ", ".join(i["text"] for i in items),
                                    "after": ", ".join(i["text"] for i in ordered), "reason": "Skills the posting asks for are listed first."})
                if ordered:
                    out["skills"].append({"label": item.get("label") or "", "items": ordered})
            extra = db.all("SELECT * FROM facts WHERE category = 'skill' AND status = 'confirmed' AND source != 'resume_import'")
            extra = [f for f in extra if f["id"] not in all_master_skill_ids and f["id"] not in used_fact_ids]
            if extra:
                rel = [f for f in extra if set(find_terms(f["text"], strict=False)) & set(jd_surface)]
                if rel:
                    grp = {"label": "Additional" if out["skills"] and out["skills"][0]["label"] else "", "items": []}
                    for f in rel:
                        grp["items"].append({"text": f["text"], "fact_ids": [f["id"]], "matched": True})
                        changes.append({"type": "added_profile_fact", "before": "", "after": f["text"], "fact_ids": [f["id"]],
                                        "reason": "Confirmed skill from your profile that the posting asks for."})
                    out["skills"].append(grp)
        elif kind == "summary":
            for item in sec["items"]:
                for fid in item.get("fact_ids", []):
                    f = active_fact(db, fid)
                    if f and f["status"] in ("rejected", "retired"):
                        continue
                    if f and f["status"] == "confirmed":
                        text, ch = apply_terminology(f["text"], jd_surface, equivalences)
                        for c in ch:
                            c["fact_ids"] = [f["id"]]
                        changes.extend(ch)
                        out["text"] = {"text": text, "fact_ids": [f["id"]], "orig_text": f["text"]}
                    else:
                        excluded_unconfirmed += 1
                        changes.append({"type": "excluded_unconfirmed", "before": (f or {}).get("text", ""), "after": "",
                                        "reason": "Summary not confirmed in your profile.", "fact_ids": [fid]})
        else:
            out["lines"] = []
            for item in sec["items"]:
                for fid in item.get("fact_ids", []):
                    f = active_fact(db, fid)
                    if f and f["status"] in ("rejected", "retired"):
                        continue
                    if f and f["status"] == "confirmed":
                        out["lines"].append({"text": f["text"], "fact_ids": [f["id"]], "include": True})
                    else:
                        excluded_unconfirmed += 1
                        changes.append({"type": "excluded_unconfirmed", "before": (f or {}).get("text", ""), "after": "",
                                        "reason": "Not confirmed in your profile.", "fact_ids": [fid]})
        has_content = out.get("entries") or out.get("skills") or out.get("text") or out.get("lines")
        if has_content:
            content["sections"].append(out)
        else:
            changes.append({"type": "section_empty", "before": sec["heading"], "after": "",
                            "reason": "Section left out because none of its items are confirmed yet."})
    content["excluded_unconfirmed"] = excluded_unconfirmed
    from .linkpolicy import on_new_version
    content, link_changes = on_new_version(db, app_id, content)
    changes.extend(link_changes)
    if fit_pages:
        target, source = ((cfg.page_target, "page target") if cfg is not None and getattr(cfg, "page_target", None)
                          else master_page_target(master))
        content, fit_changes = fit_to_pages(content, target, source)
        changes.extend(fit_changes)
    vid = save_version(db, app_id, content, changes, origin)
    generate_questions(db, app_id, content)
    return vid


def refit_version(db: DB, app_id: int, target: int | None = None) -> int | None:
    """Re-run page fitting on the current version (e.g. after edits). Items the user left out stay out.
    Returns the new version id, or None if nothing changed."""
    cur = current_version(db, app_id)
    if not cur:
        return None
    if target is None:
        prev = cur["content"].get("page_fit") or {}
        target, source = (prev["target"], prev.get("source", "")) if prev.get("target") else master_page_target(current_master(db))
    else:
        source = "set by you"
    base, kept = undo_fit(cur["content"], cur["changes"])
    if base.get("tex"):
        from .textailor import fit_tex
        content, changes = fit_tex(base, int(target))
        kept = [c for c in kept if c.get("type") != "heading_trimmed"]
    else:
        content, changes = fit_to_pages(base, int(target), source)
    if content == cur["content"]:
        return None
    return save_version(db, app_id, content, kept + changes, "page fit")


def save_version(db: DB, app_id: int, content: dict, changes: list[dict], origin: str) -> int:
    n = (db.val("SELECT MAX(version) FROM resume_versions WHERE application_id = ?", app_id) or 0) + 1
    vid = db.run("INSERT INTO resume_versions (application_id, version, content, changes, origin, created_at) VALUES (?,?,?,?,?,?)",
                 app_id, n, jdump(content), jdump(changes), origin, now())
    db.run("UPDATE applications SET updated_at = ? WHERE id = ?", now(), app_id)
    return vid


def current_version(db: DB, app_id: int) -> dict | None:
    v = db.one("SELECT * FROM resume_versions WHERE application_id = ? ORDER BY version DESC LIMIT 1", app_id)
    if v:
        v["content"] = jload(v["content"], {})
        v["changes"] = jload(v["changes"], [])
    return v


def generate_questions(db: DB, app_id: int, content: dict, limit: int = 6) -> None:
    """Focused questions for the most relevant bullets that would be stronger with a verified
    number/outcome or a clearer personal contribution."""
    cands = []
    for si, ei, bi, s, e, b in iter_bullets(content):
        if not bullet_on(e, b) or s["kind"] not in ("experience", "projects", "leadership"):
            continue
        codes = {n["code"] for n in b["notes"]}
        fid = b["fact_ids"][0] if b["fact_ids"] else None
        if "weak_opener" in codes:
            cands.append((b["relevance"] + 1, fid, "contribution",
                          f"What did you personally do in: “{b['text']}”? Name the action you took and what happened as a result.",
                          f"{e['title']}, {e['org']}"))
        elif "no_metric" in codes:
            cands.append((b["relevance"], fid, "metric",
                          f"Is there a verified number, outcome, or scope for: “{b['text']}”? "
                          f"For example: how many, how much, how often, or what changed. Leave blank if you don't have one.",
                          f"{e['title']}, {e['org']}"))
    cands.sort(key=lambda x: -x[0])
    for rel, fid, kind, prompt, ctx in cands[:limit]:
        if fid is None:
            continue
        exists = db.one("SELECT id FROM questions WHERE fact_id = ? AND kind = ? AND status IN ('open','answered')", fid, kind)
        if exists:
            continue
        db.run("INSERT INTO questions (application_id, fact_id, kind, prompt, context, status, created_at) VALUES (?,?,?,?,?,?,?)",
               app_id, fid, kind, prompt, ctx, "open", now())


def propose_revision(original: str, answer: str, kind: str) -> str:
    """Draft a revised bullet from the user's answer. The user edits and confirms it."""
    a = answer.strip().rstrip(".")
    o = original.strip().rstrip(".")
    if kind == "contribution":
        return a[:1].upper() + a[1:]
    if not a:
        return o
    if re.match(r"(?i)^(cutting|reducing|saving|increasing|improving|growing|serving|supporting|covering|across|for|with|from|by|resulting|which|used|leading)\b", a):
        return f"{o}, {a}"
    return f"{o} ({a})"


def edit_version(db: DB, app_id: int, form: dict) -> int:
    """Apply user edits from the review screen as a new version. Edited bullets keep their fact
    links and are re-checked: numbers not present in the linked facts are flagged."""
    cur = current_version(db, app_id)
    content = cur["content"]
    prefs = get_preferences(db)
    changes = []
    for si, ei, bi, s, e, b in iter_bullets(content):
        key = f"b-{si}-{ei}-{bi}"
        if key + "-text" in form:
            new = re.sub(r"\s+", " ", form[key + "-text"]).strip()
            inc = form.get(key + "-inc") in ("on", "1", "true", True)
            if new != b["text"]:
                changes.append({"type": "user_edit", "before": b["text"], "after": new, "fact_ids": b["fact_ids"], "reason": "Edited by you."})
                b["text"] = new
                b["edited"] = True
                b.pop("flags", None)  # you wrote this wording; the AI fact-check flag no longer applies
            if inc != b["include"]:
                changes.append({"type": "user_include" if inc else "user_exclude", "before": b["text"], "after": "",
                                "fact_ids": b["fact_ids"], "reason": "Changed by you."})
                b["include"] = inc
                b.pop("fit_cut", None)  # your choice now; a refit won't override it
                b["keep"] = inc
            b["notes"] = check_bullet(b["text"], prefs["avoid_words"], s["kind"])
            b["competencies"] = competencies_of(b["text"])
            b["responsibility"] = is_responsibility(b["text"])
    for si, s in enumerate(content["sections"]):
        for ei, e in enumerate(s.get("entries", []) or []):
            k = f"e-{si}-{ei}"
            if k + "-shown" in form:
                inc = form.get(k + "-inc") in ("on", "1", "true", True)
                if inc != entry_on(e):
                    changes.append({"type": "user_include" if inc else "user_exclude", "where": f"{e['title']} — {e.get('org') or ''}",
                                    "before": "" if inc else "Whole entry", "after": "Whole entry" if inc else "",
                                    "reason": "Entry " + ("restored" if inc else "left out") + " by you."})
                    e["include"] = inc
                    e.pop("fit_cut", None)
                    e["keep"] = inc
        if s.get("text") and f"summary-{si}" in form:
            new = re.sub(r"\s+", " ", form[f"summary-{si}"]).strip()
            if new != s["text"]["text"]:
                changes.append({"type": "user_edit", "before": s["text"]["text"], "after": new, "fact_ids": s["text"]["fact_ids"], "reason": "Edited by you."})
                s["text"]["text"] = new
                s["text"]["edited"] = True
        for gi, g in enumerate(s.get("skills", []) or []):
            k = f"skills-{si}-{gi}"
            if k in form:
                names = [x.strip() for x in re.split(r"\s*[,;]\s*", form[k]) if x.strip()]
                if names != [i["text"] for i in g["items"]]:
                    by_name = {norm(i["text"]): i for i in g["items"]}
                    new_items = []
                    for nm in names:
                        it = by_name.get(norm(nm))
                        new_items.append(it if it else {"text": nm, "fact_ids": [], "matched": False, "unlinked": True})
                    changes.append({"type": "user_edit", "before": ", ".join(i["text"] for i in g["items"]), "after": ", ".join(names),
                                    "reason": "Edited by you."})
                    g["items"] = new_items
        for li, ln in enumerate(s.get("lines", []) or []):
            k = f"line-{si}-{li}"
            if k + "-text" in form:
                new = form[k + "-text"].strip()
                inc = form.get(k + "-inc") in ("on", "1", "true", True)
                if new != ln["text"] or inc != ln.get("include", True):
                    changes.append({"type": "user_edit", "before": ln["text"], "after": new, "fact_ids": ln["fact_ids"], "reason": "Edited by you."})
                    if new != ln["text"]:
                        ln["edited"] = True
                    if inc != ln.get("include", True):
                        ln.pop("fit_cut", None)
                        ln["keep"] = inc
                    ln["text"], ln["include"] = new, inc
    if not changes:
        return cur["id"]
    if content.get("page_fit") and any(c["type"] in ("user_include", "user_exclude", "user_edit") for c in changes):
        content["page_fit"]["stale"] = True
    return save_version(db, app_id, content, cur["changes"] + changes, "edited")


def apply_fact_revisions(db: DB, app_id: int) -> int | None:
    """After the user confirms a revised fact, swap it into the current version (new version)."""
    cur = current_version(db, app_id)
    if not cur:
        return None
    content = cur["content"]
    prefs = get_preferences(db)
    changes = []
    for si, ei, bi, s, e, b in iter_bullets(content):
        if not b["fact_ids"]:
            continue
        f = active_fact(db, b["fact_ids"][0])
        if f and f["id"] != b["fact_ids"][0] and f["status"] == "confirmed":
            text, _ = safe_rewrite(f["text"])
            changes.append({"type": "fact_revision", "before": b["text"], "after": text, "fact_ids": [f["id"]],
                            "reason": "Uses your newly confirmed revision of this fact."})
            b.update({"text": text, "fact_ids": [f["id"]], "orig_text": f["text"], "edited": False,
                      "notes": check_bullet(text, prefs["avoid_words"], s["kind"]), "competencies": competencies_of(text)})
    if not changes:
        return None
    return save_version(db, app_id, content, cur["changes"] + changes, "fact revision")


# ---------------------------------------------------------------------------
# Claims and rubric report
# ---------------------------------------------------------------------------

def claims_report(db: DB, content: dict) -> dict:
    facts = {}
    issues = []
    linked = 0
    total = 0

    def fact(fid):
        if fid not in facts:
            facts[fid] = db.one("SELECT id, text, status FROM facts WHERE id = ?", fid)
        return facts[fid]

    def check(text, fids, where, include=True):
        nonlocal linked, total
        if not include:
            return
        total += 1
        rows = [fact(f) for f in fids if fact(f)]
        if not rows:
            issues.append({"severity": "warn", "where": where, "text": text, "message": "Not linked to any fact in your profile."})
            return
        linked += 1
        bad = [r for r in rows if r["status"] != "confirmed"]
        if bad:
            gone = any(r["status"] in ("retired", "rejected") for r in bad)
            issues.append({"severity": "block", "where": where, "text": text,
                           "message": ("Linked fact was removed from your profile (e.g. by a newer resume upload). Regenerate the resume or uncheck this item."
                                       if gone else "Linked fact is no longer confirmed (edited). Re-confirm it in your profile or uncheck this item.")})
        nums = unverified_numbers(text, [r["text"] for r in rows])
        if nums:
            issues.append({"severity": "warn", "where": where, "text": text, "fact_ids": fids,
                           "message": f"Number(s) {', '.join(nums)} not found in the linked fact. Add them to your profile as a confirmed fact, or edit the bullet."})

    for si, ei, bi, s, e, b in iter_bullets(content):
        check(b["text"], b["fact_ids"], f"{e['title']} — {e['org']}", bullet_on(e, b))
    for s in content.get("sections", []):
        if s.get("text"):
            check(s["text"]["text"], s["text"]["fact_ids"], s["heading"])
        for g in s.get("skills", []) or []:
            for it in g["items"]:
                check(it["text"], it["fact_ids"], s["heading"])
        for ln in s.get("lines", []) or []:
            check(ln["text"], ln["fact_ids"], s["heading"], ln.get("include", True))
    return {"total": total, "linked": linked, "issues": issues,
            "blocking": [i for i in issues if i["severity"] == "block"]}


def rubric_report(db: DB, app_id: int, content: dict, parsed: dict, ats: dict | None, presentation: dict | None) -> list[dict]:
    """Summarize the six rubric criteria for the review screen."""
    bullets = [b for si, ei, bi, s, e, b in iter_bullets(content) if bullet_on(e, b)]
    exp_bullets = [b for si, ei, bi, s, e, b in iter_bullets(content) if bullet_on(e, b) and s["kind"] in ("experience", "projects", "leadership")]
    report = []
    # ATS
    if ats:
        status = "pass" if ats.get("passed") == 1 else "flag" if ats.get("passed") == 0 else "unverified"
        detail = (f"{ats['provider']}: score {ats['score']:.0f} / threshold {ats['threshold']:.0f}" if ats["mode"] == "benchmark"
                  else f"Manual assessment {ats['score']:.0f}/100 — passing status unverified (no benchmark connected).")
        report.append({"criterion": "ATS match", "status": status, "detail": detail})
    else:
        report.append({"criterion": "ATS match", "status": "todo", "detail": "Run the ATS check."})
    # Action & impact
    weak = [b for b in exp_bullets if any(n["code"] in ("weak_opener", "no_action_verb") for n in b["notes"])]
    nometric = [b for b in exp_bullets if any(n["code"] == "no_metric" for n in b["notes"])]
    report.append({"criterion": "Action and impact",
                   "status": "pass" if not weak and len(nometric) <= max(1, len(exp_bullets) // 3) else "warn",
                   "detail": f"{len(exp_bullets) - len(weak)}/{len(exp_bullets)} bullets lead with an action verb; "
                             f"{len(exp_bullets) - len(nometric)}/{len(exp_bullets)} show a number or scope. Open questions ask for missing outcomes."})
    # Concision
    long_ = [b for b in bullets if any(n["code"] in ("too_long", "avoid_word") for n in b["notes"])]
    report.append({"criterion": "Concision", "status": "pass" if not long_ else "warn",
                   "detail": "No filler or avoid-listed wording found." if not long_ else f"{len(long_)} bullet(s) with avoid-listed wording or excess length."})
    # Responsibility
    resp = [b for b in exp_bullets if b.get("responsibility")]
    report.append({"criterion": "Responsibility", "status": "pass" if resp else "warn",
                   "detail": (f"{len(resp)} bullet(s) show ownership, leadership, mentoring or coordination. Official titles preserved."
                              if resp else "No bullets show leading, owning, mentoring or coordinating. Add confirmed facts if you have them.")})
    # Competencies
    comp = {}
    for b in exp_bullets:
        for c in b.get("competencies", []):
            comp.setdefault(c, 0)
            comp[c] += 1
    missing = [c for c in ("analytical thinking", "communication", "leadership", "teamwork", "initiative") if c not in comp]
    report.append({"criterion": "Competencies", "status": "pass" if not missing else "warn",
                   "detail": ("Evidence for: " + ", ".join(f"{k} ({v})" for k, v in comp.items()) +
                              (". Evidence gaps: " + ", ".join(missing) + " — review whether you have confirmed examples." if missing else "."))})
    # Presentation
    if presentation:
        bad = [c for c in presentation["checks"] if not c["ok"]]
        report.append({"criterion": "Presentation", "status": "pass" if not bad else "warn",
                       "detail": "; ".join(c["label"] + (": " + c["detail"] if c.get("detail") else "") for c in (bad or presentation["checks"][:3]))})
    else:
        report.append({"criterion": "Presentation", "status": "todo", "detail": "Generated when you export or run the ATS check."})
    return report
