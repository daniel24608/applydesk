"""Fit a tailored resume to the master resume's page count.

Nothing is rewritten here: content is only left out (bullets, or whole project/activity entries),
least relevant to the posting first, and every cut is recorded as a change the user can undo by
re-checking the item in the editor. Readability comes before squeezing: body text size never
changes, margins never go below render.MIN_MARGIN_IN, and the compact layout is used only when the
resume cannot fit by leaving out content that has no relevance to the posting.
"""
from __future__ import annotations

import tempfile
import zipfile
from pathlib import Path

from .render import LAYOUTS, entry_on, pdf_pages, resume_pdf

DEFAULT_TARGET = 2
# Sections whose entries may be left out entirely once they are down to one bullet.
DROPPABLE_ENTRY_KINDS = {"projects", "leadership"}
# Bullets in these sections are never cut (degree details, GPA, coursework).
PROTECTED_KINDS = {"education"}
# Lower number = cut earlier when relevance ties.
CUT_PRIORITY = {"projects": 0, "leadership": 0, "other": 0, "experience": 1}


# ---------------------------------------------------------------------------
# Target page count
# ---------------------------------------------------------------------------

def master_page_target(master: dict | None) -> tuple[int, str]:
    """Page count of the uploaded master file. Falls back to DEFAULT_TARGET when it can't be read."""
    path = Path((master or {}).get("file_path") or "")
    try:
        if path.suffix.lower() == ".pdf" and path.exists():
            n = pdf_pages(path)
            if n > 0:
                return n, "master resume PDF"
        if path.suffix.lower() == ".docx" and path.exists():
            import re
            with zipfile.ZipFile(path) as z:
                app = z.read("docProps/app.xml").decode("utf-8", "replace")
            m = re.search(r"<Pages>(\d+)</Pages>", app)
            if m and int(m.group(1)) > 0:
                return int(m.group(1)), "master resume DOCX (page count saved by Word)"
    except Exception:  # unreadable file: use the default rather than fail tailoring
        pass
    return DEFAULT_TARGET, f"default ({DEFAULT_TARGET} pages; couldn't read a page count from your master file)"


# ---------------------------------------------------------------------------
# Cut plan
# ---------------------------------------------------------------------------

def _where(e: dict) -> str:
    return f"{e.get('title') or ''} — {e.get('org') or ''}".strip(" —")


def cut_plan(content: dict) -> list[dict]:
    """Order in which content would be left out, least relevant first.

    Rules: education is never cut; every experience entry keeps at least one bullet; a project or
    activity entry may be left out entirely once only one bullet remains. Ranked optional research
    can be dropped as well; ordinary sections keep at least one entry or line. Anything the user re-checked
    after a cut ("keep") is never cut again."""
    state = {}  # (si, ei) -> list of included bullet indexes
    lines_state = {}  # si -> list of included line indexes
    entries_on = {}  # si -> count of included entries
    for si, s in enumerate(content.get("sections", [])):
        if s.get("entries"):
            entries_on[si] = sum(1 for e in s["entries"] if entry_on(e))
            for ei, e in enumerate(s["entries"]):
                if entry_on(e):
                    state[(si, ei)] = [bi for bi, b in enumerate(e["bullets"]) if b["include"]]
        if s.get("lines"):
            lines_state[si] = [li for li, ln in enumerate(s["lines"]) if ln.get("include", True)]

    plan = []
    while True:
        cands = []
        for (si, ei), inc in state.items():
            s = content["sections"][si]
            kind = s["kind"]
            if kind in PROTECTED_KINDS:
                continue
            e = s["entries"][ei]
            prio = CUT_PRIORITY.get(kind, 0)
            cuttable = [i for i in inc if not e["bullets"][i].get("keep")]  # items you re-checked are never cut again
            if len(inc) > 1 and cuttable:
                bi = min(cuttable, key=lambda i: (e["bullets"][i].get("relevance", 0), -i))
                rel = e["bullets"][bi].get("relevance", 0)
                cands.append(((rel, prio, -len(inc), -bi), {"action": "cut_bullet", "si": si, "ei": ei, "bi": bi}))
            elif (len(inc) <= 1 and not e.get("keep") and len(cuttable) == len(inc)
                  and (e.get("optional_evidence")
                       or (kind in DROPPABLE_ENTRY_KINDS and entries_on.get(si, 0) > 1))):
                rel = max((e["bullets"][i].get("relevance", 0) for i in inc), default=0)
                cands.append(((rel, prio, 0, -ei), {"action": "drop_entry", "si": si, "ei": ei}))
        for si, inc in lines_state.items():
            cuttable = [i for i in inc if not content["sections"][si]["lines"][i].get("keep")]
            if len(inc) > 1 and cuttable:
                li = cuttable[-1]
                cands.append(((0, CUT_PRIORITY["other"], -len(inc), -li), {"action": "cut_line", "si": si, "li": li}))
        if not cands:
            return plan
        key, act = min(cands, key=lambda c: c[0])
        act["relevance"] = key[0]
        plan.append(act)
        if act["action"] == "cut_bullet":
            state[(act["si"], act["ei"])].remove(act["bi"])
        elif act["action"] == "drop_entry":
            del state[(act["si"], act["ei"])]
            entries_on[act["si"]] -= 1
        else:
            lines_state[act["si"]].remove(act["li"])


def apply_cuts(content: dict, plan: list[dict]) -> list[dict]:
    """Apply cuts in place and return one change record per cut."""
    changes = []
    target = (content.get("page_fit") or {}).get("target")
    pages = f"{target} page{'s' if target != 1 else ''}" if target else "the page limit"
    for act in plan:
        s = content["sections"][act["si"]]
        rel = act.get("relevance", 0)
        why = "no overlap with this posting's requirements" if not rel else f"relevance {rel} to this posting, lowest remaining"
        if act["action"] == "cut_bullet":
            e = s["entries"][act["ei"]]
            b = e["bullets"][act["bi"]]
            b["include"] = False
            b["fit_cut"] = True
            changes.append({"type": "fit_cut", "where": _where(e), "before": b["text"], "after": "", "fact_ids": b["fact_ids"],
                            "reason": f"Left out to fit {pages} ({why}). Re-check it in the editor to restore it."})
        elif act["action"] == "drop_entry":
            e = s["entries"][act["ei"]]
            e["include"] = False
            e["fit_cut"] = True
            fids = [f for b in e["bullets"] for f in b["fact_ids"]]
            changes.append({"type": "fit_cut", "where": _where(e), "before": "Whole entry", "after": "", "fact_ids": fids,
                            "reason": f"Entry left out to fit {pages} ({why}). Re-check “include entry” in the editor to restore it."})
        else:
            ln = s["lines"][act["li"]]
            ln["include"] = False
            ln["fit_cut"] = True
            changes.append({"type": "fit_cut", "where": s["heading"], "before": ln["text"], "after": "", "fact_ids": ln["fact_ids"],
                            "reason": f"Left out to fit {pages}. Re-check it in the editor to restore it."})
    return changes


# ---------------------------------------------------------------------------
# Fit
# ---------------------------------------------------------------------------

FIT_CHANGE_TYPES = {"fit_cut", "fit_layout", "fit_incomplete"}


def undo_fit(content: dict, changes: list[dict]) -> tuple[dict, list[dict]]:
    """Bring back everything a previous fit left out (items the user excluded themselves stay out)
    and drop the previous fit's change records, so a refit starts clean."""
    c = _copy(content)
    for s in c.get("sections", []):
        for e in s.get("entries", []) or []:
            if e.pop("fit_cut", False):
                e["include"] = True
            for b in e.get("bullets", []):
                if b.pop("fit_cut", False):
                    b["include"] = True
        for ln in s.get("lines", []) or []:
            if ln.pop("fit_cut", False):
                ln["include"] = True
    c.pop("layout", None)
    return c, [ch for ch in changes if ch.get("type") not in FIT_CHANGE_TYPES]


def _copy(content: dict) -> dict:
    import json
    return json.loads(json.dumps(content))


def _pages(content: dict, td: Path, n: list[int]) -> int:
    n[0] += 1
    return pdf_pages(resume_pdf(content, td / f"fit-{n[0]}.pdf"))


def fit_to_pages(content: dict, target: int, source: str = "") -> tuple[dict, list[dict]]:
    """Return (new content, changes) using the fewest cuts that fit `target` pages.

    Order of preference: (1) standard layout, leaving out only content with zero relevance;
    (2) compact layout (still >= 0.5in margins, same body size) with the fewest cuts;
    (3) if even every allowed cut doesn't fit, keep all allowed cuts and report it."""
    base = _copy(content)
    base["layout"] = dict(LAYOUTS["standard"])
    base["page_fit"] = {"target": target, "source": source}
    plan = cut_plan(base)
    # Relevance never decreases along the plan, so the zero-relevance cuts are a prefix of it.
    free = next((i for i, a in enumerate(plan) if a.get("relevance")), len(plan))

    def trial(layout: str, k: int) -> dict:
        c = _copy(base)
        c["layout"] = dict(LAYOUTS[layout])
        apply_cuts(c, plan[:k])
        return c

    def fewest(layout: str, lo: int, hi: int, td: Path, n: list[int]) -> int | None:
        """Smallest k in [lo, hi] that fits (page count only falls as content is removed)."""
        if _pages(trial(layout, hi), td, n) > target:
            return None
        while lo < hi:
            mid = (lo + hi) // 2
            if _pages(trial(layout, mid), td, n) <= target:
                hi = mid
            else:
                lo = mid + 1
        return lo

    renders = [0]
    with tempfile.TemporaryDirectory() as tmp:
        td = Path(tmp)
        start_pages = _pages(base, td, renders)
        layout, k, ok = "standard", 0, True
        if start_pages > target:
            k = fewest("standard", 0, free, td, renders)
            if k is None:
                layout = "compact"
                k = fewest("compact", 0, len(plan), td, renders)
                if k is None:
                    k, ok = len(plan), False
        out = trial(layout, k)
        final_pages = _pages(out, td, renders) if (k or layout != "standard") else start_pages

    changes = apply_cuts(_copy(base), plan[:k])  # same records as applied to `out`
    if layout != "standard":
        lay = LAYOUTS[layout]
        changes.append({"type": "fit_layout", "before": "Standard layout (0.75 in sides, 0.7 in top/bottom)",
                        "after": f"Compact layout ({lay['side_in']:g} in sides, {lay['top_in']:g} in top/bottom, tighter spacing)",
                        "reason": "Margins and spacing reduced (body text size unchanged, margins stay at 0.5 in or more) "
                                  "so relevant content isn't cut."})
    if not ok:
        changes.append({"type": "fit_incomplete", "before": "", "after": "",
                        "reason": f"Still {final_pages} pages after every allowed cut (target {target}). Uncheck more bullets "
                                  "yourself, or shorten long bullets. Education and one bullet per job are always kept."})
    out["page_fit"] = {"target": target, "source": source, "start_pages": start_pages, "pages": final_pages,
                       "layout": layout, "cuts": k, "ok": ok, "stale": False}
    return out, changes
