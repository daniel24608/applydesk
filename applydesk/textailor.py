"""Tailor a LaTeX master resume to one job posting, on one page, in the master's own format.

The AI does the editorial work: it picks the entries and bullets that prove the posting's
requirements, chooses among your alternate wordings, rewrites bullets to the rules below, orders
skills and coursework, and ranks every bullet. Code then enforces what must be true:

  * every bullet traces to bullets or alternates of the same entry in your master (its sources);
  * no tool or skill your master never shows anywhere; no changed or RETIRED/blocked number;
  * no leadership wording the sources don't state; team attribution kept; avoid-listed words refused;
  * titles, organizations and dates unchanged (except heading variants your master lists);
  * skills and coursework only from the master.

A bullet the fact checks question keeps the AI wording and is flagged for you to review. The result is
compiled with your preamble and fitted to the page target by leaving out the lowest-ranked bullets,
so the page ends up full but never over. Without an AI reply, a keyword-relevance selection of your
master's primary bullets is used instead.
"""
from __future__ import annotations

import json
import re
import tempfile
from dataclasses import dataclass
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
IRREGULAR_PAST = {"caught", "sped", "froze", "laid", "sent", "split", "read", "held", "led", "built", "ran", "cut", "won", "wrote", "made", "drove", "kept", "set", "grew", "took", "found",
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

RULES = """You are a senior technical recruiter and resume writer. Tailor the candidate's MASTER resume (below) to ONE job posting. Your output becomes a resume targeted to {pages} page(s). Use the master as evidence for every claim, including tools, titles, responsibilities and numbers.

The resume must survive three readers: (1) the ATS parser and its keyword ranking, (2) a recruiter's 7-second skim of the bold titles, technologies and numbers, (3) an engineer who will ask the candidate to defend every noun, number and acronym on it.

SELECTION (halo effect: the strongest, most relevant evidence goes where it's seen first)
0. Before choosing anything, find the candidate's one craft for this role: the thing they demonstrably do better than a typical applicant, shown in at least two different entries of the master (for example: catching a model's wrong output and building the check that stops it; diagnosing a failure to its root cause; taking a tool from requirements to people using it). Pick the craft that this posting's work needs most. Then make the page argue for it: every entry that has evidence of the craft shows that evidence among its bullets, with its bold phrase on the finding or decision; entries with no evidence of it and little relevance to the posting get one bullet or are left out. Order the bullets of each entry separately: lead each role or project with its strongest accomplishment for this posting. The result comes first when it is credible and easy to interpret alone (a time saving with its before and after). When the reader has to know what was built or what the candidate owned before the result means anything, put that first. The first bullet must be readable at skim speed, so a dense mechanism sentence is never the opener of a work-experience entry. Never name the craft in a headline, summary or label, and never bend a bullet's facts to fit it: the reader should see the same strength two or three times and draw the conclusion alone. State the craft and the bullets that carry it in "angle".
1. Choose entries and bullets that prove the posting's required qualifications first, then preferred ones. The posting's responsibilities count as much as its qualifications list: when they ask for testing, deploying, operating or securing production code, or for working with customers or end users, the page must show the master's evidence for each (automated tests, CI/CD, monitoring and alerts, release process, requirements and feedback from users). Real work experience carries that evidence best, so the most relevant role takes its full 4 bullets before any project beyond the third appears, and a project that proves none of the posting's responsibilities is the first thing cut. Rank a bullet that is the page's only evidence for a responsibility above a second bullet on a project. Drop entries that don't help this job. A typical page: Education, relevant work/research experience (2-3 bullets each, up to 4 for the single most relevant role), the 2-4 most relevant projects, Skills.
1a. Depth beats breadth. The one or two entries that best prove this job get 3 bullets each (what was built, the hardest problem or decision, the result) before a weaker project gets a second bullet or a marginal project gets onto the page. A third bullet that shows judgment on the strongest project is worth more than a fourth project with one generic bullet.
2. Keep work and research experience in the master's order. Order projects by relevance, most relevant first. Prefer independent, deployed or research projects over routine course assignments. Within an entry, put the bullet most relevant to this posting first. The program keeps your order and your ranks, so they decide what a recruiter sees first and what survives the page fit.
2a. Rank by proof, not by vocabulary: a measured result that demonstrates one of the posting's responsibilities outranks a bullet that only names a matching tool. A deployed or real-user result from a job outranks a comparable project result. When the posting is vague or names no stack, lead with production impact and then show distinct engineering outcomes (for example debugging, reliability, testing, delivery to users), drawn first from the entries you are showing in depth.
2b. One result appears once on the page. Never use two wordings of the same result, and never cite a primary bullet and its alternate in separate bullets. Every bullet must stand on its own: if it refers to something another bullet introduces ("each edit", "the pipeline"), name the thing or keep the two together with the introducing bullet ranked higher.
2c. Show judgment, not just output. The engineer reading this page looks for evidence the candidate understood the problem. Search each entry's primary bullets AND alternates for a diagnosis (what was traced to what), a design choice with its reason, a trade-off, a comparison against a baseline or a simpler method, or a bug found and fixed. When an entry's sources hold one, at least one of its bullets must carry it, in concrete technical terms taken from the sources, and it outranks a bullet that only reports a count.
2d. Outcome or activity count: a result is something that changed or was shown (time saved, throughput, accuracy against a baseline, errors caught, a decision supported). The number of tests, checks, API calls, stopping conditions or evaluation scenarios is the size of the work, not its result. Use such a count only as supporting scale inside a bullet about something else, never as the bullet's lead, never in bold, and at most once per entry.
3. Supply about 15% MORE bullets than fit and give every bullet a global "rank" (1 = most important on the page). The program compiles the PDF and removes the highest ranks until it fits exactly {pages} page(s). One page holds roughly 16-20 two-line bullets with this template. A project left with a single bullet after that cut is dropped whole, even if that bullet ranked high, unless it is the only proof of a required skill. So commit to each project you include: rank its second bullet right after its first (within the first 12 ranks), or give the project one bullet only when that bullet proves a required skill nothing else on the page shows.

ATS KEYWORDS
4. Exact job title: the posting's title is "{core_title}". {title_rule}
5. Mirror the posting's exact wording for skills, tools and concepts when the sources support it (posting says "model serving", source says "served via FastAPI" -> "model serving via FastAPI").
6. Every required term the master supports must appear twice: once in Skills, spelled the way the posting spells it, and once inside a bullet that shows it in use. Give each supported required qualification its strongest example. Keep distinct required qualifications visible before repeating any one skill. Use the Skills section for tools the master lists, and use experience or project bullets to show those tools in context when supported. Everyday tools such as Git, Linux, Bash, Jira can stay in Skills unless the posting specifically asks how they were used.
7. Acronyms: when the posting uses a term that has an acronym, write the full form with the acronym in parentheses the first time it appears on the page, then just the acronym: "machine learning (ML)", "Amazon Web Services (AWS)", "continuous integration/continuous deployment (CI/CD)", "natural language processing (NLP)", "large language models (LLMs)". Never expand acronyms every reader knows and nobody searches by their full form (API, AI, SQL, REST, UI, GPU, CPU, HTML, CSS, JSON, PDF): write them as they are. Expand each other acronym once on the whole page, in the place it costs least; never drop a technical detail to make room for an expansion.
8. Never stuff keywords or list a skill the master doesn't show. A required skill the master can't support goes in keywords_missing.

BULLET RULES
9. Defensible formula: strong past-tense action verb + the system and what the candidate did with which technology + the constraint or scale + the measurable result. Where the sources give the reason for a choice or what made the work hard, say it in a short clause; it is worth more than a second tool name. When the candidate's action caused a measured result, lead with the result: "Cut X by Y% by doing Z" (XYZ form). When the number is an evaluation score or a finding, lead with what was built or decided and end on the number ("Built evaluation harnesses ... that showed a 25% gain"); never write "Measured/Scored/Achieved N by building..." and never credit a score to leading a team. Ongoing work ("In Progress") uses present tense.
10. Write "about 70%", never "~70%" or "∼70%": the tilde prints as a symbol some resume parsers garble. Use numbers explicitly stated in the cited sources and preserve their scope, units and meaning. When the source gives no number, describe the supported outcome, scope or method in words. A number means little without its comparison: when the sources give a before/after, a base rate or a baseline, keep both sides. Never use a number from DO NOT USE.
11. Bold with **double asterisks** the outcome metric(s) first, then at most one technology the posting names and the bullet proves, so a skimming recruiter sees impact before stack. A bullet with a real outcome always has it in bold. Never bold an activity count (rule 2d) or whole clauses. At most 3 bold phrases per bullet.
12. Lines must end near the right margin: one full line (about 95-110 characters) or two full lines (about 190-215 characters). Never a line holding only a few words; never three lines.
13. Builder, not bystander: precise verbs (built, cut, raised, designed, deployed, diagnosed, benchmarked, automated, shipped...). Never Helped, Worked on, Assisted, Participated, Responsible for, Utilized, "demonstrated proficiency" or "proven track record". No first person, filler or clichés.
14. Vary opening verbs: no verb opens more than two bullets on the page, or two bullets in one entry.

TRUTHFULNESS (hard rules: a program checks every bullet and puts the master's wording back when one breaks them)
15. Each bullet lists "sources": ids (B... primary bullets, A... alternate wordings) of the SAME entry whose facts it uses. Use those facts for tools, technologies, responsibilities and numbers. A number, tool or product name that appears nowhere in that entry costs you the bullet, even if another entry or the Skills section has it.
16. Never use anything under DO NOT USE. Never combine numbers the notes say were measured under different conditions.
17. Leadership verbs (led, managed, mentored, owned, spearheaded...) only when the sources say so. Keep team attribution when the sources describe team work.
18. Organizations and dates never change. A job title changes only to one of its HEADING OPTIONS. If a different title would match this posting better and is defensible from the role's bullets (e.g. "Data Engineer" -> "Software Engineer" for a software engineering posting) and the AUTHOR'S NOTES allow it, put it in "title_suggestions"; the candidate decides, so don't apply it yourself.
19. Projects: a project marked "links: GitHub, Demo" prints those links at the right of its heading, where anyone can check the claim, so between two projects of similar relevance prefer the one with links, and keep its title and stack short enough to leave room for them (the title plus stack should stay under about 85 characters). You cannot add, change or remove links. Pick a HEADING/STACK OPTION, or write a clearer project title that keeps the project's own name (the part before " – ", if any) and uses only words its bullets and stack support.
20. Skills: only items in the master's Skills section or project stacks. Keep the category labels, put the posting's skills first in each category, and drop items irrelevant to this role so it reads as a specialist, not a list of everything. Apart from languages and everyday tools, list a skill only when a bullet or project stack on the page shows it in use or the posting asks for it; an interviewer will ask about every one. The posting asks for a skill when it names it or names the kind of thing it is: for "AI-assisted development tools" keep every AI coding tool the master lists (Claude Code, Cursor, Codex...), for "object-oriented design principles" keep Object-Oriented Design, for "cloud technologies" keep the master's cloud platform. A required or basic qualification answered only by a Skills item must still have that item on the page.
21. Coursework: only courses in the master; the 4-6 most relevant, most relevant first (aim for one line).
22. Follow the AUTHOR'S NOTES whenever they apply to this employer or role type. They are the candidate's own instructions.
23. Never use these avoid-listed words: {avoid}

REVIEW BEFORE YOU REPLY (three graders)
24. Draft the whole resume first, then grade that draft as three separate graders. Each reads only the page, as the reader it stands for, and gives a score out of 10 with its reasoning:
   - "ATS screen": the exact job title, the required terms the master supports (in Skills and in a bullet), acronyms, standard sections.
   - "Recruiter skim": what the bold text and the first bullet of each entry say in 7 seconds. Is the impact real, relevant to this posting and easy to see?
   - "Hiring engineer": depth and defensibility. Do the bullets show diagnosis, design choices and trade-offs, with baselines for the numbers? Is every skill, noun and number one the candidate could be questioned on? Are any bullets tool lists or activity counts?
25. Grade strictly: 10 means this grader would change nothing, 7 means competent but forgettable, 5 or below means it would be passed over. Each grader must name the weakest bullet or gap it found. Never raise a score to be encouraging.
26. If any grader scores below 8, revise the draft to fix what that grader named, using only the master's facts, and grade again. Revise at most twice. A weakness the master cannot fix (a required skill it lacks, a result with no baseline) stays in the reasoning and keeps the score down; also put it in notes_for_candidate so the candidate can add the fact.
27. Report the final grades for the resume you return, with "revisions" set to how many times you revised.

Reply with ONLY one JSON object (no markdown fences, no commentary) in exactly this shape:
{{"summary": "one sentence on the angle you took for this posting",
 "entries": [{{"id": "S1E0", "heading": "", "stack": "", "bullets": [{{"sources": ["S1E0B0", "S1E0A2"], "text": "Cut manual entry time by **about 70%** ...", "rank": 1, "why": "short reason"}}]}}],
 "skills": [{{"label": "Languages", "items": ["Python", "C++"]}}],
 "coursework": ["Machine Learning", "Database Systems"],
 "activities": {{"S5": ["Member, ..."]}},
 "title_suggestions": [{{"id": "S1E0", "title": "Software Engineer", "why": "short reason"}}],
 "keywords_covered": ["..."],
 "keywords_missing": ["required skills the master can't support"],
 "notes_for_candidate": ["short, specific notes, e.g. a gap to fill or a project link worth adding"],
 "questions": ["a question whose answer would make a bullet stronger (only if useful)"],
 "grades": [{{"grader": "ATS screen", "score": 8, "reasoning": "two or three sentences", "weakest": "the weakest bullet or gap"}},
            {{"grader": "Recruiter skim", "score": 8, "reasoning": "...", "weakest": "..."}},
            {{"grader": "Hiring engineer", "score": 7, "reasoning": "...", "weakest": "..."}}],
 "revisions": 1}}
List entries in the order they should appear. Leave "heading"/"stack" empty to keep the current ones. Omit an entry to leave it off the resume. Omit "activities" to keep that section as is, or give an empty list to drop it."""


# ---------------------------------------------------------------------------
# Job title, acronyms, keyword frequency
# ---------------------------------------------------------------------------

def core_title(title: str) -> str:
    """'Software Engineer, New Grad (2027)' -> 'Software Engineer'. Keeps 'Intern' and seniority words."""
    t = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", title or "")
    t = re.sub(r"^[\s#*•·|:\-–—]+", "", t)  # job boards prefix titles with tags and bullets: "#Engineer, ..."
    t = re.split(r"\s[-–—|:]\s|,|\s/\s", t)[0]
    t = re.sub(r"\b(I{1,3}|IV|L\d|\d{4})\b", " ", t)
    return re.sub(r"\s+", " ", t).strip(" -–")


def title_in(text: str, title: str) -> bool:
    ct = norm(title).strip()
    return bool(ct) and (" " + ct + " ") in (" " + norm(text) + " ")


def master_titles(tex: dict) -> list[str]:
    out = []
    for _, e in iter_entries(tex):
        if e.get("macro") == "resumeSubheading":
            out.append(e["title"])
            out += [o["title"] for o in e.get("heading_options", []) if o.get("title")]
    return out


ACRONYMS = [("AWS", "Amazon Web Services"), ("GCP", "Google Cloud Platform"), ("ML", "machine learning"),
            ("NLP", "natural language processing"), ("LLMs", "large language models"), ("LLM", "large language model"),
            ("CI/CD", "continuous integration/continuous deployment"),
            ("RAG", "retrieval-augmented generation"), ("ETL", "extract, transform, load"),
            ("OOP", "object-oriented programming"), ("CV", "computer vision"), ("SWE", "software engineering")]


def _has_acr(text: str, acr: str) -> bool:
    return bool(re.search(r"(?<![A-Za-z0-9])" + re.escape(acr) + r"(?![A-Za-z0-9])", text or ""))


def _has_full(text: str, full: str) -> bool:
    pat = re.escape(full.lower()).replace(r"\ ", r"[\s\-]+").replace("/", "[/ ]")
    return bool(re.search(r"(?<![a-z])" + pat, (text or "").lower()))


def acronym_pairs(posting: str, resume: str) -> list[dict]:
    """Acronym/full-form pairs the posting uses, and whether the resume carries both forms."""
    out, seen = [], set()
    for acr, full in ACRONYMS:
        if full.lower() in seen or acr in ("CV", "SWE"):
            continue
        in_post = _has_acr(posting, acr) or _has_full(posting, full)
        if not in_post:
            continue
        a, f = _has_acr(resume, acr), _has_full(resume, full)
        if not a and not f:
            continue  # not on the resume at all: that's a keyword question, not an acronym one
        seen.add(full.lower())
        out.append({"acronym": acr, "full": full, "ok": a and f, "missing": "" if a and f else (full if a else acr)})
    return out


def expand_skill_acronyms(content: dict, posting: str) -> list[dict]:
    """Write a Skills item as 'Full form (ACR)' when the posting uses the term and the page only has one form."""
    from .render import resume_lines
    text = "\n".join(resume_lines(content))
    changes = []
    for pair in acronym_pairs(posting, text):
        if pair["ok"]:
            continue
        acr, full = pair["acronym"], pair["full"]
        for s in content.get("sections", []):
            for g in s.get("skills", []) or []:
                for it in g["items"]:
                    if it["text"] in (acr, full) or norm(it["text"]) in (norm(acr), norm(full)):
                        before = it["text"]
                        it["text"] = f"{full[:1].upper() + full[1:]} ({acr})"
                        changes.append({"type": "acronym", "where": g.get("label") or "Skills", "before": before,
                                        "after": it["text"], "reason": "ATS search may use either form; the posting uses this "
                                                                       "term, so both the full name and the acronym are on the page."})
                        break
                else:
                    continue
                break
    return changes


def count_term(text: str, canon: str) -> int:
    from .textutil import VARIANT_TO_CANON
    variants = {v for v, c in VARIANT_TO_CANON.items() if c == canon} | {canon}
    low = " " + norm(text) + " "
    return sum(low.count(" " + v + " ") + low.count(" " + v + "s ") for v in variants if len(v) > 1)


def resume_filename(name: str, job_title: str, ext: str = "pdf", year: int | None = None) -> str:
    """First_Last_Role_Year.pdf: the name a recruiter downloads and an ATS indexes."""
    from datetime import date
    def part(x):
        words = (w.lstrip("#+") for w in re.sub(r"[^A-Za-z0-9+#]+", " ", x or "").split())  # keeps C++ and C#
        return "_".join(w for w in words if w)
    pieces = [part(name) or "Resume", part(core_title(job_title)), str(year or date.today().year)]
    return "_".join(p for p in pieces if p) + "." + ext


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
                               + (f" | {e['end_date']}" if e.get("end_date") else "")
                               + (" | links: " + ", ".join(l["label"] for l in e["links"]) if e.get("links") else ""))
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
    ct = core_title(job.get("title") or "") or "the posting's title"
    have = [t for t in master_titles(tex) if title_in(t, ct)]
    if have:
        rule = f'It already appears in an entry title or heading option ("{have[0]}"); prefer that option.'
    else:
        rule = ("It isn't in any entry title. Don't add a headline, summary or any other line under the name; the header "
                'stays exactly as the template has it. If a job entry honestly supports a closer title, propose it in '
                '"title_suggestions".')
    out = [RULES.format(pages=pages, avoid=", ".join(avoid) or "(none)", core_title=ct, title_rule=rule), ""]
    known = (job.get("company") or "") not in ("", "Unknown company")
    out.append(f"JOB POSTING: {job.get('title') or ''}" + (f" at {job['company']}" if known else
               " (employer not detected: read its name from the posting before applying the AUTHOR'S NOTES)"))
    ess = ", ".join(sorted(set((parsed or {}).get("essential_terms") or [])))
    pre = ", ".join(sorted(set((parsed or {}).get("preferred_terms") or [])))
    if ess:
        out.append("Key required terms detected: " + ess)
    if pre:
        out.append("Preferred terms detected: " + pre)
    out.append("----- POSTING TEXT -----")
    posting = (job.get("description") or "").strip()
    out.append(posting[:30000])
    if len(posting) > 30000:
        out.append("[The posting continues; the rest was cut for length.]")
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
              "attention to detail", "time management", "stakeholder management", "teamwork", "presentation",
              "operations"}  # "monitored operations" mirrors a posting's wording; it names no tool to verify


_UNIT_NUM = (r"[~≈]?\s?(\d[\d,]*(?:\.\d+)?)\s?(%|x|×|[KkMmBb](?![A-Za-z])|ns|ms|µs|us|pp|seconds?|secs?|minutes?|mins?|"
             r"hours?|hrs?|days?|weeks?|months?|years?|users?|customers?|requests?|records?|rows?|tests?|stores?|teams?|people)")


def changed_numbers(text: str, src_texts: list[str]) -> list[str]:
    """A stated figure replaced by a different one in the same phrase: 'by ~70% across' -> 'by ~85% across'."""
    out = []
    for src in src_texts:
        for m in re.finditer(r"([A-Za-z]+)\W+" + _UNIT_NUM + r"(?=(?:\W+([A-Za-z]+))?)", src):
            prev, val, unit, nxt = m.group(1), m.group(2).replace(",", ""), m.group(3), m.group(4)
            pat = (r"(?i)\b" + re.escape(prev) + r"\W+[~≈]?\s?(\d[\d,]*(?:\.\d+)?)\s?" + re.escape(unit)
                   + (r"\W+" + re.escape(nxt) + r"\b" if nxt else r"(?![A-Za-z])"))
            stated = {mv.group(1).replace(",", "") for t in src_texts for mv in re.finditer(_UNIT_NUM, t) if mv.group(2) == unit}
            for mm in re.finditer(pat, text):
                got = mm.group(1).replace(",", "")
                if got != val and got not in stated:  # reusing another stated figure isn't a change
                    out.append(f"{val}{unit} became {got}{unit}")
    return sorted(set(out))


def estimated_numbers(text: str, src_texts: list[str], context: str = "") -> list[str]:
    """Numbers in the text that aren't in the cited master wording: estimates you must be able to defend."""
    from .texresume import numbers_of
    have = set()
    for t in src_texts + [context]:
        have |= numbers_of(t)
    return sorted(numbers_of(text) - have)


IMPLIES = {"fastapi": {"rest api"}, "flask": {"rest api"}, "django": {"rest api"}, "spring": {"rest api"},
           "node.js": {"rest api"}, "pytorch": {"machine learning", "deep learning"}, "tensorflow": {"machine learning", "deep learning"},
           "scikit-learn": {"machine learning"}, "aws": {"cloud"}, "gcp": {"cloud"}, "azure": {"cloud"},
           "large language models": {"artificial intelligence", "natural language processing"},
           "deep learning": {"machine learning"}, "computer vision": {"machine learning"}, "pytest": {"testing"}}


# Fields a source proves by the models, libraries or tasks it names: a YOLOv4 detector is computer vision
# even if the words "computer vision" never appear.
_FIELD_CUES = {
    "computer vision": r"\b(yolo(v\d+)?|opencv|cv2|torchvision|detectron2?|mediapipe|resnet|efficientnet|vision transformers?|vit"
                       r"|object (detection|tracking)|image (classification|recognition|segmentation|processing)"
                       r"|(semantic|instance) segmentation|facial recognition|face (detection|recognition)|pose estimation"
                       r"|optical character recognition|ocr|bounding box(es)?)\b",
    "natural language processing": r"\b(spacy|nltk|hugging ?face|bert|roberta|word2vec|named entity recognition|ner"
                                   r"|sentiment analysis|text classification|tokeniz(er|ers|ation)|topic model(l)?ing)\b",
    "deep learning": r"\b(keras|neural networks?|cnns?|convolutional|rnns?|lstms?|transformer models?|gans?|yolo(v\d+)?"
                     r"|resnet|bert)\b",
    "statistics": r"\b(bootstrap\w*|propensity|regression|causal inference|hypothesis test\w*|confidence intervals?|p-values?"
                  r"|fixed effects|natural experiments?|bayes(ian)?|a/b test\w*|statistical\w*|data science)\b",
    "machine learning": r"\b(xgboost|lightgbm|catboost|random forests?|gradient boost(ed|ing)|classifiers?"
                        r"|(trained|training|fine-tun(ed|ing)|train) (an? |the |our |custom |\w+ ){0,3}models?)\b",
}


def implied_terms(terms: set, text: str) -> set:
    """Terms a source supports without naming them: FastAPI serves REST APIs, a pipeline is a data pipeline,
    a YOLO detector is computer vision (and so machine learning)."""
    out = set()
    if re.search(r"(?i)\bpipelines?\b", text):
        out.add("data pipelines")
    if re.search(r"(?i)\b(unit tests?|test suite|tests?\b.*coverage)", text):
        out.add("testing")
    out |= {field for field, cue in _FIELD_CUES.items() if re.search("(?i)" + cue, text)}
    while True:  # follow chains: computer vision -> machine learning
        more = set().union(*(IMPLIES.get(t, set()) for t in set(terms) | out)) - out
        if not more:
            return out
        out |= more


def entry_terms(e: dict) -> frozenset[str]:
    """Every skill, tool and field this entry shows: all its bullets, alternate wordings, titles and stacks."""
    text = " . ".join([e.get("title") or "", e.get("org") or "", e.get("stack") or ""]
                      + [(o.get("title") or "") + " " + (o.get("stack") or "") for o in e.get("heading_options", [])]
                      + [b["text"] for b in e["bullets"]] + [a["text"] for a in e.get("alternates", [])])
    terms = set(find_terms(text, strict=False)) | set(find_terms(re.sub(r"(?<=[A-Za-z+#])\d+\b", "", text), strict=False))
    return frozenset(terms | implied_terms(terms, text))


def grounding(text: str, src_texts: list[str], context: str, blocked_numbers: list[str],
              known_terms: frozenset[str] = frozenset()) -> list[str]:
    from .airewrite import TEAM_CUES, _leadership_problems
    from .texresume import numbers_of
    probs = []
    have_nums = set()
    for t in src_texts + [context]:
        have_nums |= numbers_of(t)
    # Numbers from nowhere in the entry are caught by unsupported(). Two more kinds are refused here:
    # numbers you marked RETIRED / don't use, and a figure your master states that the rewrite changes.
    changed = changed_numbers(text, src_texts)
    if changed:
        probs.append("changes a number your master states (" + "; ".join(changed) + ")")
    bad = sorted(numbers_of(text) & set(blocked_numbers or []) - have_nums)
    if bad:
        probs.append("uses retired number(s): " + ", ".join(bad))
    have_terms = set()
    for t in src_texts + [context, re.sub(r"(?<=[A-Za-z+#])\d+\b", "", context)]:  # "C++17" also proves "C++"
        have_terms |= set(find_terms(t, strict=False))
    have_terms |= implied_terms(have_terms, " ".join(src_texts + [context]))
    have_terms |= known_terms  # shown elsewhere in the same entry
    extra_terms = sorted(t for t in set(find_terms(text, strict=True)) - have_terms if t not in SOFT_TERMS)
    if extra_terms:
        probs.append(("skill/tool this entry never shows: " if known_terms else "skill/tool not in the sources: ")
                     + ", ".join(extra_terms))
    probs += _leadership_problems(text, src_texts)
    if TEAM_CUES.search(" ".join(src_texts)) and not TEAM_CUES.search(text) and not re.search(r"(?i)\bled\b.*\bteam\b|\bteam\b", text):
        probs.append("drops the team attribution in the sources")
    return probs


def read_grades(raw: dict) -> dict | None:
    """The three graders' final scores from Claude's reply: {"grades": [...], "revisions": n}, or None."""
    out = []
    for g in raw.get("grades") or []:
        if not isinstance(g, dict):
            continue
        try:
            score = float(g.get("score"))
        except (TypeError, ValueError):
            continue
        score = max(0.0, min(10.0, score))
        out.append({"grader": str(g.get("grader") or "Grader")[:40], "score": int(score) if score == int(score) else round(score, 1),
                    "reasoning": str(g.get("reasoning") or "").strip()[:600], "weakest": str(g.get("weakest") or "").strip()[:300]})
    if not out:
        return None
    try:
        revisions = max(0, min(9, int(raw.get("revisions") or 0)))
    except (TypeError, ValueError):
        revisions = 0
    return {"grades": out[:3], "revisions": revisions}


def validate_plan(tex: dict, raw: dict, avoid: list[str], job_title: str = "") -> dict:
    """Resolve an AI reply against the master. Wording the fact checks question is kept and flagged for review."""
    from .rubric import check_bullet
    entries = {e["id"]: (s, e) for s, e in iter_entries(tex)}
    vocab = master_vocab(tex)
    plan = {"source": "ai", "entries": [], "skills": None, "coursework": None, "lines": None,
            "summary": str(raw.get("summary") or "")[:400],
            "notes": [str(x)[:400] for x in (raw.get("notes_for_candidate") or []) if str(x).strip()][:8],
            "questions": [str(x)[:400] for x in (raw.get("questions") or []) if str(x).strip()][:6],
            "keywords_missing": [str(x)[:60] for x in (raw.get("keywords_missing") or [])][:20],
            "review": read_grades(raw),
            "rejected": [], "flagged": [], "core_title": core_title(job_title)}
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
            if want_s and not s_ok:
                s_ok = trimmed_stack(want_s, e)
            if want_t and not t_ok and norm(want_t) != norm(e["title"]) and e.get("macro") == "resumeProjectHeading":
                probs = project_title_problems(want_t, e)
                if probs:
                    plan["rejected"].append({"where": _entry_label(e), "text": want_t, "problems": probs})
                else:
                    t_ok = want_t
            elif want_t and not t_ok and norm(want_t) != norm(e["title"]):
                plan["rejected"].append({"where": _entry_label(e), "text": want_t,
                                         "problems": ["job titles change only to options in your master (see title suggestions)"]})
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
            probs = grounding(text, src_texts, context, e.get("blocked_numbers"), entry_terms(e))
            probs += [n["message"] for n in check_bullet(text, avoid, "experience") if n["code"] == "avoid_word"]
            try:
                rank = int(rb.get("rank"))
            except (TypeError, ValueError):
                rank = rank_fallback
                rank_fallback += 1
            item = {"sources": ids, "text": text, "bold": [b for b in bold if b in text], "rank": rank,
                    "why": str(rb.get("why") or "")[:300], "problems": probs,
                    "estimated": estimated_numbers(text, src_texts, context)}
            if probs:  # kept as written; you decide whether it's accurate
                plan["flagged"].append({"where": _entry_label(e), "text": text, "problems": probs})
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
    # Title suggestions: shown to you, never applied automatically
    subs = {e["id"]: e for _, e in iter_entries(tex) if e.get("macro") == "resumeSubheading"}
    plan["title_suggestions"] = []
    for ts in raw.get("title_suggestions") or []:
        if not isinstance(ts, dict):
            continue
        e = subs.get(str(ts.get("id") or ""))
        title = re.sub(r"\s+", " ", str(ts.get("title") or "")).strip()
        if e and title and len(title) <= 70 and norm(title) != norm(e["title"]):
            plan["title_suggestions"].append({"id": e["id"], "current": e["title"], "org": e.get("org") or "",
                                              "title": title, "why": str(ts.get("why") or "")[:200]})
    if not plan["entries"]:
        raise TailorTexError("The reply didn't select any entries from your master.")
    return plan


def trimmed_stack(want: str, e: dict) -> str | None:
    """A stack line made only of items this entry's own stack lines list, in any order: 'C++17, ThreadSanitizer'."""
    lines = [e.get("stack") or ""] + [o.get("stack") or "" for o in e.get("heading_options", [])]
    have = {norm(x): x.strip() for ln in lines for x in ln.split(",") if x.strip()}
    items = [have.get(norm(x)) for x in want.split(",") if x.strip()]
    return ", ".join(dict.fromkeys(items)) if items and all(items) else None


def project_title_problems(title: str, e: dict) -> list[str]:
    """A rewritten project title keeps the project's own name and claims nothing its bullets don't."""
    probs = []
    if len(title) > 80:
        probs.append("project title is too long for one line")
    from .textutil import content_tokens
    name = re.split(r"\s[–—-]\s", e.get("title") or "")[0].strip()
    want = content_tokens(name)
    if want and len(want & content_tokens(title)) < max(1, (len(want) + 1) // 2):
        probs.append(f"drops the project's name (“{name}”)")
    srcs = [b["text"] for b in e["bullets"]] + [a["text"] for a in e["alternates"]]
    context = " ".join([e.get("title") or "", e.get("stack") or ""] + [o.get("title", "") + " " + o.get("stack", "")
                                                                         for o in e.get("heading_options", [])])
    probs += grounding(title, srcs, context, e.get("blocked_numbers"))
    return probs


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
            "sources": item["sources"], "why": item.get("why", ""), "flags": list(item.get("problems") or []),
            "estimated": list(item.get("estimated") or []),
            "added": False, "edited": False, "notes": bullet_rules(item["text"], kind, avoid, ongoing),
            "competencies": competencies_of(item["text"]), "responsibility": is_responsibility(item["text"])}


def entry_cap(kind: str, earlier_included: int = 0) -> int:
    """Bullets per entry: up to 4 for the first (most relevant) experience entry, 3 elsewhere; education uncapped."""
    if kind == "education":
        return 0
    if kind == "experience":
        return 4 if earlier_included == 0 else 3
    return 3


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
                                 "stack": stack, "orig_stack": e.get("stack") or "", "orig_title": e["title"],
                                 "links": e.get("links") or []},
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
                        if b["text"] != b["orig_text"] and s["kind"] != "education":
                            est = b.get("estimated") or []
                            changes.append({"type": "ai_rewrite", "where": _entry_label(e),
                                            "before": " + ".join(srcs[i]["text"] for i in item["sources"]),
                                            "after": b["text"], "fact_ids": b["fact_ids"],
                                            "reason": (item.get("why") or "Rewritten for this posting.")
                                            + (" Fact check flagged: " + "; ".join(b["flags"]) + ". Make sure it's accurate."
                                               if b["flags"] else " Checked against the cited master wording.")
                                            + (f" Estimated number(s) not in your master: {', '.join(est)}. Be ready to "
                                               "explain how you'd defend them." if est else "")})
                cap = entry_cap(s["kind"], sum(1 for x in ents if x.get("include")) if s["kind"] == "experience" else 0)
                planned = sorted([b for b in entry["bullets"] if b["include"]], key=lambda b: b.get("rank", 999))
                for b in planned[cap:] if cap else []:
                    b["include"], b["capped"] = False, True
                    changes.append({"type": "trimmed", "where": _entry_label(e), "before": b["text"], "after": "", "fact_ids": b["fact_ids"],
                                    "reason": f"At most {cap} bullets for this entry, so recruiters see the strongest ones. "
                                              "Re-check it in the editor to restore it."})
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
               "ai": {k: plan.get(k) for k in ("source", "summary", "notes", "questions", "keywords_missing", "rejected",
                                                "flagged", "title_suggestions", "review")},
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
    many bullets as fit. Education bullets, bullets you re-checked and each work entry's best
    bullet are protected. Ranked research entries and projects can be left out if no bullet fits."""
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
                    cands.append((*keep_priority(b), key))
            if s["kind"] == "experience" and inc and not e.get("optional_evidence"):
                best = min(inc, key=lambda x: keep_priority(x[1]))[0]
                protected.add((si, ei, best))
    cands = sorted([c for c in cands if c[-1] not in protected])

    def trial(k: int) -> dict:
        c = _copy(base)
        keep = protected | {c[-1] for c in cands[:k]}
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
                if (s["kind"] == "projects" and len(on) == 1 and len(planned) >= 2
                        and not (on[0].get("keep") or on[0].get("required_evidence"))):
                    on[0]["include"], on[0]["fit_cut"] = False, True  # a lone bullet reads as filler: drop the project
                    any_on = False
                if not any_on and (s["kind"] not in ("education", "experience") or e.get("optional_evidence")):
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
    for *_, (si, ei, bi) in cands[k:]:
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
        elif mb["lines"] > 1 and mb["last_fill"] < 0.5:
            b["notes"].append({"code": "widow", "severity": "warn",
                               "message": f"Its last line is only {int(mb['last_fill'] * 100)}% full in the PDF. Trim it to one "
                                          "line or fill out the second so the text block ends near the margin."})
        elif mb["lines"] == 1 and mb["last_fill"] < 0.6:
            b["notes"].append({"code": "widow", "severity": "info",
                               "message": f"Fills only {int(mb['last_fill'] * 100)}% of its line, leaving white space. Add a "
                                          "detail from your master (stack, scale or result) so it reaches the margin."})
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
        per_line = max(60, int(len(b["text"]) / max(0.3, n - 1 + (b.get("last_fill") or 0.15))))
        out.append(f"[{key}] ({e.get('title')}) currently {n} lines: {_fmt_bold(b['text'], b.get('bold'))}")
        out.append(f"    one line: at most {int(per_line * 0.95)} characters; two full lines: {int(per_line * 1.8)}-{int(per_line * 1.97)} characters")
        for sid in b.get("sources") or []:
            if sid in srcs:
                out.append(f"    source: {srcs[sid]['text']}")
    return "\n".join(out) + "\n"


def apply_polish(content: dict, tex: dict, reply: str, avoid: list[str]) -> tuple[dict, list[dict]]:
    """Apply polished wordings, except any that adds a claim the entry doesn't show."""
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
        if not text or text == b["text"]:
            continue
        probs = grounding(text, src_texts[:-1] or src_texts, context, me.get("blocked_numbers"), entry_terms(me))
        if probs or unsupported(text, me):
            continue  # polishing only refits lines: a rewrite that adds a claim is dropped
        est = sorted(set(estimated_numbers(text, src_texts[:-1], context)) - set(estimated_numbers(b["text"], src_texts[:-1], context))
                     | set(b.get("estimated") or []) & set(estimated_numbers(text, src_texts[:-1], context)))
        changes.append({"type": "ai_polish", "where": e.get("title") or "", "before": b["text"], "after": text,
                        "fact_ids": b["fact_ids"], "reason": "Reworded to fill its lines cleanly in the PDF (same facts)."})
        b.update(text=text, bold=[x for x in bold if x in text], latex=None, edited=True, estimated=est, flags=probs,
                 notes=bullet_rules(text, s["kind"], avoid))
    return c, changes


# ---------------------------------------------------------------------------
# Readiness: every rule in one checklist
# ---------------------------------------------------------------------------

def readiness(content: dict, job: dict, parsed: dict, tex: dict | None) -> dict:
    """Check the version against the ATS, recruiter and interviewer rules. Returns the checklist,
    the text an ATS extracts from the PDF (in order), and the file name to upload."""
    from .render import extract_text, extraction_check, resume_lines, resume_pdf
    from .resume_parser import ALL_ACCEPTED
    from .rubric import first_word
    from .textutil import has_metric
    items = []

    def add(label, ok, detail, level="fail"):
        items.append({"label": label, "status": "ok" if ok else level, "detail": detail})

    text = "\n".join(resume_lines(content))
    pf = content.get("page_fit") or {}
    if pf:
        add("One page", pf.get("pages", 9) <= pf.get("target", 1), f"{pf.get('pages')} page(s), target {pf.get('target')}")
        if pf.get("fill"):
            add("Page filled, no big white gaps", pf["fill"] >= 0.9, f"{int(pf['fill'] * 100)}% of the page used", "warn")
    ats_text, extracted_ok = "", None
    with tempfile.TemporaryDirectory() as td:
        try:
            pdf = resume_pdf(content, Path(td) / "r.pdf")
            ats_text = extract_text(pdf)
            if content.get("tex"):
                from .texresume import expected_lines
                lines = expected_lines(content)
            else:
                lines = resume_lines(content)
            ex = extraction_check(pdf, lines)
            extracted_ok = ex["ok"]
            add("ATS reads every line, in order", ex["ok"], "Single column, real text, standard fonts." if ex["ok"]
                else f"{len(ex['missing'])} line(s) missing, {len(ex['out_of_order'])} out of order in the extracted text")
        except Exception as e:  # noqa: BLE001
            add("ATS reads every line, in order", False, f"Couldn't render the PDF ({e.__class__.__name__})")
    heads = [s_["heading"] for s_ in content.get("sections", []) if s_.get("entries") or s_.get("skills") or s_.get("lines")]
    odd = [h for h in heads if h not in ALL_ACCEPTED]
    add("Standard section headings", not odd, "All standard." if not odd else "Non-standard: " + ", ".join(odd), "warn")
    c = content.get("contact", {})
    miss = [k for k in ("name", "email", "phone", "location") if not c.get(k)]
    add("Contact details with location", not miss, "Name, email, phone and location present." if not miss
        else "Missing: " + ", ".join(miss), "warn" if miss == ["phone"] else "fail")
    ct = core_title((job or {}).get("title") or "")
    if ct:
        add("Posting's exact job title on the page", title_in(text, ct),
            f"“{ct}” appears in an entry title." if title_in(text, ct)
            else f"“{ct}” isn't in any entry title. Recruiters and ATS search by title; use a title suggestion if one fits.", "warn")
    kr = keyword_report(content, parsed, tex)
    if kr["essential_supportable"]:
        gap = [r["term"] for r in kr["rows"] if r["essential"] and r["status"] == "available"]
        add("Required skills you have are on the page", not gap,
            f"{kr['essential_covered']}/{kr['essential_supportable']} required skills your master supports." +
            (" Not used: " + ", ".join(gap) if gap else ""), "warn")
    top = kr.get("top_terms") or []
    if top:
        thin = [f"{t['term']} ({t['count']}×)" for t in top if t["count"] < 2]
        add("Top posting skills appear 2–3 times", not thin,
            "Each appears in Skills and in a bullet." if not thin else "Only once: " + ", ".join(thin) + ". Show them in use in a bullet.",
            "warn")
    pairs = acronym_pairs((job or {}).get("description") or "", text)
    if pairs:
        bad = [f"{p_['acronym']} / {p_['full']}" for p_ in pairs if not p_["ok"]]
        add("Acronyms written both ways", not bad, "Both forms present." if not bad else "Add the other form of: " + ", ".join(bad),
            "warn")
    bullets = [(s_, e, b) for s_, e, b in shown_bullets(content) if s_["kind"] in ("experience", "projects", "leadership")]
    if bullets:
        with_num = [b for _, _, b in bullets if has_metric(b["text"])]
        add("Bullets show a number or scale", len(with_num) >= 0.7 * len(bullets),
            f"{len(with_num)}/{len(bullets)} bullets carry a number from your master.", "warn")
        weak = [b["text"][:50] for _, _, b in bullets if any(n["code"] in ("weak_opener", "no_action_verb") for n in b.get("notes", []))]
        add("Every bullet starts with a strong verb", not weak, "Builder verbs throughout." if not weak else "Check: " + "; ".join(weak), "warn")
        verbs = page_verb_notes(content)
        add("Opening verbs vary", not verbs, "No verb opens more than two bullets." if not verbs else " ".join(verbs), "warn")
        ragged = [b for _, _, b in bullets if any(n["code"] in ("widow", "too_long") for n in b.get("notes", []))]
        add("Bullets end near the margin (1 or 2 full lines)", not ragged,
            "Clean text blocks." if not ragged else f"{len(ragged)} bullet(s) leave white space or run long. Use “Polish”.", "warn")
        over = []
        for s_ in content.get("sections", []):
            n_inc = 0
            for e in s_.get("entries", []) or []:
                on = sum(1 for b in e["bullets"] if b.get("include")) if e.get("include", True) else 0
                cap = entry_cap(s_["kind"], n_inc)
                if cap and on > cap:
                    over.append(f"{e.get('title')} ({on})")
                n_inc += 1 if on else 0
        add("2–3 bullets per entry (4 for the top role)", not over, "Within limits." if not over else "Too many: " + ", ".join(over), "warn")
    loose = unbacked_skills(content, parsed)
    if any(s_.get("skills") for s_ in content.get("sections", [])):
        add("Listed skills are shown in use", not loose, "Every skill has an entry or the posting behind it." if not loose
            else "Nothing on the page shows: " + ", ".join(loose) + ". Drop them or keep a bullet that uses them.", "warn")
    for s_ in content.get("sections", []):
        for e in s_.get("entries", []) or []:
            for b in e["bullets"]:
                cs = _courses(b["text"]) if b.get("include") else None
                if cs:
                    add("Coursework short and relevant", len(cs) <= 6, f"{len(cs)} course(s) listed.", "warn")
    est = [(e.get("title"), n) for _, e, b in shown_bullets(content) for n in (b.get("estimated") or [])]
    if est:
        add("Estimated numbers you must be able to defend", False,
            "Not in your master: " + "; ".join(f"{n} ({t})" for t, n in est)
            + ". Keep them only if you can explain how you'd measure them in an interview.", "warn")
    refused = len((content.get("ai") or {}).get("rejected") or [])
    unlinked = [b for _, _, b in shown_bullets(content) if not b.get("fact_ids") and not b.get("sources")]
    add("Every claim traces to your master", not unlinked,
        ("All bullets cite your master." if not unlinked else f"{len(unlinked)} bullet(s) not linked to your master.")
        + (f" {refused} AI suggestion(s) weren't used." if refused else ""))
    flagged = [(e.get("title"), b) for _, e, b in shown_bullets(content) if b.get("flags")]
    if flagged:
        add("AI bullets the fact check questioned", False,
            "; ".join(f"{t}: {', '.join(b['flags'])}" for t, b in flagged) + ". They're kept; make sure each is accurate.", "warn")
    fname = resume_filename(c.get("name") or "", (job or {}).get("title") or "")
    add("Upload file name", True, fname)
    ok = sum(1 for i in items if i["status"] == "ok")
    return {"items": items, "ok": ok, "total": len(items), "ats_text": ats_text, "filename": fname, "extracted_ok": extracted_ok}


# ---------------------------------------------------------------------------
# Keyword coverage (ATS)
# ---------------------------------------------------------------------------

# Tools every engineer uses: listing them in Skills is enough; nobody expects a bullet proving them.
BASELINE_TOOLS = {"git", "linux", "bash", "jira", "confluence"}


# A posting often asks for a kind of tool without naming one. Each pattern is how postings word the ask;
# the names are master Skills items that answer it, so they stay on the page with no bullet behind them.
CATEGORY_ASKS = [
    (re.compile(r"\bai[- ](assisted|powered|enabled|driven|based|native)\s+(software\s+)?(development|coding|programming|engineering)"
                r"|\bai\s+(coding|development|programming|pair[- ]programming)\s+(tools?|assistants?|agents?)"
                r"|\b(coding|code)\s+(assistants?|agents?)\b|\bagentic\s+(coding|development)", re.I),
     {"claude code", "cursor", "codex", "github copilot", "copilot", "windsurf", "aider", "cline", "gemini cli", "amazon q",
      "amazon q developer", "kiro"}),
]


def posting_asks_for(name: str, parsed: dict | None) -> bool:
    """True when the posting's own qualification or responsibility lines name this skill word for word
    ("object-oriented design principles" -> Object-Oriented Design) or ask for the kind of tool it is
    ("AI-assisted development tools" -> Claude Code)."""
    lines = [q.get("text") or "" if isinstance(q, dict) else str(q)
             for k in ("essential", "preferred", "responsibilities") for q in (parsed or {}).get(k) or []]
    text = "\n".join(lines)
    if not text.strip():
        return False
    n = norm(name)
    if len(n.strip()) > 3 and n in norm(text):
        return True
    if any(norm(w).strip().replace("-", " ") in norm(text).replace("-", " ") for w in re.findall(r"\w+-\w+", name)):
        return True  # "object oriented programming" asks for Object-Oriented Design
    return any(name.casefold().strip() in names and pat.search(text) for pat, names in CATEGORY_ASKS)


def unbacked_skills(content: dict, parsed: dict | None = None) -> list[str]:
    """Skills listed on the page that no shown entry (title, stack or bullet) uses and the posting doesn't
    ask for. An interviewer can ask about any of them, so each should have something behind it."""
    shown = []
    for s in content.get("sections", []):
        for e in s.get("entries", []) or []:
            if not e.get("include", True):
                continue
            shown += [e.get("title") or "", e.get("stack") or "", (e.get("tex") or {}).get("stack") or ""]
            shown += [b["text"] for b in e["bullets"] if b.get("include")]
    text = "\n".join(shown)
    used, low = set(find_terms(text, strict=False)), text.casefold()
    used |= implied_terms(used, text)
    page = norm(text).replace("-", " ")
    asked = set((parsed or {}).get("terms", {}) or {})
    out = []
    for s in content.get("sections", []):
        for g in s.get("skills", []) or []:
            if "language" in (g.get("label") or "").casefold():
                continue  # a language is assumed from the degree and the projects around it
            for item in g["items"]:
                name = item["text"] if isinstance(item, dict) else str(item)
                terms = set(find_terms(name, strict=False))
                if terms & (used | asked | BASELINE_TOOLS) or name.casefold() in low or name.casefold() in BASELINE_TOOLS:
                    continue
                if any(norm(w).strip().replace("-", " ") in page for w in re.findall(r"\w+-\w+", name)):
                    continue  # "lock-free ring buffer" shows Lock-Free Concurrency
                if posting_asks_for(name, parsed):
                    continue
                out.append(name)
    return out


def drop_unbacked_skills(content: dict, parsed: dict | None = None) -> list[dict]:
    """After the page fit: take out Skills items that nothing left on the page shows and the posting doesn't
    ask for (typically a tool whose only bullet was cut), so the printed resume needs no hand editing."""
    loose = set(unbacked_skills(content, parsed))
    changes = []
    if not loose:
        return changes
    for s in content.get("sections", []):
        groups = s.get("skills")
        if not groups:
            continue
        for g in groups:
            kept = []
            for item in g["items"]:
                name = item["text"] if isinstance(item, dict) else str(item)
                if name in loose and "language" not in (g.get("label") or "").casefold():
                    changes.append({"type": "skill_dropped", "where": g.get("label") or "Skills", "before": name, "after": "",
                                    "fact_ids": list(item.get("fact_ids") or []) if isinstance(item, dict) else [],
                                    "reason": "No bullet or project stack left on the page shows it, and the posting doesn't "
                                              "ask for it. It is still in your master."})
                else:
                    kept.append(item)
            g["items"] = kept
        s["skills"] = [g for g in groups if g["items"]]
    return changes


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
    page_text = "\n".join(resume_lines(content))
    for canon, surface in jd.items():
        status = "covered" if canon in have else ("available" if canon in in_master else "missing")
        rows.append({"term": term_display(canon, jd), "canon": canon, "essential": canon in ess, "status": status,
                     "count": count_term(page_text, canon) if status == "covered" else 0})
    rows.sort(key=lambda r: ({"covered": 1, "available": 0, "missing": 2}[r["status"]], not r["essential"], r["term"].lower()))
    total = [r for r in rows if r["status"] != "missing"]
    covered = [r for r in total if r["status"] == "covered"]
    ess_total = [r for r in total if r["essential"]]
    ess_cov = [r for r in ess_total if r["status"] == "covered"]
    BROADISH = BASELINE_TOOLS | {"data analysis", "data visualization", "research", "testing", "cloud", "collaboration", "communication",
                "problem solving", "analytical", "leadership"}
    ranked = ([r for r in total if r["essential"]] + [r for r in total if not r["essential"]])
    top_terms = [r for r in ranked if r["canon"] not in BROADISH][:5]
    return {"rows": rows, "covered": len(covered), "supportable": len(total), "top_terms": top_terms,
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


def _confirmed_evidence(bullet: dict, confirmed: set[int]) -> bool:
    ids = bullet.get("fact_ids")
    return bool(ids and confirmed.issuperset(ids) and not (bullet.get("flags") or bullet.get("estimated")))


def _same_achievement(a: str, b: str) -> bool:
    """Two wordings of one result: they share its figures, or most of the shorter one's words."""
    from .textutil import content_tokens

    def figures(text):
        found = re.findall(r"(?<![\w+.\-])\d[\d,]*(?:\.\d+)?", text)
        return {n.replace(",", "") for n in found if len(re.sub(r"\D", "", n)) >= 2}

    words_a, words_b = content_tokens(a.casefold()), content_tokens(b.casefold())
    overlap = len(words_a & words_b) / max(1, min(len(words_a), len(words_b)))
    shared = len(figures(a) & figures(b))
    return shared >= 2 or (shared == 1 and overlap >= 0.3) or overlap >= 0.4


def _already_shown(entry: dict, bullet: dict) -> bool:
    """The entry already includes this achievement, for example in an alternate wording Claude chose."""
    return entry["include"] and any(other["include"] and other is not bullet
                                    and _same_achievement(other["text"], bullet["text"]) for other in entry["bullets"])


def prioritize_required_evidence(content: dict, parsed: dict, tex: dict, confirmed: set[int]) -> list[dict]:
    """Keep the strongest supported example for each recognizable required skill in the running."""
    from .tailor import BROAD_CANONS, relevance, requirement_index

    # Only a specific skill earns a bullet protection from the page fit. Broad words the posting
    # happens to use ("research", "operations", "communication") are left to the ranking.
    required = set(parsed.get("essential_terms") or []) - BROAD_CANONS
    if not required:
        return []
    idx = requirement_index({"essential": parsed["essential"]})
    candidates = []
    for section in content["sections"]:
        if section["kind"] not in ("experience", "projects", "leadership"):
            continue
        for entry in section.get("entries", []):
            for bullet in entry["bullets"]:
                terms = required & set(find_terms(bullet["text"], strict=True))
                if terms and _confirmed_evidence(bullet, confirmed):
                    candidates.append((entry, bullet, terms, relevance(bullet["text"], idx)))
    # A bullet already on the page covers its terms before anything is restored for them.
    candidates.sort(key=lambda c: (not (c[0]["include"] and c[1]["include"]), -c[3], c[1]["rank"]))
    covered, changes = set(), []
    for entry, bullet, terms, _ in candidates:
        if not (terms - covered) or (not bullet["include"] and _already_shown(entry, bullet)):
            continue
        covered.update(terms)
        if not (entry["include"] and bullet["include"]):
            changes.append({"type": "required_evidence", "where": entry["title"], "before": "", "after": bullet["text"],
                            "fact_ids": bullet["fact_ids"], "reason": "Restored evidence for a required skill."})
        entry["include"] = bullet["include"] = bullet["required_evidence"] = True
        bullet.pop("capped", None)

    skills = next((s["skills"] for s in content["sections"] if "skills" in s), None)
    master_skills = next((s["groups"] for s in tex["sections"] if s.get("type") == "skills"), None)
    if skills is not None and master_skills:
        groups = {g["label"]: g for g in skills}
        listed = set(find_terms(", ".join(item["text"] for g in skills for item in g["items"]), strict=True))
        for group in master_skills:
            for item, fact_id in zip(group["items"], group.get("fact_ids") or []):
                terms = set(find_terms(item, strict=True))
                if fact_id not in confirmed or not (terms & (required - listed)):
                    continue
                label = group["label"]
                if label not in groups:
                    groups[label] = {"label": label, "items": []}
                    skills.append(groups[label])
                groups[label]["items"].append({"text": item, "fact_ids": [fact_id], "matched": True})
                listed.update(terms)
                changes.append({"type": "required_evidence", "where": "Skills", "before": "", "after": item,
                                "fact_ids": [fact_id], "reason": "Restored a required skill from your master."})
    return changes


# Pair posting responsibilities with evidence for the same work. A match counts
# once per theme, regardless of how often a keyword appears.
EVIDENCE_THEMES = (
    (r"\b(?:streaming|low.latency|high.throughput|high.performance|multithreading|performance problems|concurren(?:cy|t)\b|systems engineer|performance engineer)",
     r"\b(?:throughput|stalls?|latency|lock.free|ring buffer|messages/sec|million.*per second)\b"),
    (r"\b(?:data scien|product analy|experimentation|decision scien|statistic)",
     r"\b(?:recommend\w*|compared|comparison group|baseline|predict\w*|lapse|regression|experiment\w*|demand peaks|forecast\w*|cohort)\b"),
    (r"\b(?:data scien|machine learning|applied (?:ai|ml|scientist)|model evaluat|computer vision)",
     r"\b(?:field.level|extraction accuracy|fine.tun\w*|held.out|classifier|clean accuracy|model accuracy)\b"),
    (r"\b(?:data engineer|analytics engineer|data pipeline|etl\b|warehouse|stream processing)",
     r"\b(?:ingestion|data.quality|resumable|data pipeline|modeled .*rows|rate.limit)\b"),
    (r"\b(?:backend|back.end|cloud\b|api development|production service)",
     r"\b(?:deployed|production|rest api|service on|request handling|rate.limit|distributed)\b"),
    (r"\b(?:front.end|frontend|user interface|full.stack|customer.facing ui)",
     r"\b(?:interface|front.end|react|overlay|dashboard|user workflow)\b"),
    (r"\b(?:language model|generative ai|retrieval.augmented|llms?\b|rag\b|hallucinat\w*|prompt engineer\w*|agent(?:ic)? pipeline)",
     r"\b(?:citation|source passages|retriev\w+|language model|evidence extraction|grounding|hallucinat\w*|agentic)\b"),
    (r"\b(?:research (?:engineer|scientist|intern)|robustness|adversarial|interpretab\w*|ai safety|alignment research)",
     r"\b(?:adversarial|backdoor|robustness|pruning|weight edits?|sae.feature|ablation\w*|fid scores?)\b"),
    (r"\b(?:solutions engineer|sales engineer|support engineer|customer success|customer.facing|implementation (?:engineer|consultant)|"
     r"forward.deployed|onboarding|non.technical stakeholders?|technical account)",
     r"\b(?:staff|stakeholders?|non.technical|customers?|review interface|dashboard|memo|led the team|manual entry|end.to.end)\b"),
    (r"\b(?:test automation|software test|quality assurance|qa engineer|automated test|test fixture|race detection|"
     r"deterministic tests?|evaluation (?:suite|harness)\w*|regression suite\w*)",
     r"\b(?:test suite|test coverage|unit tests|test fixtures?|fixture.based|deterministic mock|randomized|"
     r"race.detect\w*|race reports|evaluation harness\w*|automated data.quality checks)\b"),
)
TRANSFERABLE_ENGINEERING = (
    r"\b(?:deployed|shipped|released|production)\b",
    r"\b(?:traced|root cause|resumable|fault.tolerant|recovers from|retry|rollback)\b",
    r"\b(?:fixture.based|deterministic mock|randomized|race.detect\w*|race reports|automated data.quality checks)\b",
    r"\b(?:review interface|customer.facing|dashboard|live detections|user workflow)\b",
)
MEASURED_CHANGE = r"\bfrom\s+[~$]?\d[\d.,%a-z+]*\s+(?:\w+\s+){0,3}to\s+[~$]?\d"
OUTCOME_ACTION = r"\b(?:cut|raised|reduced|increased|deployed|recommended|traced|caught|restored|achieved)\b"
# Wider than OUTCOME_ACTION: only decides whether a bullet Claude chose states a result with a figure.
QUANTIFIED_ACTION = OUTCOME_ACTION[:-3] + r"|reached|measured|improved|detected|eliminated|saved|collected|processed)\b"
# A count or figure of two or more digits, or one with a unit. Version-like numbers (C++17, YOLOv4) don't count.
MEASURED_FIGURE = r"(?<![\w+.\-])(?:\d[\d,.]*\d|\d\s*(?:%|[km]\b|\+|ms\b|/sec\b))"
# The size of the work, not its result: "37 unit tests", "43K+ API calls", "4 stopping conditions".
# Such a figure does not make a bullet a measured outcome.
ACTIVITY_COUNT = (r"[~≈]?\d[\d,.]*\s*[km]?\+?(?:[\s-]+[a-z][\w./-]*){0,3}?[\s-]+"
                  r"(?:tests?|test suite|checks?|calls?|requests|scenarios|conditions|fixtures?|commits|endpoints|scripts|"
                  r"modules|files|lines|runs|stages|topics)\b")
# Judgment shown in the bullet: a diagnosis, a trade-off, a comparison with a baseline, a reasoned choice.
DEPTH_CUES = (r"\b(?:traced|root.caus\w*|diagnos\w*|debugg\w*|bottleneck|trad(?:e|es|ed|ing)\b[\w ]{0,30}\bfor\b|trade.off|"
              r"tuned to|instead of|rather than|compared (?:with|to|against)|versus|vs\.?|baselines?|base rate|"
              r"recommended\b.{0,60}\bafter|pre.sizing|lock.free|cache.line|bootstrap|leakage|ablation\w*)\b")
DEPTH_BONUS = 2.0
# A bullet moves ahead of one Claude placed earlier in the same entry only on this much stronger evidence.
REORDER_MARGIN = 3.0
# Claude is asked for more ranked bullets than fit a page (16-20). A draft with at least this many is
# complete: its ranks decide the page. A thinner draft left room, so local evidence may fill it.
FULL_DRAFT_BULLETS = 12
FULL_DRAFT_ENTRY_CAP = 5
# When the page is full, evidence this module restored must outrank a bullet Claude chose by this many places to stay.
RESTORED_HANDICAP = 6


def keep_priority(bullet: dict) -> tuple:
    """Lower sorts first and is kept longer when the page is fitted. Every exporter uses this order."""
    return (not bullet.get("required_evidence"), bullet.get("rank", 999) + RESTORED_HANDICAP * bool(bullet.get("restored")))
EVIDENCE_SECTIONS = {"experience", "projects", "leadership"}


@dataclass
class EvidenceCandidate:
    entry: dict
    bullet: dict
    score: float
    can_restore: bool
    words: set[str]
    signals: set[int]
    quantified: bool = False  # states an outcome with a figure
    depth: bool = False       # shows a diagnosis, trade-off or comparison


def rank_role_evidence(content: dict, parsed: dict, job: dict, confirmed: set[int], trust_draft: bool = False) -> list[dict]:
    """Rank grounded draft bullets and unused primary evidence for selection and fitting.

    With trust_draft (the draft came from Claude), Claude's judgment is kept where it made one:
    its bullets keep their order inside an entry unless local evidence is clearly stronger, and a
    quantified outcome it chose is never cut to make room for something this function restored.
    Claude read the whole posting; this function only pattern-matches it, so it fills gaps."""
    from .tailor import BROAD_CANONS, relevance, requirement_index
    from .textutil import content_tokens

    title = (job.get("title") or "").casefold()
    requirements = [r["text"] for group in ("essential", "responsibilities", "preferred") for r in parsed.get(group, [])]
    posting = " ".join(requirements).casefold() or (job.get("description") or "").casefold()
    themes = [(6 if re.search(trigger, title) else 2, evidence)
              for trigger, evidence in EVIDENCE_THEMES if re.search(trigger, title + " " + posting)]
    software_title = bool(re.search(r"\b(?:software|developer)\b", title))
    multiple_tracks = len(themes) > 1 and bool(re.search(r"\bengineer\w*\b", title))
    idx = requirement_index(parsed)
    specific_terms = set(parsed.get("terms", {})) - BROAD_CANONS
    # A posting with no recognizable track and no specific skill gives nothing to match, so it
    # gets the transferable-engineering fallback whatever its title says.
    no_signal = not themes and not specific_terms
    broad_software = ((software_title or multiple_tracks or no_signal) and len(themes) != 1
                      and all(weight == 2 for weight, _ in themes))
    research_sections = [s for s in content["sections"] if s["kind"] == "experience" and s.get("entries")
                         and "research" in content_tokens(s["heading"])]
    if trust_draft:
        _lift_entry_caps(content)
    drafted = sorted((b for s in content["sections"] if s["kind"] in EVIDENCE_SECTIONS for e in s.get("entries", [])
                      if e["include"] for b in e["bullets"] if b["include"]), key=lambda b: b.get("rank", 999))
    draft_order = {id(b): i for i, b in enumerate(drafted) if b.get("rank", 9999) < 9999}
    candidates = []
    for section in content["sections"]:
        if section["kind"] not in EVIDENCE_SECTIONS:
            continue
        research = section in research_sections
        for entry in section.get("entries", []):
            for bullet in entry["bullets"]:
                if not _confirmed_evidence(bullet, confirmed):
                    continue
                body = bullet["text"].casefold()
                # A validation aside is supporting evidence. The main result
                # should lead when it directly demonstrates the requested work.
                main = re.split(r",\s+(?:validated|verified|tested) (?:with|using|against)\b", body, maxsplit=1)[0]
                signals = {i for i, (_, evidence) in enumerate(themes) if re.search(evidence, body)}
                primary = {i for i in signals if re.search(themes[i][1], main)}
                affinity = min(12, sum(themes[i][0] if i in primary else 1 for i in signals))
                portable = set()
                if broad_software:
                    portable = {len(themes) + i for i, evidence in enumerate(TRANSFERABLE_ENGINEERING)
                                if re.search(evidence, body)}
                result = bool(re.search(OUTCOME_ACTION, body))
                outcomes = re.sub(ACTIVITY_COUNT, " ", body)  # counts of tests, calls or checks are not results
                measured = bool(re.search(r"\d\s*(?:%|[km]\b|\+|ms\b|/sec\b)", outcomes))
                quantified = bool(re.search(QUANTIFIED_ACTION, body) and re.search(MEASURED_FIGURE, outcomes))
                depth = bool(re.search(DEPTH_CUES, body))
                overlap = min(3, relevance(body, idx))
                term_hits = set(find_terms(body, strict=True)) & specific_terms
                score = affinity + overlap + min(2, len(term_hits) * 0.5)
                score += 1.5 * result + measured + DEPTH_BONUS * depth
                outcome = re.split(r"\bby\b", main, maxsplit=1)[0]
                if portable or any(re.search(themes[i][1], outcome) for i in primary):
                    score += 3 * bool(re.search(MEASURED_CHANGE, outcome))
                if portable:
                    score += 5
                professional = broad_software and section["kind"] == "experience" and not research
                professional_impact = professional and result and measured
                score += 1.5 * professional + 2 * professional_impact

                if entry["include"] and bullet["include"]:
                    score += 0.75  # prefer equally strong wording Claude already selected
                can_restore = affinity >= 4 or bool(portable) or professional_impact or (bool(term_hits) and overlap >= 1)
                candidates.append(EvidenceCandidate(entry, bullet, score, can_restore, content_tokens(body),
                                                    signals | portable, quantified, depth))

    ranked = []
    used_per_entry = {}
    while candidates:
        def priority(candidate):
            prior = used_per_entry.get(id(candidate.entry), [])
            duplicate = max((len(candidate.words & previous.words) / max(1, len(candidate.words | previous.words))
                             for previous in ranked), default=0)
            repeated_signal = any(candidate.signals and candidate.signals <= previous.signals for previous in prior)
            # A further bullet from an entry costs less when it adds judgment the entry hasn't shown yet:
            # three bullets deep on the strongest project beat one bullet each on three.
            adds_depth = candidate.depth and not any(previous.depth for previous in prior)
            return candidate.score - 4 * duplicate - len(prior) * (0.5 if adds_depth else 1) - 1.5 * repeated_signal

        best = max(range(len(candidates)), key=lambda i: priority(candidates[i]))
        candidate = candidates.pop(best)
        ranked.append(candidate)
        used_per_entry.setdefault(id(candidate.entry), []).append(candidate)
    optional_research = [] if "research" in content_tokens(title) else research_sections
    if trust_draft and len(draft_order) >= FULL_DRAFT_BULLETS:
        return _apply_draft_ranking(content, ranked, optional_research, draft_order)
    return _apply_evidence_ranking(content, ranked, optional_research, draft_order if trust_draft else {})


def _lift_entry_caps(content: dict) -> None:
    """In a complete draft Claude's ranks decide what the page keeps, so a bullet it ranked 9th is not
    set aside for the entry's usual limit while its 15th stays. Each entry still stops at FULL_DRAFT_ENTRY_CAP."""
    entries = [e for s in content["sections"] if s["kind"] in EVIDENCE_SECTIONS for e in s.get("entries", []) if e["include"]]
    ranked = [b for e in entries for b in e["bullets"] if b.get("rank", 9999) < 9999 and (b["include"] or b.get("capped"))]
    if len(ranked) < FULL_DRAFT_BULLETS:
        return
    for entry in entries:
        room = FULL_DRAFT_ENTRY_CAP - sum(1 for b in entry["bullets"] if b["include"])
        for bullet in sorted((b for b in entry["bullets"] if b.get("capped") and b.get("rank", 9999) < 9999),
                             key=lambda b: b["rank"])[:max(0, room)]:
            bullet["include"] = True
            bullet.pop("capped")


def _set_cut_order(content: dict) -> None:
    """One cut order for every exporter: fit_tex sorts by keep_priority and the plain and DOCX refit
    reads relevance, so relevance is derived from that same order."""
    everything = [b for s in content["sections"] if s["kind"] in EVIDENCE_SECTIONS
                  for e in s.get("entries", []) for b in e["bullets"]]
    everything.sort(key=keep_priority)
    for position, bullet in enumerate(everything, 1):
        bullet["relevance"] = round(1000 / position, 3)


def _apply_draft_ranking(content: dict, ranked: list[EvidenceCandidate], optional_research: list[dict],
                         draft_order: dict[int, int]) -> list[dict]:
    """A complete draft: Claude's ranks decide what stays, in Claude's order. Nothing is restored or
    reordered. Bullets Claude left out, and any whose facts are unconfirmed, rank after its picks."""
    content["role_ranked"] = True
    confirmed = {id(c.bullet) for c in ranked}
    drafted = sorted((c.bullet for c in ranked if id(c.bullet) in draft_order), key=lambda b: draft_order[id(b)])
    rest = [c.bullet for c in ranked if id(c.bullet) not in draft_order]
    unverified = sorted((b for s in content["sections"] if s["kind"] in EVIDENCE_SECTIONS for e in s.get("entries", [])
                         for b in e["bullets"] if id(b) not in confirmed and b.get("rank", 9999) < 9999),
                        key=lambda b: b["rank"])
    for rank, bullet in enumerate(drafted + rest + unverified, 1):
        bullet["rank"] = rank
    for section in optional_research:
        for entry in section["entries"]:
            entry["optional_evidence"] = True
    _set_cut_order(content)
    return []


def _order_entry(entry: dict, draft_order: dict[int, int], strength: dict[int, float]) -> None:
    """Shown bullets keep Claude's order. Restored evidence slots in by strength, and a bullet passes
    one Claude placed earlier only when its evidence is clearly stronger."""
    def power(bullet):
        return strength.get(id(bullet), 0.0)

    shown = [b for b in entry["bullets"] if b["include"]]
    order = sorted((b for b in shown if id(b) in draft_order), key=lambda b: draft_order[id(b)])
    for bullet in sorted((b for b in shown if id(b) not in draft_order), key=lambda b: b.get("rank", float("inf"))):
        at = next((i for i, other in enumerate(order) if power(other) < power(bullet)), len(order))
        order.insert(at, bullet)
    for _ in order:  # bounded bubble pass
        moved = False
        for i in range(len(order) - 1):
            if power(order[i + 1]) >= power(order[i]) + REORDER_MARGIN:
                order[i], order[i + 1] = order[i + 1], order[i]
                moved = True
        if not moved:
            break
    hidden = sorted((b for b in entry["bullets"] if not b["include"]), key=lambda b: b.get("rank", float("inf")))
    entry["bullets"] = order + hidden


def _apply_evidence_ranking(content: dict, ranked: list[EvidenceCandidate], optional_research: list[dict],
                            draft_order: dict[int, int] | None = None) -> list[dict]:
    changes = []
    if not ranked:
        return changes
    draft_order = draft_order or {}
    content["role_ranked"] = True
    strength = {id(c.bullet): c.score for c in ranked}
    ranked_ids = set(strength)
    # Bullets that could not be ranked (their facts are unconfirmed or flagged) go after every
    # confirmed one, on the same scale, so the page fit never keeps them over verified evidence.
    unranked = [b for s in content["sections"] if s["kind"] in EVIDENCE_SECTIONS for e in s.get("entries", [])
                for b in e["bullets"] if id(b) not in ranked_ids and b.get("rank", 9999) < 9999]
    for offset, bullet in enumerate(sorted(unranked, key=lambda b: b["rank"]), 1):
        bullet["rank"] = len(ranked) + offset
    undrafted = 0
    for rank, candidate in enumerate(ranked, 1):
        entry, bullet = candidate.entry, candidate.bullet
        bullet["rank"] = rank
        undrafted += id(bullet) not in draft_order
        if id(bullet) in draft_order and candidate.quantified and entry["include"] and bullet["include"]:
            bullet["required_evidence"] = True  # Claude's pick, with a measured result behind it
        # Without Claude's ranking the ten best count. With it, Claude's own bullets don't use up
        # that allowance: the eight strongest bullets it left out can still be offered.
        beyond = undrafted > 8 if id(bullet) not in draft_order else rank > 10
        if (beyond if draft_order else rank > 10) or not candidate.can_restore or candidate.score < 5:
            continue
        if not (entry["include"] and bullet["include"]):
            if _already_shown(entry, bullet):
                continue  # keep the wording already on the page; never print one result twice
            entry["include"] = bullet["include"] = True
            bullet["restored"] = bool(draft_order)  # yields to what Claude chose when the page is full
            bullet.pop("capped", None)
            changes.append({"type": "required_evidence", "where": entry["title"], "before": "", "after": bullet["text"],
                            "fact_ids": bullet["fact_ids"], "reason": "Selected a stronger example for this role."})
        bullet["required_evidence"] = bullet["role_evidence"] = True

    def first_evidence(section):
        return min((b["rank"] for e in section["entries"] if e["include"] for b in e["bullets"]
                    if b["include"] and b.get("role_evidence")), default=float("inf"))

    sections = content["sections"]
    projects = next((s for s in sections if s["kind"] == "projects" and s.get("entries")), None)
    for section in optional_research:
        for entry in section["entries"]:
            entry["optional_evidence"] = True
    research = next(iter(optional_research), None)
    if projects and research and sections.index(research) < sections.index(projects):
        if first_evidence(projects) < first_evidence(research):
            sections.remove(projects)
            sections.insert(sections.index(research), projects)

    for section in sections:
        if section["kind"] not in EVIDENCE_SECTIONS:
            continue
        earlier = 0
        for entry in section.get("entries", []):
            if not entry["include"]:
                entry["bullets"].sort(key=lambda b: b.get("rank", float("inf")))
                continue
            cap = entry_cap(section["kind"], earlier)
            earlier += 1
            selected = [b for b in entry["bullets"] if b["include"]]
            # Rescued evidence can replace a weaker draft bullet at the entry cap.
            selected.sort(key=keep_priority)
            for bullet in selected[cap:]:
                bullet["include"], bullet["capped"] = False, True
                changes.append({"type": "trimmed", "where": entry["title"], "before": bullet["text"], "after": "",
                                "fact_ids": bullet["fact_ids"], "reason": "Stronger evidence filled this entry's bullet limit."})
            _order_entry(entry, draft_order, strength)
        if section["kind"] == "projects":
            section["entries"].sort(key=lambda e: min((b["rank"] for b in e["bullets"] if b["include"]), default=float("inf")))
    _set_cut_order(content)
    return changes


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
    title = (job.get("title") or "").casefold()
    # Keep the original template order for research, data science and ML roles.
    if (re.search(r"backend|back.end|front.?end|full.?stack|software (?:engineer|developer)|systems engineer|platform|"
                      r"infrastructure|web developer|application developer", title)
            and not re.search(r"machine learning|research|data scien|applied ai|\bml\b", title)):
        sections = content["sections"]
        project = next((s for s in sections if s["kind"] == "projects"), None)
        research = next((s for s in sections if "research" in s["heading"].casefold()), None)
        if project and research and sections.index(research) < sections.index(project):
            sections.remove(project)
            sections.insert(sections.index(research), project)
    content["job_id"] = job["id"]
    changes += expand_skill_acronyms(content, job["description"] or "")
    confirmed = {row["id"] for row in db.all("SELECT id FROM facts WHERE status = 'confirmed'")}
    if plan["source"] == "paste":
        changes += prioritize_required_evidence(content, parsed, tex, confirmed)
    changes += rank_role_evidence(content, parsed, job, confirmed, trust_draft=plan["source"] != "heuristic")
    shown = {b["text"] for s in content["sections"] for e in s.get("entries", []) or [] for b in e["bullets"] if b["include"]}
    changes = [c for c in changes if not (c["type"] == "trimmed" and c["before"] in shown)]
    content["meta"] = {"job_title": core_title(job["title"] or ""), "company": job["company"] or "",
                       "keywords": [i["text"] for s in content["sections"] for g in s.get("skills", []) or [] for i in g["items"]][:12]}
    from .linkpolicy import on_new_version
    content, link_changes = on_new_version(db, app_id, content)
    changes += link_changes
    content, fit_changes = fit_tex(content, page_target(cfg))
    if polish_fn:
        content, more = polish(content, tex, avoid, polish_fn, page_target(cfg))
        if more is not None:
            fit_changes = more
    changes += fit_changes
    if plan["source"] != "heuristic":
        changes += drop_unbacked_skills(content, parsed)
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


def apply_title_suggestion(db: DB, cfg, app_id: int, idx: int) -> int | None:
    """Use one of Claude's title suggestions on this application's resume (you chose it; the master is unchanged)."""
    from .tailor import current_version, save_version
    cur = current_version(db, app_id)
    if not cur:
        return None
    content = cur["content"]
    subs = (content.get("ai") or {}).get("title_suggestions") or []
    if not 0 <= idx < len(subs):
        return None
    sug = subs[idx]
    for s in content["sections"]:
        for e in s.get("entries", []) or []:
            if (e.get("tex") or {}).get("id") == sug["id"]:
                before = e["title"]
                e["title"] = sug["title"]
                sug["applied"] = True
                extra = []
                content, fit_ch = fit_tex(content, page_target(cfg))
                kept = [c for c in cur["changes"] if c.get("type") not in ("fit_cut", "fit_incomplete", "heading_trimmed")]
                ch = {"type": "title_change", "where": e.get("org") or "", "before": before, "after": sug["title"],
                      "reason": "Chosen by you for this posting" + (f": {sug['why']}" if sug.get("why") else ".")
                                + " Make sure you can explain it if a background check shows your official title."}
                return save_version(db, app_id, content, kept + [ch] + extra + fit_ch, "title change")
    return None


_NUM_WORDS = dict(zip("one two three four five six seven eight nine ten eleven twelve".split(), range(1, 13)))


def unsupported(text: str, e: dict) -> list[str]:
    """Numbers and proper names (tools, products) in a rewrite that appear nowhere in its own entry."""
    from .texresume import numbers_of
    src = " . ".join([e.get("title") or "", e.get("org") or "", e.get("stack") or ""]
                     + [(o.get("title") or "") + " " + (o.get("stack") or "") for o in e.get("heading_options", [])]
                     + [b["text"] for b in e["bullets"] + e.get("alternates", [])])
    low = (src + " AI " + " ".join(a + " " + full for a, full in ACRONYMS)).casefold()
    nums = numbers_of(src) | {str(n) for w, n in _NUM_WORDS.items() if re.search(rf"\b{w}\b", low)}
    bad = [f"number {n}" for n in sorted(numbers_of(text) - nums)]
    for m in re.finditer(r"(?<![\w.])[A-Za-z][\w+#]*(?:[-/.][A-Za-z][\w+#]*)*", text):
        if m.start() == 0 or re.search(r"[.!?:]\s*$", text[:m.start()]):
            continue  # a sentence's first word is capitalised anyway
        for part in re.split(r"[-/]", m.group(0)):
            stem = re.sub(r"(ized|s)$", "", part.casefold())
            if re.search(r"[A-Z]", part) and not re.search(rf"(?<![a-z0-9]){re.escape(stem)}", low):
                bad.append(f"name {part}")
    return bad


def revert_unsupported(plan: dict, tex: dict) -> None:
    """Put back your wording for any bullet that states a number or tool its sources don't. Every route."""
    from .textutil import content_tokens
    entries = {e["id"]: e for _, e in iter_entries(tex)}
    for sel in plan["entries"]:
        entry, bullets = entries[sel["id"]], []
        sources = entry_sources(entry)
        for item in sel["bullets"]:
            problems = item["problems"] + [f"not in this entry: {x}" for x in unsupported(item["text"], entry)]
            if problems:
                want = content_tokens(item["text"])
                sid = max(item["sources"], key=lambda i: len(want & content_tokens(sources[i]["text"])))
                plan["rejected"].append({"where": _entry_label(entry), "text": item["text"], "problems": problems,
                                         "reverted_to": sources[sid]["text"]})
                item = {**item, "sources": [sid], "text": sources[sid]["text"], "bold": sources[sid].get("bold") or [],
                        "problems": [], "estimated": []}
            if not any(b["text"] == item["text"] for b in bullets):
                bullets.append(item)
        sel["bullets"] = bullets
    plan["flagged"] = []


def ingest_reply(db: DB, cfg, app_id: int, reply: str, source: str) -> dict:
    from .profile import current_master, get_preferences
    tex = master_tex(current_master(db))
    if not tex:
        raise TailorTexError("Upload your master resume as a .tex file to use AI tailoring.")
    job = db.one("SELECT j.title FROM jobs j JOIN applications a ON a.job_id = j.id WHERE a.id = ?", app_id)
    plan = validate_plan(tex, parse_reply(reply), get_preferences(db)["avoid_words"], job["title"] or "")
    plan["source"] = source
    revert_unsupported(plan, tex)
    vid = build_version(db, cfg, app_id, plan, origin=f"AI tailor ({source})")
    n = sum(len(pe["bullets"]) for pe in plan["entries"])
    return {"version_id": vid, "bullets": n, "rejected": len(plan["rejected"]), "flagged": len(plan["flagged"])}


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
            return _call(cfg, "Reply with only the JSON object requested.", prompt, 16000, transport)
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
    job = db.one("SELECT j.title FROM jobs j JOIN applications a ON a.job_id = j.id WHERE a.id = ?", app_id)
    plan = validate_plan(tex, parse_reply(reply), get_preferences(db)["avoid_words"], job["title"] or "")
    plan["source"] = source
    revert_unsupported(plan, tex)
    vid = build_version(db, cfg, app_id, plan, origin=f"AI tailor ({source})", polish_fn=ask)
    return {"version_id": vid, "bullets": sum(len(pe["bullets"]) for pe in plan["entries"]), "rejected": len(plan["rejected"]),
            "flagged": len(plan["flagged"])}


def tailor_with_claude_code(db: DB, cfg, app_id: int, runner=None) -> dict:
    return tailor_with(db, cfg, app_id, claude_code_asker(cfg, runner), "claude_code")


def tailor_with_api(db: DB, cfg, app_id: int, transport=None) -> dict:
    return tailor_with(db, cfg, app_id, api_asker(cfg, transport), "api")
