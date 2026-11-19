"""The default revision rubric: ATS match, action & impact, concision, responsibility,
competencies, presentation. Bullet-level checks and faithful (meaning-preserving) rewrites."""
from __future__ import annotations

import re

from .textutil import (COMPETENCY_CUES, GERUND_TO_PAST, PAST_VERBS, RESPONSIBILITY_CUES, VERBS, WEAK_OPENERS,
                       has_metric, norm, numbers_in, upper_first)

PRESENT_VERBS = set(VERBS.keys()) | {"improve", "increase", "reduce", "partner", "collaborate", "identify", "lead"}


def safe_rewrite(text: str) -> tuple[str, list[dict]]:
    """Meaning-preserving edits only. Returns (new_text, changes)."""
    changes = []
    t = text.strip()
    orig = t
    m = re.match(r"(?i)^(responsible for|duties included|tasked with|in charge of)\s+([a-z]+ing)\b\s*(.*)$", t)
    if m and m.group(2).lower() in GERUND_TO_PAST:
        new = upper_first(GERUND_TO_PAST[m.group(2).lower()]) + (" " + m.group(3) if m.group(3) else "")
        changes.append({"type": "action_verb", "before": t, "after": new,
                        "reason": f"'{m.group(1)} {m.group(2)}' → '{GERUND_TO_PAST[m.group(2).lower()]}': same meaning, leads with what you did."})
        t = new
    before = t
    t = re.sub(r"(?i)\bin order to\b", "to", t)
    t = re.sub(r"(?i)\bsuccessfully\s+", "", t)
    t = re.sub(r"(?i)\b(very|really)\s+", "", t)
    t = re.sub(r"(?i)\butiliz(e|es|ed|ing)\b", lambda mm: {"e": "use", "es": "uses", "ed": "used", "ing": "using"}[mm.group(1).lower()], t)
    t = re.sub(r"\s{2,}", " ", t).strip()
    t = upper_first(t)
    if t != before:
        changes.append({"type": "concision", "before": before, "after": t, "reason": "Removed filler words without changing meaning."})
    if t.endswith(".") and not t.endswith("etc."):
        t = t[:-1]
    return t, changes if t != orig or changes else []


def first_word(text: str) -> str:
    m = re.match(r"\s*([A-Za-z][A-Za-z\-]*)", text or "")
    return m.group(1).lower() if m else ""


def starts_with_action(text: str) -> bool:
    w = first_word(text)
    return bool(w) and (w in PAST_VERBS or w in PRESENT_VERBS or (w.endswith("ed") and len(w) > 4))


def check_bullet(text: str, avoid_words: list[str], section_kind: str = "experience") -> list[dict]:
    notes = []
    low = text.lower().strip()
    weak = None
    for pat, msg in WEAK_OPENERS:
        if re.search(pat, low):
            weak = msg
            notes.append({"code": "weak_opener", "severity": "flag", "message": msg})
            break
    if not weak and not starts_with_action(text) and section_kind != "skills":
        notes.append({"code": "no_action_verb", "severity": "warn", "message": "Begin with a precise action verb describing what you did."})
    if section_kind in ("experience", "projects", "leadership") and not has_metric(text):
        notes.append({"code": "no_metric", "severity": "info",
                      "message": "No number or scope. Add a verified outcome, or scope such as team size, volume, or frequency."})
    hits = [w for w in avoid_words if w and re.search(r"(?<![a-z])" + re.escape(w.lower()) + r"(?![a-z])", low)]
    if hits:
        notes.append({"code": "avoid_word", "severity": "warn", "message": "Avoid-listed wording: " + ", ".join(sorted(set(hits)))})
    if len(text) > 220:
        notes.append({"code": "too_long", "severity": "warn", "message": f"{len(text)} characters — consider tightening to ~1–2 lines."})
    if re.search(r"\b(we|our team|the team|our)\b", low):
        notes.append({"code": "team_attribution", "severity": "warn",
                      "message": "Mentions a team result — make sure your personal part is clear and the outcome is attributed accurately."})
    return notes


def is_responsibility(text: str) -> bool:
    low = " " + text.lower() + " "
    return any(c in low for c in RESPONSIBILITY_CUES)


def competencies_of(text: str) -> list[str]:
    low = " " + text.lower() + " "
    return [c for c, cues in COMPETENCY_CUES.items() if any(cue in low for cue in cues)]


def unverified_numbers(text: str, fact_texts: list[str]) -> list[str]:
    have = set()
    for ft in fact_texts:
        have |= numbers_in(ft)
    return sorted(n for n in numbers_in(text) if n not in have)


def repeated_openers(bullets: list[str]) -> list[str]:
    seen, dup = {}, []
    for b in bullets:
        w = first_word(b)
        if w:
            seen[w] = seen.get(w, 0) + 1
    for w, n in seen.items():
        if n > 1:
            dup.append(w)
    return dup


def word_repetition(text: str) -> list[str]:
    words = [w for w in norm(text).split() if len(w) > 5]
    out = []
    for w in set(words):
        if words.count(w) > 1:
            out.append(w)
    return out
