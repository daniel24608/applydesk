"""Tailor a LaTeX master resume to one job posting, on one page, in the master's own format.

The AI does the editorial work: it picks the entries and bullets that prove the posting's
requirements, chooses among your alternate wordings, rewrites bullets to the rules below, orders
skills and coursework, and ranks every bullet. Code then enforces what must be true:

  * every bullet traces to bullets or alternates of the same entry in your master (its sources);
  * no number, tool or skill that isn't in those sources; no number from RETIRED/blocked material;
  * no leadership wording the sources don't state; team attribution kept; avoid-listed words refused;
  * titles, organizations and dates unchanged (except heading variants your master lists);
  * skills and coursework only from the master.

A bullet that breaks a rule falls back to the source wording and the reason is shown. The result is
compiled with your preamble and fitted to the page target by leaving out the lowest-ranked bullets,
so the page ends up full but never over. Without an AI reply, a keyword-relevance selection of your
master's primary bullets is used instead.
"""
from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path

from .db import DB, jload, now
from .textutil import find_terms, norm

CHARS_PER_LINE = 112   # \small Latin Modern across the template's bullet width (approximate)
MAX_BULLET_LINES = 2


class TailorTexError(Exception):
    pass


# ---------------------------------------------------------------------------
# Master model helpers
# ---------------------------------------------------------------------------

def master_tex(master: dict | None) -> dict | None:
    return ((master or {}).get("structure") or {}).get("tex")


def iter_entries(tex: dict):
    for s in tex.get("sections", []):
        for e in s.get("entries", []) or []:
            yield s, e


def entry_sources(e: dict) -> dict:
    """id -> source item (primary bullets and alternate wordings) for one entry."""
    out = {}
    for b in e.get("bullets", []):
        out[b["id"]] = dict(b, kind="bullet")
    for a in e.get("alternates", []):
        out[a["id"]] = dict(a, kind="alternate")
    return out


def _entry_label(e: dict) -> str:
    if e.get("macro") == "resumeProjectHeading":
        return e.get("title") or e.get("name") or ""
    return " — ".join(x for x in (e.get("title"), e.get("org")) if x)


def _courses(text: str) -> list[str] | None:
    m = re.match(r"(?i)^\s*relevant coursework\s*:\s*(.+)$", text or "")
    if not m:
        return None
    from .texresume import split_list
    return split_list(m.group(1))


def master_vocab(tex: dict) -> set[str]:
    """Normalized skill/tool names the master supports (skills section, project stacks, stack options)."""
    from .texresume import split_list
    v = set()
    for s in tex.get("sections", []):
        for g in s.get("groups", []) or []:
            v |= {norm(i) for i in g["items"]}
    for s, e in iter_entries(tex):
        for st in [e.get("stack")] + [o.get("stack") for o in e.get("heading_options", [])]:
            v |= {norm(i) for i in split_list(st or "")}
    return {x for x in v if x}


# ---------------------------------------------------------------------------
# Bullet rules
# ---------------------------------------------------------------------------

WEAK_STARTS = re.compile(r"(?i)^(helped|assisted|worked on|working on|participated|responsible for|tasked with|in charge of|"
                         r"involved in|duties included|utilized|was |were |did |got |handled|tried)")
FILLER = re.compile(r"(?i)\b(successfully|various|in order to|very|really|basically|etc\.?|a variety of|numerous|"
                    r"several different|hard-?working|passionate|team player|synergy|go-getter|results-driven|detail-oriented|"
                    r"self-starter|think outside the box|dynamic)\b")
FIRST_PERSON = re.compile(r"(?i)\b(i|me|my|mine|we|our)\b")
IRREGULAR_PAST = {"held", "led", "built", "ran", "cut", "won", "wrote", "made", "drove", "kept", "set", "grew", "took", "found",
                  "gave", "brought", "taught", "met", "sold", "spent", "began", "chose", "drew", "fed", "put", "rewrote", "rebuilt",
                  "shot", "spoke", "stood", "thought", "understood", "upheld", "withheld", "overcame", "oversaw", "undertook"}
PRESENT_OK = {"comparing", "benchmarking", "building", "developing", "own", "owning", "lead", "leading", "designing",
              "researching", "training", "evaluating", "investigating", "writing", "studying", "implementing", "exploring"}


def est_lines(text: str) -> float:
    return len(text or "") / CHARS_PER_LINE


def bullet_rules(text: str, kind: str, avoid: list[str], ongoing: bool = False) -> list[dict]:
    """Rule notes for one bullet: the generic rubric plus the one-page resume rules."""
    from .rubric import check_bullet, first_word, starts_with_action
    notes = [n for n in check_bullet(text, avoid, kind) if n["code"] not in ("too_long", "team_attribution", "no_action_verb")]
    w = first_word(text)
    if WEAK_STARTS.search(text or ""):
        if not any(n["code"] == "weak_opener" for n in notes):
            notes.append({"code": "weak_opener", "severity": "flag", "message": "Weak opener. Start with what you did."})
    elif not (starts_with_action(text) or w in IRREGULAR_PAST or (ongoing and w in PRESENT_OK)) and kind != "education":
        notes.append({"code": "no_action_verb", "severity": "warn", "message": "Start with a strong past-tense action verb."})
    if kind == "education":
        return notes
    lines = est_lines(text)
    if lines > MAX_BULLET_LINES + 0.05:
        notes.append({"code": "too_long", "severity": "warn", "message": f"About {lines:.1f} lines. Keep bullets to 1–2 lines."})
    elif 1 < lines and (lines % 1) < 0.25:
        notes.append({"code": "widow", "severity": "info",
                      "message": "Second line would hold only a few words. Trim to one line or fill out the second."})
    m = FILLER.search(text or "")
    if m:
        notes.append({"code": "filler", "severity": "warn", "message": f"Filler or cliché: “{m.group(0)}”."})
    if FIRST_PERSON.search(text or ""):
        notes.append({"code": "first_person", "severity": "warn", "message": "No first-person pronouns on a resume."})
    return notes


def page_verb_notes(content: dict) -> list[str]:
    """Opening verbs used more than twice on the page, or twice in one entry."""
    from .rubric import first_word
    counts, out = {}, []
    for s in content.get("sections", []):
        for e in s.get("entries", []) or []:
            if not e.get("include", True):
                continue
            seen = set()
            for b in e["bullets"]:
                if not b.get("include"):
                    continue
                w = first_word(b["text"])
                counts[w] = counts.get(w, 0) + 1
                if w in seen:
                    out.append(f"“{w.capitalize()}” opens two bullets in {_entry_label(e.get('tex') or {}) or e.get('title')}.")
                seen.add(w)
    out += [f"“{w.capitalize()}” opens {n} bullets on the page; vary it." for w, n in counts.items() if n > 2 and w]
    return out


# ---------------------------------------------------------------------------
# Relevance (no-AI selection)
# ---------------------------------------------------------------------------

def heuristic_plan(tex: dict, parsed: dict) -> dict:
    """Pick entries and primary bullets by overlap with the posting's requirements. No rewriting."""
    from .tailor import relevance, requirement_index
    idx = requirement_index(parsed)
    jd_terms = set((parsed or {}).get("terms", {}))
    entries, ranked = [], []
    for s in tex.get("sections", []):
        if s.get("type") != "entries":
            continue
        scored = []
        for e in s["entries"]:
            rels = [relevance(b["text"] + " " + (e.get("stack") or ""), idx) for b in e["bullets"]]
            top = sorted(rels, reverse=True)
            escore = (top[0] if top else 0) + 0.5 * (top[1] if len(top) > 1 else 0)
            scored.append((escore, e, rels))
        if s["kind"] == "projects":
            keep = sorted(scored, key=lambda x: -x[0])[:3]
        else:
            keep = scored
        for escore, e, rels in keep:
            bl = []
            for pos, (b, rel) in enumerate(zip(e["bullets"], rels)):
                item = {"sources": [b["id"]], "text": b["text"], "bold": list(b.get("bold") or []), "why": "", "problems": []}
                bl.append(item)
                # Cut order: later bullets first; a project's first two bullets are kept together.
                tier = max(0, pos - 1) if s["kind"] == "projects" else pos
                ranked.append((tier, -(escore * 0.5 + rel), item))
            entries.append({"id": e["id"], "heading": None, "bullets": bl, "score": escore})
    for r, (_, _, item) in enumerate(sorted(ranked, key=lambda x: (x[0], x[1]))):
        item["rank"] = r + 1
    skills = None
    for s in tex.get("sections", []):
        if s.get("type") == "skills":
            skills = []
            for g in s["groups"]:
                matched = [i for i in g["items"] if set(find_terms(i, strict=False)) & jd_terms]
                skills.append({"label": g["label"], "items": matched + [i for i in g["items"] if i not in matched]})
    coursework = None
    for s, e in iter_entries(tex):
        for b in e["bullets"]:
            cs = _courses(b["text"])
            if cs:
                hit = [c for c in cs if relevance(c, idx) > 0]
                coursework = (hit + [c for c in cs if c not in hit])[:max(6, len(hit))]
    return {"source": "heuristic", "entries": entries, "skills": skills, "coursework": coursework, "lines": None,
            "notes": [], "questions": [], "summary": ""}


# ---------------------------------------------------------------------------
# AI prompt
# ---------------------------------------------------------------------------

RULES = """You are an expert technical recruiter and resume writer. Tailor the candidate's MASTER resume (below) to ONE job posting. Your output becomes a {pages}-page resume rendered in the candidate's own LaTeX template. A program checks every claim you write against the master, so stay strictly truthful.

GOAL: the strongest possible {pages}-page resume for THIS posting: high ATS keyword match and a recruiter who sees proof of every key requirement in a 10-second skim.

SELECTION
1. Choose the entries and bullets that best prove the posting's required qualifications, then preferred ones. Drop entries that don't help this job. Typical one page: Education, all relevant work/research experience (2-4 bullets each), the 3-4 most relevant projects (2-3 bullets each), Skills.
2. Keep work and research experience in the master's order. Order projects by relevance to this posting, most relevant first. Within an entry, put the bullet most relevant to this posting first.
3. Supply about 15% MORE bullets than fit and give every bullet a global "rank" (1 = most important on the whole page). The program compiles the PDF and removes the highest-numbered ranks until it fits on exactly {pages} page(s), so rank honestly. One page holds roughly 16-20 two-line bullets with this template.

BULLET RULES (the ATS/recruiter rubric)
4. Formula: strong past-tense action verb + what the candidate did, with the specific technology + measurable result or scope. When there is a metric, lead with the result: "Cut X by Y% by doing Z" (Google's XYZ form). Ongoing work ("In Progress") uses present tense.
5. Every bullet carries a number from its sources when one exists. Bold the 1-2 key metrics or the key technology with **double asterisks**, as the master does. Never bold whole clauses.
6. Length: one full line (about 95-110 characters) or two full lines (about 190-215 characters). Never a second line with only a few words. Never three lines.
7. Use precise verbs (built, cut, raised, designed, deployed, diagnosed, benchmarked, automated...). Never start with Helped, Worked on, Assisted, Participated, Responsible for, Utilized. No first person, no filler (successfully, various, in order to), no clichés (passionate, hard-working, team player).
8. Vary opening verbs: no verb opens more than two bullets on the page or two bullets in one entry.
9. Mirror the posting's exact terminology for skills, tools and concepts when the sources support it (e.g. posting says "model serving", source says "served via FastAPI" -> "model serving via FastAPI"). Each required skill the master supports should appear in at least one bullet and in Skills.

TRUTHFULNESS (hard rules: a program rejects violations and reverts to the master wording)
10. Each bullet lists "sources": the ids (B... primary bullets, A... alternate wordings) of the SAME entry whose facts it uses. Use only facts stated in those sources: no new numbers, tools, technologies, outcomes, team sizes, users or responsibilities. Copy numbers exactly.
11. Never use anything under DO NOT USE. Never combine numbers the notes say were measured under different conditions.
12. Leadership verbs (led, managed, mentored, owned, spearheaded...) only when the sources say so. Keep team attribution when the sources describe team work.
13. Titles, organizations and dates never change. You may switch an entry's heading or stack only to one of its listed HEADING OPTIONS / STACK OPTIONS (exact text).
14. Skills: only items that appear in the master's Skills section or project stacks. Reorder so the posting's skills come first within each category; drop items irrelevant to this job if space is tight. Keep the category labels.
15. Coursework: only courses in the master; list the 4-7 most relevant to this posting, most relevant first.
16. Follow the AUTHOR'S NOTES whenever they apply to this employer or role type. They are the candidate's own instructions.
17. Never use these avoid-listed words: {avoid}

Reply with ONLY one JSON object (no markdown fences, no commentary) in exactly this shape:
{{"summary": "one sentence on the angle you took for this posting",
 "entries": [{{"id": "S1E0", "heading": "", "stack": "", "bullets": [{{"sources": ["S1E0B0", "S1E0A2"], "text": "Cut **~70%** of ...", "rank": 1, "why": "short reason"}}]}}],
 "skills": [{{"label": "Languages", "items": ["Python", "C++"]}}],
 "coursework": ["Machine Learning", "Database Systems"],
 "activities": {{"S5": ["Member, ..."]}},
 "keywords_covered": ["..."],
 "keywords_missing": ["required skills the master can't support"],
 "notes_for_candidate": ["short, specific notes, e.g. a gap to fill"],
 "questions": ["a question whose answer would make a bullet stronger (only if useful)"]}}
List entries in the order they should appear. Leave "heading"/"stack" empty to keep the current ones. Omit an entry to leave it off the resume. Omit "activities" to keep that section as is, or give an empty list to drop it."""


def _fmt_bold(text: str, bold: list[str]) -> str:
    out = text
    for ph in sorted(set(bold or []), key=len, reverse=True):
        if ph and ph in out and f"**{ph}**" not in out:
            out = out.replace(ph, f"**{ph}**", 1)
    return out


def master_listing(tex: dict) -> str:
    out = []
    for s in tex.get("sections", []):
        out.append(f"\nSECTION {s['id']}: {s['heading']} ({s['kind']})")
        if s.get("type") == "entries":
            for e in s["entries"]:
                if e["macro"] == "resumeProjectHeading":
                    out.append(f"  ENTRY {e['id']} (project): {e['title']} | stack: {e.get('stack') or '-'}"
                               + (f" | {e['end_date']}" if e.get("end_date") else ""))
                else:
                    dates = " – ".join(x for x in (e.get("start_date"), e.get("end_date")) if x)
                    out.append(f"  ENTRY {e['id']}: {e['title']} | {e['org']} | {e.get('location') or ''} | {dates}")
                for b in e["bullets"]:
                    out.append(f"    {b['id']}: {_fmt_bold(b['text'], b.get('bold'))}")
                for a in e["alternates"]:
                    out.append(f"    {a['id']} (alternate{', ' + a['label'] if a.get('label') else ''}): {_fmt_bold(a['text'], a.get('bold'))}")
                titles = [o["title"] for o in e.get("heading_options", []) if o.get("title")]
                stacks = [o["stack"] for o in e.get("heading_options", []) if o.get("stack")]
                if titles:
                    out.append("    HEADING OPTIONS: " + " ;; ".join(titles))
                if stacks:
                    out.append("    STACK OPTIONS: " + " ;; ".join(stacks))
                for n in e.get("notes", []):
                    out.append(f"    NOTE: {n}")
                for x in e.get("blocked", []):
                    out.append(f"    DO NOT USE: {x}")
        elif s.get("type") == "skills":
            for g in s["groups"]:
                out.append(f"  {g['label']}: {', '.join(g['items'])}")
        elif s.get("type") == "lines":
            for ln in s["lines"]:
                out.append(f"  - {ln}")
    return "\n".join(out)


def build_prompt_text(tex: dict, job: dict, parsed: dict, avoid: list[str], pages: int = 1) -> str:
    out = [RULES.format(pages=pages, avoid=", ".join(avoid) or "(none)"), ""]
    out.append(f"JOB POSTING: {job.get('title') or ''} at {job.get('company') or ''}")
    ess = ", ".join(sorted(set((parsed or {}).get("essential_terms") or [])))
    pre = ", ".join(sorted(set((parsed or {}).get("preferred_terms") or [])))
    if ess:
        out.append("Key required terms detected: " + ess)
    if pre:
        out.append("Preferred terms detected: " + pre)
    out.append("----- POSTING TEXT -----")
    out.append((job.get("description") or "").strip()[:14000])
    out.append("----- END POSTING -----")
    if tex.get("notes"):
        out += ["", "AUTHOR'S NOTES (the candidate's own tailoring guide and caveats; follow them):", tex["notes"].strip()]
    out += ["", "MASTER RESUME (ids in brackets are what you cite as sources):", master_listing(tex)]
    return "\n".join(out) + "\n"


def build_prompt(db: DB, cfg, app_id: int) -> str:
    from .profile import current_master, get_preferences
    tex = master_tex(current_master(db))
    if not tex:
        raise TailorTexError("Upload your master resume as a .tex file to use AI tailoring.")
    job = db.one("SELECT j.* FROM jobs j JOIN applications a ON a.job_id = j.id WHERE a.id = ?", app_id)
    return build_prompt_text(tex, job, jload(job["parsed"], {}), get_preferences(db)["avoid_words"], page_target(cfg))


def page_target(cfg) -> int:
    try:
        return max(1, int(getattr(cfg, "page_target", 1) or 1))
    except (TypeError, ValueError):
        return 1


# ---------------------------------------------------------------------------
# Reading and checking the AI's plan
# ---------------------------------------------------------------------------

def parse_reply(text: str) -> dict:
    t = (text or "").strip()
    if not t:
        raise TailorTexError("The reply was empty.")
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t, flags=re.I | re.M).strip()
    start, end = t.find("{"), t.rfind("}")
    if start < 0 or end <= start:
        raise TailorTexError("Couldn't find the JSON in the reply. Paste Claude's whole answer.")
    try:
        data = json.loads(t[start:end + 1])
    except json.JSONDecodeError as e:
        raise TailorTexError(f"The reply isn't valid JSON ({e.msg} at character {e.pos}). Paste Claude's whole answer.")
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise TailorTexError("The reply has no \"entries\" list.")
    return data


def split_bold(text: str) -> tuple[str, list[str]]:
    """'Cut **~70%** of X' -> ('Cut ~70% of X', ['~70%']). Unbalanced markers are dropped."""
    t = re.sub(r"\s+", " ", str(text or "")).strip().lstrip("•-* ").strip()
    if t.count("**") % 2:
        return t.replace("**", ""), []
    bold = [m.group(1).strip() for m in re.finditer(r"\*\*(.+?)\*\*", t) if m.group(1).strip()]
    plain = t.replace("**", "")
    plain = re.sub(r"\s+", " ", plain).strip()
    if plain.endswith(".") and not plain.endswith(("etc.", "e.g.", "i.e.")):
        plain = plain[:-1]
    return plain, bold


SOFT_TERMS = {"collaboration", "communication", "cross-functional", "problem solving", "analytical", "public speaking",
              "attention to detail", "time management", "stakeholder management", "teamwork", "presentation"}


def grounding(text: str, src_texts: list[str], context: str, blocked_numbers: list[str]) -> list[str]:
    from .airewrite import TEAM_CUES, _leadership_problems
    from .texresume import numbers_of
    probs = []
    have_nums = set()
    for t in src_texts + [context]:
        have_nums |= numbers_of(t)
    extra = sorted(numbers_of(text) - have_nums)
    if extra:
        probs.append("number(s) not in the sources: " + ", ".join(extra))
    bad = sorted(numbers_of(text) & set(blocked_numbers or []) - have_nums)
    if bad:
        probs.append("uses retired number(s): " + ", ".join(bad))
    have_terms = set()
    for t in src_texts + [context]:
        have_terms |= set(find_terms(t, strict=False))
    extra_terms = sorted(t for t in set(find_terms(text, strict=True)) - have_terms if t not in SOFT_TERMS)
    if extra_terms:
        probs.append("skill/tool not in the sources: " + ", ".join(extra_terms))
    probs += _leadership_problems(text, src_texts)
    if TEAM_CUES.search(" ".join(src_texts)) and not TEAM_CUES.search(text) and not re.search(r"(?i)\bled\b.*\bteam\b|\bteam\b", text):
        probs.append("drops the team attribution in the sources")
    return probs


def validate_plan(tex: dict, raw: dict, avoid: list[str]) -> dict:
    """Resolve an AI reply against the master. Invalid wording reverts to the source wording."""
    from .rubric import check_bullet
    entries = {e["id"]: (s, e) for s, e in iter_entries(tex)}
    vocab = master_vocab(tex)
    plan = {"source": "ai", "entries": [], "skills": None, "coursework": None, "lines": None,
            "summary": str(raw.get("summary") or "")[:400],
            "notes": [str(x)[:400] for x in (raw.get("notes_for_candidate") or []) if str(x).strip()][:8],
            "questions": [str(x)[:400] for x in (raw.get("questions") or []) if str(x).strip()][:6],
            "keywords_missing": [str(x)[:60] for x in (raw.get("keywords_missing") or [])][:20],
            "rejected": []}
    seen_entries, rank_fallback = set(), 1000
    for re_ in raw.get("entries") or []:
        if not isinstance(re_, dict):
            continue
        eid = str(re_.get("id") or "").strip()
        if eid not in entries or eid in seen_entries:
            if eid:
                plan["rejected"].append({"where": eid, "text": "", "problems": ["no such entry in your master"]})
            continue
        seen_entries.add(eid)
        s, e = entries[eid]
        srcs = entry_sources(e)
        heading = None
        want_t = str(re_.get("heading") or "").strip()
        want_s = str(re_.get("stack") or "").strip()
        if want_t or want_s:
            titles = {norm(o["title"]): o["title"] for o in e.get("heading_options", []) if o.get("title")}
            stacks = {norm(o["stack"]): o["stack"] for o in e.get("heading_options", []) if o.get("stack")}
            t_ok = titles.get(norm(want_t)) if want_t and norm(want_t) != norm(e["title"]) else None
            s_ok = stacks.get(norm(want_s)) if want_s and norm(want_s) != norm(e.get("stack") or "") else None
            if want_t and not t_ok and norm(want_t) != norm(e["title"]):
                plan["rejected"].append({"where": _entry_label(e), "text": want_t, "problems": ["heading isn't one of the options in your master"]})
            if want_s and not s_ok and norm(want_s) != norm(e.get("stack") or ""):
                plan["rejected"].append({"where": _entry_label(e), "text": want_s, "problems": ["stack isn't one of the options in your master"]})
            if t_ok or s_ok:
                heading = {"title": t_ok or e["title"], "stack": s_ok or e.get("stack") or ""}
        context = " ".join([e.get("title") or "", e.get("org") or "", e.get("stack") or ""]
                           + [(heading or {}).get("stack") or ""])
        bullets, used_text = [], set()
        for rb in re_.get("bullets") or []:
            if not isinstance(rb, dict):
                continue
            text, bold = split_bold(rb.get("text"))
            ids = [str(x).strip() for x in (rb.get("sources") or []) if str(x).strip() in srcs]
            if not ids:
                match = [k for k, v in srcs.items() if norm(v["text"]) == norm(text)]
                ids = match[:1]
            if not text or not ids:
                plan["rejected"].append({"where": _entry_label(e), "text": text, "problems": ["no valid sources from this entry"]})
                continue
            src_texts = [srcs[i]["text"] for i in ids]
            probs = grounding(text, src_texts, context, e.get("blocked_numbers"))
            probs += [n["message"] for n in check_bullet(text, avoid, "experience") if n["code"] == "avoid_word"]
            try:
                rank = int(rb.get("rank"))
            except (TypeError, ValueError):
                rank = rank_fallback
                rank_fallback += 1
            item = {"sources": ids, "text": text, "bold": [b for b in bold if b in text], "rank": rank,
                    "why": str(rb.get("why") or "")[:300], "problems": []}
            if probs:
                first = srcs[ids[0]]
                plan["rejected"].append({"where": _entry_label(e), "text": text, "problems": probs,
                                         "reverted_to": first["text"]})
                item.update(text=first["text"], bold=list(first.get("bold") or []), sources=[ids[0]], problems=probs,
                            reverted=True)
            if norm(item["text"]) in used_text:
                continue
            used_text.add(norm(item["text"]))
            bullets.append(item)
        if bullets or s["kind"] == "education":
            plan["entries"].append({"id": eid, "heading": heading, "bullets": bullets})
    # Skills
    master_groups = next((sec["groups"] for sec in tex.get("sections", []) if sec.get("type") == "skills"), None)
    if master_groups is not None and isinstance(raw.get("skills"), list) and raw["skills"]:
        labels = {norm(g["label"]): g["label"] for g in master_groups}
        groups, dropped = [], []
        for g in raw["skills"]:
            if not isinstance(g, dict):
                continue
            label = labels.get(norm(str(g.get("label") or "")))
            if not label:
                continue
            items = []
            for it in g.get("items") or []:
                it = str(it).strip()
                if norm(it) in vocab and norm(it) not in {norm(x) for x in items}:
                    items.append(it)
                elif it:
                    dropped.append(it)
            if items:
                groups.append({"label": label, "items": items})
        if dropped:
            plan["rejected"].append({"where": "Skills", "text": ", ".join(dropped), "problems": ["not in your master's skills or project stacks"]})
        if groups:
            plan["skills"] = groups
    # Coursework
    master_courses = None
    for s, e in iter_entries(tex):
        for b in e["bullets"]:
            master_courses = master_courses or _courses(b["text"])
    if master_courses and isinstance(raw.get("coursework"), list) and raw["coursework"]:
        by = {norm(c): c for c in master_courses}
        cw = [by[norm(str(c))] for c in raw["coursework"] if norm(str(c)) in by]
        if cw:
            plan["coursework"] = list(dict.fromkeys(cw))
    # Activities / other line sections
    if isinstance(raw.get("activities"), dict):
        lines = {}
        for sec in tex.get("sections", []):
            if sec.get("type") == "lines" and sec["id"] in raw["activities"]:
                want = raw["activities"][sec["id"]] or []
                by = {norm(x): x for x in sec["lines"]}
                lines[sec["id"]] = [by[norm(str(x))] for x in want if norm(str(x)) in by]
        plan["lines"] = lines or None
    if not plan["entries"]:
        raise TailorTexError("The reply didn't select any entries from your master.")
    return plan


# ---------------------------------------------------------------------------
# Plan -> resume version content
# ---------------------------------------------------------------------------

def _fact_ids(src_items: list[dict]) -> list[int]:
    out = []
    for it in src_items:
        if it.get("fact_id") and it["fact_id"] not in out:
            out.append(it["fact_id"])
    return out


def _bullet(e: dict, item: dict, srcs: dict, kind: str, avoid: list[str], include: bool, ongoing: bool) -> dict:
    from .rubric import competencies_of, is_responsibility
    first = srcs[item["sources"][0]]
    unchanged = first["kind"] == "bullet" and item["text"] == first["text"] and len(item["sources"]) == 1
    return {"text": item["text"], "bold": item.get("bold") or [], "fact_ids": _fact_ids([srcs[i] for i in item["sources"]]),
            "master_fact_id": first.get("fact_id"), "orig_text": first["text"],
            "latex": first.get("latex") if unchanged and set(item.get("bold") or []) == set(first.get("bold") or []) else None,
            "include": include, "rank": item.get("rank", 999), "relevance": round(1000 - item.get("rank", 999), 1),
            "sources": item["sources"], "why": item.get("why", ""), "reverted": bool(item.get("reverted")),
            "added": False, "edited": False, "notes": bullet_rules(item["text"], kind, avoid, ongoing),
            "competencies": competencies_of(item["text"]), "responsibility": is_responsibility(item["text"])}


def plan_to_content(tex: dict, plan: dict, contact: dict, avoid: list[str], master_id: int | None) -> tuple[dict, list[dict]]:
    from .resume_parser import ENTRY_KINDS
    chosen = {pe["id"]: (i, pe) for i, pe in enumerate(plan["entries"])}
    changes: list[dict] = []
    sections = []
    for s in tex["sections"]:
        st = {"id": s["id"], "type": s.get("type"), "heading_tex": s.get("heading_tex"), "prefix": s.get("prefix"),
              "suffix": s.get("suffix"), "raw": s.get("raw")}
        out = {"heading": s["heading"], "orig_heading": s["heading"], "kind": s["kind"], "tex": st}
        if s.get("type") == "entries":
            ents = []
            for e in s["entries"]:
                srcs = entry_sources(e)
                ongoing = bool(re.search(r"(?i)present|in progress|ongoing", e.get("end_date") or ""))
                pe = chosen.get(e["id"], (None, None))[1]
                heading = (pe or {}).get("heading") or {}
                title = heading.get("title") or e["title"]
                stack = heading.get("stack") or e.get("stack") or ""
                entry = {"experience_id": e.get("experience_id"), "kind": ENTRY_KINDS.get(s["kind"], "position"),
                         "title": title, "org": e.get("org") or "", "location": e.get("location") or "",
                         "start_date": e.get("start_date") or "", "end_date": e.get("end_date") or "",
                         "include": pe is not None or s["kind"] == "education",
                         "tex": {"id": e["id"], "macro": e["macro"], "args": e["args"], "name": e.get("name") or e["title"],
                                 "stack": stack, "orig_stack": e.get("stack") or "", "orig_title": e["title"]},
                         "bullets": [], "order": chosen.get(e["id"], (10_000 + len(ents),))[0]}
                if heading:
                    changes.append({"type": "heading_variant", "where": _entry_label(e),
                                    "before": f"{e['title']}" + (f" | {e.get('stack')}" if e.get("stack") else ""),
                                    "after": f"{title}" + (f" | {stack}" if stack else ""),
                                    "reason": "Heading/stack variant listed in your master, chosen for this posting."})
                used = set()
                kind = s["kind"] if s["kind"] in ("experience", "projects", "leadership", "education") else "experience"
                if pe:
                    for item in pe["bullets"]:
                        b = _bullet(e, item, srcs, kind, avoid, True, ongoing)
                        if s["kind"] == "education":
                            cs = _courses(item["text"])
                            if cs is not None and plan.get("coursework"):
                                b["text"] = "Relevant Coursework: " + ", ".join(plan["coursework"])
                                b["bold"] = ["Relevant Coursework:"]
                                b["latex"] = None
                        entry["bullets"].append(b)
                        used.update(item["sources"])
                        if b["text"] != b["orig_text"] and not b["reverted"] and s["kind"] != "education":
                            changes.append({"type": "ai_rewrite", "where": _entry_label(e),
                                            "before": " + ".join(srcs[i]["text"] for i in item["sources"]),
                                            "after": b["text"], "fact_ids": b["fact_ids"],
                                            "reason": (item.get("why") or "Rewritten for this posting.")
                                            + " Checked against the cited master wording."})
                        if b["reverted"]:
                            changes.append({"type": "ai_reverted", "where": _entry_label(e), "before": "", "after": b["text"],
                                            "fact_ids": b["fact_ids"],
                                            "reason": "AI wording refused (" + "; ".join(item["problems"]) + "); kept your master wording."})
                for b0 in e["bullets"]:  # unused master bullets stay available in the editor, unchecked
                    if b0["id"] in used:
                        continue
                    item = {"sources": [b0["id"]], "text": b0["text"], "bold": b0.get("bold") or [], "rank": 9999}
                    nb = _bullet(e, item, srcs, kind, avoid, s["kind"] == "education" and not pe, ongoing)
                    nb["unused"] = True
                    if s["kind"] == "education" and plan.get("coursework") and _courses(b0["text"]) is not None:
                        nb["text"] = "Relevant Coursework: " + ", ".join(plan["coursework"])
                        nb["bold"], nb["latex"], nb["include"] = ["Relevant Coursework:"], None, True
                    entry["bullets"].append(nb)
                if pe is None and s["kind"] != "education":
                    changes.append({"type": "entry_omitted", "where": _entry_label(e), "before": "Whole entry", "after": "",
                                    "reason": "Not selected for this posting. Tick “include entry” in the editor to bring it back."})
                ents.append(entry)
            if s["kind"] not in ("experience", "education"):
                ents.sort(key=lambda x: x["order"])
            for x in ents:
                x.pop("order", None)
            out["entries"] = ents
        elif s.get("type") == "skills":
            groups = plan.get("skills") or s["groups"]
            fid_by = {norm(i): f for g in s["groups"] for i, f in zip(g["items"], g.get("fact_ids") or [None] * len(g["items"]))}
            out["skills"] = [{"label": g["label"], "items": [{"text": i, "fact_ids": [fid_by[norm(i)]] if fid_by.get(norm(i)) else [],
                                                                "matched": False} for i in g["items"]]} for g in groups]
            if plan.get("skills"):
                changes.append({"type": "skills_reorder", "before": "; ".join(f"{g['label']}: {', '.join(g['items'])}" for g in s["groups"]),
                                "after": "; ".join(f"{g['label']}: {', '.join(g['items'])}" for g in groups),
                                "reason": "Skills the posting asks for come first; items irrelevant to this job left out."})
        elif s.get("type") == "lines":
            keep = (plan.get("lines") or {}).get(s["id"]) if plan.get("lines") and s["id"] in plan["lines"] else None
            fids = s.get("fact_ids") or [None] * len(s["lines"])
            texs = s.get("lines_tex") or [None] * len(s["lines"])
            out["lines"] = [{"text": ln, "orig_text": ln, "latex": lt, "fact_ids": [f] if f else [],
                             "include": keep is None or ln in keep} for ln, f, lt in zip(s["lines"], fids, texs)]
        else:
            out["lines"] = []
        sections.append(out)
    content = {"contact": contact, "sections": sections, "master_resume_id": master_id, "generated_at": now(),
               "tex": {"preamble": tex["preamble"], "header": tex["header"]},
               "ai": {k: plan.get(k) for k in ("source", "summary", "notes", "questions", "keywords_missing", "rejected")},
               "excluded_unconfirmed": 0}
    return content, changes


# ---------------------------------------------------------------------------
# Fit to the page target
# ---------------------------------------------------------------------------

def _copy(c: dict) -> dict:
    return json.loads(json.dumps(c))


def _pdf_pages(content: dict, td: Path, n: list[int]) -> int:
    from .render import pdf_pages, resume_pdf
    n[0] += 1
    return pdf_pages(resume_pdf(content, td / f"fit-{n[0]}.pdf"))


def fit_tex(content: dict, target: int = 1) -> tuple[dict, list[dict]]:
    """Leave out the lowest-ranked bullets until the compiled resume fits `target` pages, keeping as
    many bullets as fit. Education bullets, bullets you re-checked and each experience entry's best
    bullet are never cut. A project left with no bullets is left out."""
    base = _copy(content)
    for s in base["sections"]:  # start from what the plan (or you) selected
        for e in s.get("entries", []) or []:
            if e.pop("fit_cut", False):
                e["include"] = True
            for b in e["bullets"]:
                if b.pop("fit_cut", False):
                    b["include"] = True
    protected, cands = set(), []
    for si, s in enumerate(base["sections"]):
        for ei, e in enumerate(s.get("entries", []) or []):
            if not e.get("include", True):
                continue
            inc = [(bi, b) for bi, b in enumerate(e["bullets"]) if b.get("include")]
            for bi, b in inc:
                key = (si, ei, bi)
                if s["kind"] == "education" or b.get("keep"):
                    protected.add(key)
                else:
                    cands.append((b.get("rank", 999), key))
            if s["kind"] == "experience" and inc:
                best = min(inc, key=lambda x: x[1].get("rank", 999))[0]
                protected.add((si, ei, best))
    cands = sorted([c for c in cands if c[1] not in protected])

    def trial(k: int) -> dict:
        c = _copy(base)
        keep = protected | {key for _, key in cands[:k]}
        for si, s in enumerate(c["sections"]):
            for ei, e in enumerate(s.get("entries", []) or []):
                if not e.get("include", True):
                    continue
                any_on = False
                for bi, b in enumerate(e["bullets"]):
                    if b.get("include") and (si, ei, bi) not in keep:
                        b["include"], b["fit_cut"] = False, True
                    any_on = any_on or b.get("include")
                on = [b for b in e["bullets"] if b.get("include")]
                planned = [b for b in e["bullets"] if b.get("include") or b.get("fit_cut")]
                if s["kind"] == "projects" and len(on) == 1 and len(planned) >= 2 and not any(b.get("keep") for b in on):
                    on[0]["include"], on[0]["fit_cut"] = False, True  # a lone bullet reads as filler: drop the project
                    any_on = False
                if not any_on and s["kind"] not in ("education", "experience"):
                    e["include"], e["fit_cut"] = False, True
        return c

    renders = [0]
    heading_changes = fix_heading_overflow(base)
    with tempfile.TemporaryDirectory() as tmp:
        td = Path(tmp)
        total = len(cands)
        start_pages = _pdf_pages(base, td, renders)
        if start_pages <= target:
            k, ok = total, True
        elif _pdf_pages(trial(0), td, renders) > target:
            k, ok = 0, False
        else:
            lo, hi = 0, total  # invariant: lo fits, hi doesn't
            while hi - lo > 1:
                mid = (lo + hi) // 2
                if _pdf_pages(trial(mid), td, renders) <= target:
                    lo = mid
                else:
                    hi = mid
            k, ok = lo, True
        out = trial(k)
        pdf = td / "final.pdf"
        from .render import pdf_pages, resume_pdf
        resume_pdf(out, pdf)
        pages = pdf_pages(pdf)
        from .texresume import page_fill
        fill = page_fill(pdf)
        annotate_measured(out, pdf)
    changes = list(heading_changes)
    for s in out["sections"]:
        for e in s.get("entries", []) or []:
            if e.get("fit_cut") and not e.get("include", True):
                changes.append({"type": "fit_cut", "where": e.get("title") or "", "before": "Whole entry", "after": "",
                                "fact_ids": [f for b in e["bullets"] for f in b["fact_ids"]],
                                "reason": f"Left out to fit {target} page{'s' if target != 1 else ''} (fewer than two of its "
                                          "bullets fit). Re-check “include entry” in the editor to restore it."})
    for _, (si, ei, bi) in cands[k:]:
        e = out["sections"][si]["entries"][ei]
        b = e["bullets"][bi]
        changes.append({"type": "fit_cut", "where": " — ".join(x for x in (e.get("title"), e.get("org")) if x),
                        "before": b["text"], "after": "", "fact_ids": b["fact_ids"],
                        "reason": f"Lowest-ranked bullet left out to fit {target} page{'s' if target != 1 else ''}. "
                                  "Re-check it in the editor to restore it."})
    if not ok:
        changes.append({"type": "fit_incomplete", "before": "", "after": "",
                        "reason": f"Still {pages} pages with only the protected bullets (target {target}). Uncheck entries or "
                                  "shorten bullets yourself."})
    out["page_fit"] = {"target": target, "source": "page target", "start_pages": start_pages, "pages": pages, "ok": ok,
                       "cuts": total - k, "fill": round(fill, 3), "layout": "latex", "stale": False}
    return out, changes


def shown_bullets(content: dict) -> list[tuple[dict, dict, dict]]:
    """(section, entry, bullet) in the order they appear in the compiled PDF."""
    out = []
    for s in content.get("sections", []):
        for e in s.get("entries", []) or []:
            if not e.get("include", True):
                continue
            if not any(b.get("include") for b in e["bullets"]) and s.get("kind") not in ("education", "experience"):
                continue
            out += [(s, e, b) for b in e["bullets"] if b.get("include")]
    return out


def annotate_measured(content: dict, pdf: Path) -> None:
    """Replace the estimated length notes with what the compiled PDF shows."""
    from .texresume import pdf_measure
    try:
        m = pdf_measure(pdf)
    except Exception:
        return
    shown = shown_bullets(content)
    if len(m["bullets"]) != len(shown):
        return  # template draws bullets differently; keep the estimates
    for (s, e, b), mb in zip(shown, m["bullets"]):
        b["notes"] = [n for n in b.get("notes", []) if n["code"] not in ("too_long", "widow")]
        b["lines"], b["last_fill"] = mb["lines"], mb["last_fill"]
        if s["kind"] == "education":
            continue
        if mb["lines"] > MAX_BULLET_LINES:
            b["notes"].append({"code": "too_long", "severity": "warn",
                               "message": f"Runs to {mb['lines']} lines in the PDF. Keep bullets to 1–2 lines."})
        elif mb["lines"] > 1 and mb["last_fill"] < 0.3:
            words = len(re.findall(r"\S+", b["text"])) - 1
            b["notes"].append({"code": "widow", "severity": "warn",
                               "message": f"Its last line is only {int(mb['last_fill'] * 100)}% full in the PDF. Trim a few words "
                                          "so it fits on one line, or add detail to fill the second."})
    content.setdefault("ai", {})["overflow"] = m["overflow"]


def fix_heading_overflow(content: dict, max_steps: int = 8) -> list[dict]:
    """Project headings are one unbreakable line in the template. If one runs past the right margin,
    drop stack items from the end (then fall back to the original title) until it fits."""
    from .render import resume_pdf
    from .texresume import pdf_measure, split_list
    changes = []
    with tempfile.TemporaryDirectory() as tmp:
        for step in range(max_steps):
            pdf = resume_pdf(content, Path(tmp) / f"h{step}.pdf")
            try:
                over = pdf_measure(pdf)["overflow"]
            except Exception:
                return changes
            if not over:
                return changes
            fixed = False
            for o in over:
                squashed = re.sub(r"\s+", "", o["text"])
                for s in content["sections"]:
                    for e in s.get("entries", []) or []:
                        t = e.get("tex") or {}
                        if t.get("macro") != "resumeProjectHeading" or not e.get("include", True):
                            continue
                        if not squashed.startswith(re.sub(r"\s+", "", e.get("title") or "")[:25]):
                            continue
                        items = split_list(t.get("stack") or "")
                        before = f"{e['title']} | {t.get('stack')}"
                        if len(items) > 2:
                            t["stack"] = ", ".join(items[:-1])
                        elif e["title"] != t.get("orig_title"):
                            e["title"] = t["orig_title"]
                        else:
                            continue
                        changes.append({"type": "heading_trimmed", "where": e["title"], "before": before,
                                        "after": f"{e['title']} | {t['stack']}",
                                        "reason": "The heading ran past the right margin; shortened to fit on one line."})
                        fixed = True
            if not fixed:
                return changes
    return changes


# ---------------------------------------------------------------------------
# Polish: rewrite only bullets the PDF shows are too long or end in a widow
# ---------------------------------------------------------------------------

POLISH_RULES = """These resume bullets render badly in the compiled one-page PDF. Rewrite each one so it fills its lines cleanly:
either fit on ONE line (at most the "one line" character count) or fill TWO full lines (between the two-line counts).
Prefer one line if the bullet loses nothing important; otherwise fill two lines.

Keep every number and the meaning exactly. Use only facts from the bullet's sources: no new numbers, tools or claims.
Start with a strong past-tense action verb (present tense only for ongoing work). Bold the 1-2 key metrics with **double asterisks**.
Don't reuse these opening verbs, which other bullets already use: {verbs}

Reply with ONLY a JSON object: {{"bullets": [{{"key": "b-1-0-2", "text": "rewritten bullet"}}]}}"""


def _flagged(content: dict) -> list[tuple[str, dict, dict, dict]]:
    out = []
    for si, s in enumerate(content.get("sections", [])):
        for ei, e in enumerate(s.get("entries", []) or []):
            for bi, b in enumerate(e["bullets"]):
                if e.get("include", True) and b.get("include") and any(n["code"] in ("widow", "too_long") for n in b.get("notes", [])):
                    out.append((f"b-{si}-{ei}-{bi}", s, e, b))
    return out


def polish_prompt(content: dict, tex: dict) -> str | None:
    from .rubric import first_word
    flagged = _flagged(content)
    if not flagged:
        return None
    srcs_by_entry = {e["id"]: entry_sources(e) for _, e in iter_entries(tex)}
    verbs = sorted({first_word(b["text"]) for _, _, b in shown_bullets(content)} - {""})
    out = [POLISH_RULES.format(verbs=", ".join(verbs)), ""]
    for key, s, e, b in flagged:
        srcs = srcs_by_entry.get((e.get("tex") or {}).get("id"), {})
        n = max(1, b.get("lines") or 2)
        per_line = max(60, int(len(b["text"]) / max(1.0, n - 1 + (b.get("last_fill") or 0.15))))
        out.append(f"[{key}] ({e.get('title')}) currently {n} lines: {_fmt_bold(b['text'], b.get('bold'))}")
        out.append(f"    one line: at most {int(per_line * 0.95)} characters; two full lines: {int(per_line * 1.8)}-{int(per_line * 1.97)} characters")
        for sid in b.get("sources") or []:
            if sid in srcs:
                out.append(f"    source: {srcs[sid]['text']}")
    return "\n".join(out) + "\n"


def apply_polish(content: dict, tex: dict, reply: str, avoid: list[str]) -> tuple[dict, list[dict]]:
    """Apply polished wordings that pass the same grounding checks; others are left as they were."""
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", (reply or "").strip(), flags=re.I | re.M)
    a, z = t.find("{"), t.rfind("}")
    try:
        rows = json.loads(t[a:z + 1]).get("bullets") or []
    except (ValueError, AttributeError):
        raise TailorTexError("The polish reply isn't valid JSON.")
    c = _copy(content)
    flagged = {k: (s, e, b) for k, s, e, b in _flagged(c)}
    srcs_by_entry = {e["id"]: (e, entry_sources(e)) for _, e in iter_entries(tex)}
    changes = []
    for r in rows:
        if not isinstance(r, dict) or str(r.get("key")) not in flagged:
            continue
        s, e, b = flagged[str(r["key"])]
        me, srcs = srcs_by_entry.get((e.get("tex") or {}).get("id"), (None, {}))
        if me is None:
            continue
        text, bold = split_bold(r.get("text"))
        src_texts = [srcs[i]["text"] for i in b.get("sources") or [] if i in srcs] + [b["text"]]
        context = " ".join([me.get("title") or "", me.get("org") or "", me.get("stack") or "", (e.get("tex") or {}).get("stack") or ""])
        probs = grounding(text, src_texts, context, me.get("blocked_numbers"))
        if not text or probs or text == b["text"]:
            continue
        changes.append({"type": "ai_polish", "where": e.get("title") or "", "before": b["text"], "after": text,
                        "fact_ids": b["fact_ids"], "reason": "Reworded to fill its lines cleanly in the PDF (same facts)."})
        b.update(text=text, bold=[x for x in bold if x in text], latex=None, edited=True,
                 notes=bullet_rules(text, s["kind"], avoid))
    return c, changes


# ---------------------------------------------------------------------------
# Keyword coverage (ATS)
# ---------------------------------------------------------------------------

def keyword_report(content: dict, parsed: dict, tex: dict | None) -> dict:
    from .render import resume_lines
    from .jd import term_display
    jd = (parsed or {}).get("terms", {}) or {}
    ess = set((parsed or {}).get("essential_terms") or [])
    have = set(find_terms("\n".join(resume_lines(content)), strict=False))
    master_text = []
    if tex:
        for s in tex.get("sections", []):
            for e in s.get("entries", []) or []:
                master_text += [b["text"] for b in e["bullets"]] + [a["text"] for a in e["alternates"]] + [e.get("stack") or ""]
            for g in s.get("groups", []) or []:
                master_text += g["items"]
    in_master = set(find_terms("\n".join(master_text), strict=False))
    rows = []
    for canon, surface in jd.items():
        status = "covered" if canon in have else ("available" if canon in in_master else "missing")
        rows.append({"term": term_display(canon, jd), "essential": canon in ess, "status": status})
    rows.sort(key=lambda r: ({"covered": 1, "available": 0, "missing": 2}[r["status"]], not r["essential"], r["term"].lower()))
    total = [r for r in rows if r["status"] != "missing"]
    covered = [r for r in total if r["status"] == "covered"]
    ess_total = [r for r in total if r["essential"]]
    ess_cov = [r for r in ess_total if r["status"] == "covered"]
    return {"rows": rows, "covered": len(covered), "supportable": len(total),
            "essential_covered": len(ess_cov), "essential_supportable": len(ess_total),
            "missing": [r["term"] for r in rows if r["status"] == "missing"]}


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------

def _contact(db: DB, tex: dict) -> dict:
    from .profile import get_profile
    p = get_profile(db)
    mc = tex.get("contact", {})
    return {"name": p.get("full_name") or mc.get("name", ""), "email": p.get("email") or mc.get("email", ""),
            "phone": p.get("phone") or mc.get("phone", ""), "location": p.get("location") or mc.get("location", ""),
            "links": p.get("links_list") or mc.get("links", [])}


def build_version(db: DB, cfg, app_id: int, plan: dict | None = None, origin: str = "generated", polish_fn=None) -> int:
    """Turn a plan (AI or no-AI) into a fitted resume version. With polish_fn (a function that sends a
    prompt to Claude and returns the reply), bullets the PDF shows as widows or overlong get one rewrite pass."""
    from .profile import current_master, get_preferences
    from .tailor import save_version
    master = current_master(db)
    tex = master_tex(master)
    if not tex:
        raise TailorTexError("Your master resume isn't a LaTeX file.")
    job = db.one("SELECT j.* FROM jobs j JOIN applications a ON a.job_id = j.id WHERE a.id = ?", app_id)
    parsed = jload(job["parsed"], {})
    avoid = get_preferences(db)["avoid_words"]
    plan = plan or heuristic_plan(tex, parsed)
    content, changes = plan_to_content(tex, plan, _contact(db, tex), avoid, master["id"])
    content["job_id"] = job["id"]
    content, fit_changes = fit_tex(content, page_target(cfg))
    if polish_fn:
        content, more = polish(content, tex, avoid, polish_fn, page_target(cfg))
        if more is not None:
            fit_changes = more
    changes += fit_changes
    content["ai"]["verb_notes"] = page_verb_notes(content)
    vid = save_version(db, app_id, content, changes, origin)
    for q in (plan.get("questions") or []):
        if not db.one("SELECT id FROM questions WHERE application_id = ? AND kind = 'ai' AND prompt = ?", app_id, q):
            db.run("INSERT INTO questions (application_id, fact_id, kind, prompt, context, status, created_at) VALUES (?,?,?,?,?,?,?)",
                   app_id, None, "ai", q, "AI tailoring", "open", now())
    return vid


def polish(content: dict, tex: dict, avoid: list[str], ask, target: int) -> tuple[dict, list[dict] | None]:
    """One rewrite pass over flagged bullets, then refit. Returns (content, polish+fit changes) or (content, None)."""
    prompt = polish_prompt(content, tex)
    if not prompt:
        return content, None
    try:
        reply = ask(prompt)
        polished, ch = apply_polish(content, tex, reply, avoid)
    except Exception:  # polishing is optional; keep the fitted version
        return content, None
    if not ch:
        return content, None
    refit, fit_ch = fit_tex(polished, target)
    return refit, ch + fit_ch


def repolish_version(db: DB, cfg, app_id: int, reply: str | None = None, ask=None) -> int | None:
    """Polish the current version from a pasted reply (or by asking Claude), as a new version."""
    from .profile import current_master, get_preferences
    from .tailor import current_version, save_version
    cur = current_version(db, app_id)
    tex = master_tex(current_master(db))
    if not cur or not tex or not cur["content"].get("tex"):
        return None
    avoid = get_preferences(db)["avoid_words"]
    if reply is not None:
        polished, ch = apply_polish(cur["content"], tex, reply, avoid)
        if not ch:
            return None
        content, fit_ch = fit_tex(polished, page_target(cfg))
    else:
        content, more = polish(cur["content"], tex, avoid, ask, page_target(cfg))
        if more is None:
            return None
        ch, fit_ch = more, []
    content.setdefault("ai", {})["verb_notes"] = page_verb_notes(content)
    kept = [c for c in cur["changes"] if c.get("type") not in ("fit_cut", "fit_incomplete", "heading_trimmed")]
    return save_version(db, app_id, content, kept + ch + fit_ch, "AI polish")


def ingest_reply(db: DB, cfg, app_id: int, reply: str, source: str) -> dict:
    from .profile import current_master, get_preferences
    tex = master_tex(current_master(db))
    if not tex:
        raise TailorTexError("Upload your master resume as a .tex file to use AI tailoring.")
    plan = validate_plan(tex, parse_reply(reply), get_preferences(db)["avoid_words"])
    plan["source"] = source
    vid = build_version(db, cfg, app_id, plan, origin=f"AI tailor ({source})")
    n = sum(len(pe["bullets"]) for pe in plan["entries"])
    return {"version_id": vid, "bullets": n, "rejected": len(plan["rejected"])}


def claude_code_asker(cfg, runner=None):
    from .airewrite import RewriteError, run_claude_code

    def ask(prompt: str) -> str:
        try:
            return run_claude_code(cfg, prompt, runner)
        except RewriteError as e:
            raise TailorTexError(str(e))
    return ask


def api_asker(cfg, transport=None):
    from .llm import LLMUnavailable, _call

    def ask(prompt: str) -> str:
        try:
            return _call(cfg, "Reply with only the JSON object requested.", prompt, 8000, transport)
        except LLMUnavailable as e:
            raise TailorTexError(str(e))
    return ask


def tailor_with(db: DB, cfg, app_id: int, ask, source: str) -> dict:
    """Full AI tailoring: plan, check, compile, fit, then one polish pass on flagged bullets."""
    from .profile import current_master, get_preferences
    tex = master_tex(current_master(db))
    if not tex:
        raise TailorTexError("Upload your master resume as a .tex file to use AI tailoring.")
    reply = ask(build_prompt(db, cfg, app_id))
    plan = validate_plan(tex, parse_reply(reply), get_preferences(db)["avoid_words"])
    plan["source"] = source
    vid = build_version(db, cfg, app_id, plan, origin=f"AI tailor ({source})", polish_fn=ask)
    return {"version_id": vid, "bullets": sum(len(pe["bullets"]) for pe in plan["entries"]), "rejected": len(plan["rejected"])}


def tailor_with_claude_code(db: DB, cfg, app_id: int, runner=None) -> dict:
    return tailor_with(db, cfg, app_id, claude_code_asker(cfg, runner), "claude_code")


def tailor_with_api(db: DB, cfg, app_id: int, transport=None) -> dict:
    return tailor_with(db, cfg, app_id, api_asker(cfg, transport), "api")
