"""Links to leave off bank and finance applications.

You list links in Profile (e.g. a playful portfolio domain). For a job that looks like a bank or
finance employer, those links are dropped from the resume header; everywhere else they stay. Each
application can override the automatic choice."""
from __future__ import annotations

import json
import re

from .db import DB

CHOICES = ("auto", "include", "omit")

# Company names: generic banking words plus large US/global banks and finance firms.
_COMPANY_RE = re.compile(
    r"\b(bank|banks|banking|bancorp|bancshares|banco|credit union|financial (?:group|services|corp(?:oration)?)|"
    r"capital one|jp ?morgan|j\.p\. morgan|chase|goldman sachs|morgan stanley|wells fargo|citi|citigroup|citibank|"
    r"barclays|hsbc|ubs|santander|bny|bny mellon|pnc|truist|fifth third|keybank|key bank|huntington bancshares|"
    r"citizens financial|regions financial|comerica|ally financial|american express|amex|discover financial|"
    r"synchrony|charles schwab|schwab|fidelity investments|vanguard|blackrock|state street|northern trust|"
    r"usaa|navy federal|td bank|td securities|rbc|bmo|scotiabank)\b", re.I)
# Phrases that bank postings use and other employers almost never do.
_POSTING_PHRASES = ("member fdic", "equal housing lender", "bank holding company", "credit union", "retail banking",
                    "commercial banking", "consumer banking", "corporate banking", "investment banking",
                    "wealth management", "broker-dealer")
_BANK_WORD = re.compile(r"\bbank(?:s|ing)?\b", re.I)
_TITLE_RE = re.compile(r"\bbank(?:s|ing)?\b|\bfinancial services\b", re.I)


def link_key(url: str) -> str:
    """Compare links the way a reader would: no scheme, no www, no trailing slash, any case."""
    u = re.sub(r"^[a-z][a-z0-9+.-]*://", "", (url or "").strip(), flags=re.I)
    return re.sub(r"^www\.", "", u, flags=re.I).rstrip("/").casefold()


def bank_signals(job: dict) -> list[str]:
    """Why this job looks like a bank or finance employer (empty if it doesn't)."""
    reasons = []
    company = (job.get("company") or "").strip()
    m = _COMPANY_RE.search(company)
    if m:
        reasons.append(f"company name “{company}”")
    title = job.get("title") or ""
    if _TITLE_RE.search(title):
        reasons.append(f"job title “{title}”")
    desc = (job.get("description") or "").casefold()
    hits = [p for p in _POSTING_PHRASES if p in desc]
    if hits:
        reasons.append("posting mentions " + ", ".join(f"“{p}”" for p in hits[:3]))
    n = len(_BANK_WORD.findall(desc))
    if n >= 3:
        reasons.append(f"posting mentions banking {n} times")
    return reasons


def hidden_links(db: DB) -> list[str]:
    raw = db.val("SELECT bank_hidden_links FROM profile WHERE id = 1") or ""
    return [ln.strip() for ln in raw.splitlines() if ln.strip()]


def decision(db: DB, app_id: int) -> dict:
    """What the application does with the hidden links, and why."""
    app = db.one("SELECT * FROM applications WHERE id = ?", app_id) or {}
    job = db.one("SELECT * FROM jobs WHERE id = ?", app.get("job_id")) or {}
    links = hidden_links(db)
    choice = app.get("portfolio_link") if app.get("portfolio_link") in CHOICES else "auto"
    reasons = bank_signals(job)
    auto_omit = bool(reasons)
    omit = bool(links) and (choice == "omit" or (choice == "auto" and auto_omit))
    return {"links": links, "choice": choice, "auto_omit": auto_omit, "reasons": reasons, "omit": omit}


# ---------------------------------------------------------------------------
# Taking links out of a resume version
# ---------------------------------------------------------------------------

_SEP = r"(?:\$\s*\|\s*\$|\\textbar(?:\{\})?|\||\$\\cdot\$|\$\\bullet\$|\\quad|\\qquad|·|•|\\enspace|\\hspace\{[^}]*\})"
_SEP_BEFORE = re.compile(r"[ \t\r\n~]*" + _SEP + r"[ \t\r\n~]*$")
_SEP_AFTER = re.compile(r"^[ \t~]*" + _SEP + r"[ \t~]*")
_WRAPPERS = ("underline", "textbf", "textit", "emph", "texttt", "small", "footnotesize", "uline")


def _group_end(s: str, i: int) -> int | None:
    """s[i] is '{': index just past its matching '}'."""
    depth, j = 0, i
    while j < len(s):
        c = s[j]
        if c == "\\":
            j += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return j + 1
        j += 1
    return None


def _link_spans(header: str, keys: set[str]):
    for m in re.finditer(r"\\(href|url)\s*\{", header):
        url_end = _group_end(header, m.end() - 1)
        if url_end is None:
            continue
        url = header[m.end():url_end - 1]
        if link_key(url) not in keys:
            continue
        end = url_end
        if m.group(1) == "href":
            k = len(header[end:]) - len(header[end:].lstrip())
            if header[end + k:end + k + 1] == "{":
                end = _group_end(header, end + k) or end
        start = m.start()
        # \underline{\href{..}{..}} and similar one-argument wrappers go with the link.
        w = re.search(r"\\(" + "|".join(_WRAPPERS) + r")\s*\{\s*$", header[:start])
        if w and re.match(r"\s*\}", header[end:]):
            start = w.start()
            end += re.match(r"\s*\}", header[end:]).end()
        yield start, end


def remove_from_header(header: str, links: list[str]) -> tuple[str, list[str]]:
    """Remove each listed link (and one separator next to it) from a LaTeX header."""
    keys = {link_key(l) for l in links}
    removed = []
    while True:
        span = next(_link_spans(header, keys), None)
        if not span:
            break
        start, end = span
        removed.append(header[start:end])
        before, after = header[:start], header[end:]
        b = _SEP_BEFORE.search(before)
        if b:
            before = before[:b.start()]
        else:
            a = _SEP_AFTER.match(after)
            if a:
                after = after[a.end():]
        header = before + after
    if removed:
        # A line that held only the link leaves two line breaks in a row.
        header = re.sub(r"\\\\(\s*\\\\)+", r"\\\\", header)
        header = re.sub(r"[ \t]+\n", "\n", header)
    return header, removed


def apply(content: dict, links: list[str], omit: bool, master_header: str | None = None,
          all_links: list[str] | None = None) -> dict:
    """A copy of content with the hidden links left off (omit) or put back from the master (not omit)."""
    out = json.loads(json.dumps(content))
    contact = out.setdefault("contact", {})
    if all_links is not None:
        contact["links"] = list(all_links)
    if out.get("tex") and master_header is not None:
        out["tex"]["header"] = master_header
    if omit and links:
        keys = {link_key(l) for l in links}
        contact["links"] = [l for l in contact.get("links") or [] if link_key(l) not in keys]
        if out.get("tex") and out["tex"].get("header"):
            out["tex"]["header"], _ = remove_from_header(out["tex"]["header"], links)
    return out


def change_note(d: dict) -> dict:
    why = ("you chose to leave them off this application" if d["choice"] == "omit"
           else "this looks like a bank or finance job: " + "; ".join(d["reasons"]))
    return {"type": "link_omitted", "where": "Header", "before": ", ".join(d["links"]), "after": "",
            "reason": f"Left off because {why}. Use “Include it anyway” on the resume card to put it back."}


def on_new_version(db: DB, app_id: int, content: dict) -> tuple[dict, list[dict]]:
    """Called while a fresh resume version is built from the master."""
    d = decision(db, app_id)
    if not d["omit"]:
        return content, []
    return apply(content, d["links"], True), [change_note(d)]


def set_choice(db: DB, app_id: int, choice: str) -> int | None:
    """Store the per-application choice and save a new version if the resume changes."""
    from .packet import invalidate
    from .profile import current_master, get_profile
    from .tailor import current_version, save_version
    if choice not in CHOICES:
        raise ValueError(choice)
    db.run("UPDATE applications SET portfolio_link = ? WHERE id = ?", None if choice == "auto" else choice, app_id)
    ver = current_version(db, app_id)
    if not ver:
        return None
    d = decision(db, app_id)
    master = current_master(db) or {}
    st = master.get("structure") or {}
    master_header = (st.get("tex") or {}).get("header")
    profile_links = get_profile(db)["links_list"]
    all_links = profile_links or (st.get("contact") or {}).get("links") or []
    content = apply(ver["content"], d["links"], d["omit"], master_header, all_links)
    if content == ver["content"]:
        return None
    changes = [c for c in ver["changes"] if c.get("type") != "link_omitted"]
    if d["omit"]:
        changes.append(change_note(d))
    vid = save_version(db, app_id, content, changes, "portfolio link")
    invalidate(db, app_id, "Portfolio link changed.")
    return vid

