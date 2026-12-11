"""AI bullet rewrites that stay grounded in confirmed facts.

Claude is reached without API credits, through either:
  * copy-paste: ApplyDesk builds a prompt you paste into Cowork or claude.ai, and you paste the reply back;
  * Claude Code on this computer: `claude -p` runs with your Claude subscription login.

Whatever comes back is only a suggestion. Each one is checked in code before you see it as acceptable:
  * no numbers, tools or skills that aren't in the bullet's linked confirmed facts;
  * no leadership verbs (led, managed, mentored...) the facts don't support;
  * team attribution kept when the facts describe team work;
  * no avoid-listed words; combined bullets must come from the same entry.
Nothing changes in the resume until you accept a suggestion, which creates a new version and clears
any approval. Resume text is never logged.
"""
from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess
import tempfile

from .db import DB, jdump, jload, now
from .llm import grounding_problems
from .profile import active_fact, get_preferences
from .render import bullet_on
from .rubric import check_bullet, competencies_of, is_responsibility
from .tailor import current_version, iter_bullets, save_version

REWRITE_KINDS = ("experience", "projects", "leadership")

# Leadership wording is only allowed when the facts already say it. word -> stems that must appear in the facts.
LEADERSHIP_WORDS = {
    "led": ("led", "lead"), "lead": ("led", "lead"), "leading": ("led", "lead"),
    "managed": ("manag",), "manage": ("manag",), "managing": ("manag",),
    "supervised": ("supervis",), "directed": ("direct",), "mentored": ("mentor",), "mentoring": ("mentor",),
    "oversaw": ("oversaw", "oversee", "overs"), "headed": ("head",), "spearheaded": ("spearhead",),
    "owned": ("own",), "chaired": ("chair",), "coordinated": ("coordinat",), "trained": ("train",),
}
# Wording that credits work to a group (not a team merely named as the audience, e.g. "for the leadership team").
# "alongside" is a team cue only next to people ("alongside two engineers"), not things ("alongside manual entry").
_PEOPLE = r"(?:team|group|peers?|engineers?|analysts?|students?|colleagues?|researchers?|developers?|interns?|staff|members?)"
TEAM_CUES = re.compile(r"\b(we|our|us|teammates?|alongside (?:an? |the |my |our |\w+ )?(?:[\w-]+ ){0,2}" + _PEOPLE + r"|collaborat\w*|partnered|co-\w+|jointly|as part of|"
                       r"\d+-person|with (?:an? |the |my |our )?(?:[\w-]+ ){0,2}(?:team|group|peers?|engineers|analysts|students))\b", re.I)


class RewriteError(Exception):
    pass


# ---------------------------------------------------------------------------
# Prompt
# ---------------------------------------------------------------------------

RULES = """You are revising bullets on a resume for one target job. Rewrite each bullet so it shows what the person personally did, the scope of the work, and the result.

Hard rules (a program checks every rewrite and discards any that break them):
1. Use ONLY the facts listed under each bullet. Do not add numbers, percentages, tools, technologies, outcomes, team sizes, users, or responsibilities that aren't stated there.
2. Start with a precise past-tense action verb that matches what the person actually did (e.g. analyzed, diagnosed, built, automated, presented, coordinated). Don't upgrade the contribution: never use led, managed, supervised, mentored, owned, directed or similar unless the facts already say so.
3. Attribute team work accurately. If the facts describe a team effort, keep that clear (e.g. "with a 5-person team", "collaborated with"), and describe the person's own part.
4. Include a measurable outcome only when the facts give one. Otherwise use verified scope (volume, frequency, audience) or a concrete qualitative result from the facts. A count of tests, checks or API calls is the size of the work, not its result: don't lead with it. When the facts give the reason for a choice, a diagnosis, a trade-off or a baseline the result was compared with, keep it; it shows more than a second tool name.
5. Be concise: 1-2 lines (under ~200 characters). Cut filler, cliches and repeated phrasing. Vary opening verbs across bullets in the same entry. Keep technical terms.
6. Use the employer's wording from the requirements only when it accurately describes the same thing the facts say.
7. Never use these avoid-listed words: {avoid}
8. You may combine two bullets from the SAME entry when they make the same point: put the other bullet ids in combine_with. The combined text must be supported by both bullets' facts.
9. If a bullet is already strong, you may leave it out of your reply.
10. Do not change job titles, organizations or dates; you only rewrite bullets.

If a stronger version needs a detail the facts don't give (a number, the audience, the outcome), write the best grounded version anyway and put one short question for the person in "question" (otherwise use an empty string).

Reply with ONLY a JSON object, no markdown, no commentary, exactly in this shape:
{{"rewrites": [{{"bullet_id": "b-1-0-2", "combine_with": [], "text": "rewritten bullet", "why": "one short sentence on what changed and why", "question": ""}}]}}"""


def _entry_label(e: dict) -> str:
    return " — ".join(x for x in (e.get("title"), e.get("org")) if x)


def build_items(db: DB, content: dict) -> list[dict]:
    """Bullets that may be rewritten, each with the confirmed facts it may draw on."""
    items = []
    for si, ei, bi, s, e, b in iter_bullets(content):
        if s["kind"] not in REWRITE_KINDS or not bullet_on(e, b):
            continue
        facts = []
        for fid in b.get("fact_ids") or []:
            f = active_fact(db, fid)
            if f and f["status"] == "confirmed":
                facts.append(f["text"])
        if not facts:
            continue  # unlinked or unconfirmed: never send for rewriting
        items.append({"key": f"b-{si}-{ei}-{bi}", "entry": (si, ei), "entry_label": _entry_label(e), "kind": s["kind"],
                      "text": b["text"], "facts": facts, "fact_ids": list(b.get("fact_ids") or [])})
    return items


def build_prompt(db: DB, app_id: int) -> str:
    cur = current_version(db, app_id)
    if not cur:
        raise RewriteError("Generate the tailored resume first.")
    items = build_items(db, cur["content"])
    if not items:
        raise RewriteError("No confirmed experience, project or activity bullets to rewrite.")
    job = db.one("SELECT j.* FROM jobs j JOIN applications a ON a.job_id = j.id WHERE a.id = ?", app_id)
    parsed = jload(job["parsed"], {})
    prefs = get_preferences(db)
    avoid = ", ".join(prefs["avoid_words"]) or "(none)"
    out = [RULES.format(avoid=avoid), "", f"TARGET JOB: {job['title'] or ''} at {job['company'] or ''}"]
    for level, label in (("essential", "Required qualifications"), ("preferred", "Preferred qualifications"),
                         ("responsibilities", "Responsibilities")):
        reqs = [r["text"] for r in parsed.get(level, [])][:12]
        if reqs:
            out.append(label + ":")
            out.extend("- " + r for r in reqs)
    out += ["", "BULLETS (rewrite using only each bullet's facts):"]
    last = None
    for it in items:
        if it["entry"] != last:
            out.append("")
            out.append(f"ENTRY: {it['entry_label']} ({it['kind']})")
            last = it["entry"]
        out.append(f"[{it['key']}] current: {it['text']}")
        out.extend(f"    fact: {f}" for f in it["facts"])
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# Reading the reply
# ---------------------------------------------------------------------------

def parse_reply(text: str) -> list[dict]:
    """Accept the JSON with or without code fences or stray text around it."""
    t = (text or "").strip()
    if not t:
        raise RewriteError("The reply was empty.")
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t, flags=re.I | re.M).strip()
    start, end = t.find("{"), t.rfind("}")
    if start < 0 or end <= start:
        raise RewriteError("Couldn't find the JSON in the reply. Paste Claude's whole answer.")
    try:
        data = json.loads(t[start:end + 1])
    except json.JSONDecodeError as e:
        raise RewriteError(f"The reply isn't valid JSON ({e.msg} at character {e.pos}). Paste Claude's whole answer.")
    rows = data.get("rewrites") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise RewriteError("The reply has no \"rewrites\" list.")
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        out.append({"bullet_id": str(r.get("bullet_id") or "").strip(),
                    "combine_with": [str(x).strip() for x in (r.get("combine_with") or []) if str(x).strip()],
                    "text": re.sub(r"\s+", " ", str(r.get("text") or "")).strip().lstrip("•-* ").strip(),
                    "why": str(r.get("why") or "").strip()[:400],
                    "question": str(r.get("question") or "").strip()[:400]})
    return out


def _leadership_problems(text: str, facts: list[str]) -> list[str]:
    src = " ".join(facts).lower()
    bad = []
    for w in re.findall(r"[a-z]+", text.lower()):
        stems = LEADERSHIP_WORDS.get(w)
        if stems and not any(re.search(r"\b" + re.escape(st), src) for st in stems):  # word start: "modeled" isn't "led"
            bad.append(w)
    if bad:
        return [f"claims leadership your facts don't state ({', '.join(sorted(set(bad)))}); describe the work instead"]
    return []


# Soft-skill words describe how work was done, not tools or credentials, so a rewrite may use them
# ("in collaboration with the pricing team"). Leadership wording has its own stricter check below.
SOFT_TERMS = {"collaboration", "communication", "cross-functional", "problem solving", "analytical", "public speaking",
              "attention to detail", "time management", "stakeholder management", "teamwork", "presentation"}


def check_rewrite(text: str, facts: list[str], avoid_words: list[str], kind: str) -> list[str]:
    probs = []
    for p in grounding_problems(text, facts):
        if p.startswith("introduces numbers"):
            continue  # estimated numbers are allowed and shown to you to confirm (see estimated_note)
        if p.startswith("introduces skills/tools"):
            terms = [t.strip() for t in p.split(":", 1)[1].split(",")]
            terms = [t for t in terms if t.lower() not in SOFT_TERMS]
            if not terms:
                continue
            p = "introduces skills/tools not in your facts: " + ", ".join(terms)
        probs.append(p)
    probs += _leadership_problems(text, facts)
    if TEAM_CUES.search(" ".join(facts)) and not TEAM_CUES.search(text):
        probs.append("drops the team attribution in your facts")
    for n in check_bullet(text, avoid_words, kind):
        if n["code"] in ("avoid_word", "weak_opener"):
            probs.append(n["message"][0].lower() + n["message"][1:])
    return probs


def validate(db: DB, app_id: int, rows: list[dict], *, require_sourced_numbers: bool = False) -> list[dict]:
    cur = current_version(db, app_id)
    items = {it["key"]: it for it in build_items(db, cur["content"])}
    avoid = get_preferences(db)["avoid_words"]
    out, used = [], set()
    for r in rows:
        it = items.get(r["bullet_id"])
        if not it or not r["text"] or r["bullet_id"] in used:
            continue
        probs, combine, facts, fids = [], [], list(it["facts"]), list(it["fact_ids"])
        for k in r["combine_with"]:
            other = items.get(k)
            if k == r["bullet_id"] or k in used or k in combine:
                continue
            if not other or other["entry"] != it["entry"]:
                probs.append(f"tries to combine with {k}, which isn't a bullet in the same entry")
                continue
            combine.append(k)
            facts += other["facts"]
            fids += [f for f in other["fact_ids"] if f not in fids]
        if not combine and r["text"] == it["text"]:
            continue
        probs += check_rewrite(r["text"], facts, avoid, it["kind"])
        from .textailor import changed_numbers, estimated_numbers
        changed = changed_numbers(r["text"], facts)
        if changed:
            probs.append("changes a number in your facts (" + "; ".join(changed) + ")")
        est = estimated_numbers(r["text"], facts)
        if est and require_sourced_numbers:
            probs.append(f"Numbers absent from the linked facts: {', '.join(est)}.")
        elif est:
            r["why"] = (r["why"] + " " if r["why"] else "") + f"Estimated number(s) not in your facts: {', '.join(est)}. Keep only if you can defend them."
        used.add(r["bullet_id"])
        used.update(combine)
        out.append({"key": r["bullet_id"], "combine": combine, "fact_ids": fids, "original": it["text"],
                    "suggestion": r["text"], "why": r["why"], "question": r["question"], "problems": probs,
                    "entry_label": it["entry_label"]})
    return out


def store(db: DB, app_id: int, checked: list[dict], source: str) -> dict:
    """Replace earlier pending suggestions with this batch; turn questions into focused questions."""
    with db.tx():
        db.run("UPDATE ai_suggestions SET status = 'superseded', decided_at = ? WHERE application_id = ? AND status = 'pending'",
               now(), app_id)
        for c in checked:
            db.run("INSERT INTO ai_suggestions (application_id, bullet_key, combine_keys, fact_ids, original, suggestion, rationale, "
                   "problems, source, status, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   app_id, c["key"], jdump(c["combine"]), jdump(c["fact_ids"]), c["original"], c["suggestion"], c["why"],
                   jdump(c["problems"]), source, "pending", now())
            if c["question"] and c["fact_ids"]:
                fid = c["fact_ids"][0]
                if not db.one("SELECT id FROM questions WHERE fact_id = ? AND kind = 'ai' AND status IN ('open','answered')", fid):
                    db.run("INSERT INTO questions (application_id, fact_id, kind, prompt, context, status, created_at) VALUES (?,?,?,?,?,?,?)",
                           app_id, fid, "ai", c["question"], c["entry_label"], "open", now())
    ok = sum(1 for c in checked if not c["problems"])
    return {"total": len(checked), "ok": ok, "flagged": len(checked) - ok}


def ingest_reply(db: DB, app_id: int, reply: str, source: str, *, require_sourced_numbers: bool = False) -> dict:
    checked = validate(db, app_id, parse_reply(reply), require_sourced_numbers=require_sourced_numbers)
    return store(db, app_id, checked, source)


# ---------------------------------------------------------------------------
# Claude Code on this computer
# ---------------------------------------------------------------------------

def claude_code_status(cfg) -> dict:
    try:
        argv = shlex.split(cfg.claude_cmd)
    except ValueError:
        return {"available": False, "detail": "APPLYDESK_CLAUDE_CMD can't be parsed."}
    exe = shutil.which(argv[0]) if argv else None
    if not exe:
        return {"available": False, "detail": f"'{argv[0] if argv else ''}' not found on PATH. Install Claude Code and log in with your Claude account, or use copy-paste."}
    return {"available": True, "detail": exe}


def run_claude_code(cfg, prompt: str, runner=None) -> str:
    """Run Claude Code headless with the prompt on stdin, in an empty folder so it has no files to look at."""
    st = claude_code_status(cfg)
    if not st["available"]:
        raise RewriteError(st["detail"])
    argv = [st["detail"]] + shlex.split(cfg.claude_cmd)[1:]
    runner = runner or subprocess.run
    with tempfile.TemporaryDirectory() as td:
        try:
            p = runner(argv, input=prompt, capture_output=True, text=True, encoding="utf-8", cwd=td, timeout=cfg.claude_timeout)
        except subprocess.TimeoutExpired:
            raise RewriteError(f"Claude Code didn't answer within {cfg.claude_timeout} seconds. Try again, or use copy-paste.")
        except OSError as e:
            raise RewriteError(f"Couldn't start Claude Code ({e.__class__.__name__}: {e.strerror or e}).")
    out = (p.stdout or "").strip()
    if p.returncode != 0:
        err = (p.stderr or out or "").strip().splitlines()
        hint = err[-1][:300] if err else "no error message"
        raise RewriteError(f"Claude Code exited with code {p.returncode}: {hint}. If it isn't logged in, run `claude` once in a terminal.")
    try:  # --output-format json wraps the answer: {"type": "result", "is_error": false, "result": "..."}
        wrapped = json.loads(out)
        if isinstance(wrapped, dict) and "result" in wrapped:
            if wrapped.get("is_error"):
                raise RewriteError("Claude Code reported an error: " + str(wrapped.get("result") or "")[:300])
            return str(wrapped["result"])
    except json.JSONDecodeError:
        pass
    return out


def rewrite_with_claude_code(db: DB, cfg, app_id: int, runner=None) -> dict:
    return ingest_reply(db, app_id, run_claude_code(cfg, build_prompt(db, app_id), runner), "claude_code")


# ---------------------------------------------------------------------------
# Review: pending suggestions, accept, dismiss
# ---------------------------------------------------------------------------

def _bullet_by_key(content: dict, key: str):
    for si, ei, bi, s, e, b in iter_bullets(content):
        if f"b-{si}-{ei}-{bi}" == key:
            return s, e, b
    return None, None, None


def pending(db: DB, app_id: int) -> list[dict]:
    """Pending suggestions that still apply to the current version (the bullet text hasn't changed since)."""
    cur = current_version(db, app_id)
    rows = db.all("SELECT * FROM ai_suggestions WHERE application_id = ? AND status = 'pending' ORDER BY id", app_id)
    out = []
    for r in rows:
        r["combine"] = jload(r["combine_keys"], [])
        r["problems"] = jload(r["problems"], [])
        s, e, b = _bullet_by_key(cur["content"], r["bullet_key"]) if cur else (None, None, None)
        r["stale"] = not b or b["text"] != r["original"] or not bullet_on(e, b)
        r["where"] = _entry_label(e) if e else r["bullet_key"]
        r["combined_texts"] = []
        for k in r["combine"]:
            _, e2, b2 = _bullet_by_key(cur["content"], k)
            if not b2 or not bullet_on(e2, b2):
                r["stale"] = True
            else:
                r["combined_texts"].append(b2["text"])
        r["ok"] = not r["stale"]  # fact-check findings are shown as warnings; you decide
        out.append(r)
    return out


def accept(db: DB, app_id: int, ids: list[int]) -> int | None:
    """Apply the chosen suggestions as one new version. Fact-check findings don't block; they're noted in the change log."""
    rows = {r["id"]: r for r in pending(db, app_id)}
    chosen = [rows[i] for i in ids if i in rows and rows[i]["ok"]]
    if not chosen:
        return None
    cur = current_version(db, app_id)
    content = cur["content"]
    prefs = get_preferences(db)
    changes = []
    for r in chosen:
        s, e, b = _bullet_by_key(content, r["bullet_key"])
        if not b or b["text"] != r["original"]:
            continue  # an earlier suggestion in this batch merged it away
        merged = []
        for k in r["combine"]:
            _, e2, b2 = _bullet_by_key(content, k)
            if b2 and b2["include"]:
                b2["include"] = False
                b2["merged_into"] = r["bullet_key"]
                merged.append(b2["text"])
        fids = jload(r["fact_ids"], b["fact_ids"])
        changes.append({"type": "ai_rewrite", "where": _entry_label(e), "before": " + ".join([b["text"]] + merged),
                        "after": r["suggestion"], "fact_ids": fids,
                        "reason": "AI rewrite you accepted" + (f": {r['rationale']}" if r["rationale"] else ".") +
                                  (" Fact check flagged: " + "; ".join(r["problems"]) + "; you applied it anyway." if r["problems"]
                                   else " Checked: no numbers, tools or leadership claims beyond the linked facts.")})
        b.update({"text": r["suggestion"], "fact_ids": fids, "ai_rewrite": True, "edited": True,
                  "notes": check_bullet(r["suggestion"], prefs["avoid_words"], s["kind"]),
                  "competencies": competencies_of(r["suggestion"]), "responsibility": is_responsibility(r["suggestion"])})
    if not changes:
        return None
    if content.get("page_fit"):
        content["page_fit"]["stale"] = True
    vid = save_version(db, app_id, content, cur["changes"] + changes, "ai rewrite")
    with db.tx():
        for r in chosen:
            db.run("UPDATE ai_suggestions SET status = 'accepted', decided_at = ? WHERE id = ?", now(), r["id"])
    return vid


def dismiss(db: DB, app_id: int, ids: list[int] | None = None) -> None:
    if ids is None:
        db.run("UPDATE ai_suggestions SET status = 'dismissed', decided_at = ? WHERE application_id = ? AND status = 'pending'", now(), app_id)
    else:
        for i in ids:
            db.run("UPDATE ai_suggestions SET status = 'dismissed', decided_at = ? WHERE id = ? AND application_id = ?", now(), i, app_id)
