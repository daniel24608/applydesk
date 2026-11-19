"""Job import (pasted text, URLs, public job-board feeds), deduplication and scoring."""
from __future__ import annotations

import hashlib
import json
import logging
import re
from html import unescape
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from .db import DB, jdump, jload, now
from .fit import assess_fit
from .jd import guess_title_company, parse_jd
from .textutil import clean, norm

log = logging.getLogger("applydesk.jobs")

TRACKING_PARAMS = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "gh_src", "source", "ref",
                   "refid", "trk", "trackingid", "lever-source", "lever-origin", "src", "fbclid", "gclid", "mc_cid", "mc_eid"}

UA = "Mozilla/5.0 (X11; Linux x86_64) ApplyDesk/1.0 (personal job-search assistant)"


class ImportError_(Exception):
    """Raised when a posting can't be fetched. The UI offers manual paste instead."""


def canonical_url(url: str | None) -> str | None:
    if not url or not url.strip():
        return None
    u = url.strip()
    if not re.match(r"^https?://", u, re.I):
        u = "https://" + u
    p = urlparse(u)
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=False) if k.lower() not in TRACKING_PARAMS]
    path = re.sub(r"/+$", "", p.path) or "/"
    path = re.sub(r"/apply$", "", path)  # Lever/Greenhouse apply pages map to the posting
    return urlunparse((p.scheme.lower(), p.netloc.lower().removeprefix("www."), path, "", urlencode(sorted(q)), ""))


def desc_hash(description: str) -> str:
    return hashlib.sha256(norm(description).encode()).hexdigest()


def dedupe_key(company: str, title: str, location: str) -> str:
    return hashlib.sha1(f"{norm(company)}|{norm(title)}|{norm(location)}".encode()).hexdigest()


def find_duplicate(db: DB, canon: str | None, dhash: str) -> dict | None:
    if canon:
        j = db.one("SELECT * FROM jobs WHERE canonical_url = ?", canon)
        if j:
            return j
    return db.one("SELECT * FROM jobs WHERE desc_hash = ?", dhash)


def add_job(db: DB, *, title: str, company: str, description: str, url: str | None = None, location: str = "",
            source: str = "paste", source_ref: str | None = None, apply_url: str | None = None,
            remote_type: str | None = None, employment_type: str | None = None) -> tuple[int, bool, str]:
    """Insert a job unless it's a duplicate. Returns (job_id, created, message)."""
    description = (description or "").strip()
    if len(description) < 40:
        raise ValueError("The job description is too short to analyze. Paste the full posting text.")
    if not title or not company:
        gt, gc, gl = guess_title_company(description)
        title = title or gt
        company = company or gc
        location = location or gl
    canon = canonical_url(url)
    dh = desc_hash(description)
    dup = find_duplicate(db, canon, dh)
    if dup:
        if canon and not dup["canonical_url"]:
            db.run("UPDATE jobs SET url = ?, canonical_url = ?, updated_at = ? WHERE id = ?", url, canon, now(), dup["id"])
        return dup["id"], False, f"Already imported as job #{dup['id']} ({dup['title']} at {dup['company']})."
    dk = dedupe_key(company, title, location)
    possible = db.one("SELECT id FROM jobs WHERE dedupe_key = ?", dk)
    parsed = parse_jd(description, title)
    ts = now()
    jid = db.run(
        "INSERT INTO jobs (source, source_ref, url, canonical_url, apply_url, company, title, location, remote_type, "
        "employment_type, salary_text, description, desc_hash, dedupe_key, possible_duplicate_of, parsed, status, imported_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        source, source_ref, url, canon, apply_url or url, clean(company) or "Unknown company", clean(title) or "Untitled role",
        clean(location), remote_type or parsed.get("remote"), employment_type, parsed.get("salary_text"), description, dh, dk,
        possible["id"] if possible else None, jdump(parsed), "new", ts, ts)
    score_job(db, jid)
    log.info("job imported id=%s source=%s", jid, source)
    msg = f"Imported job #{jid}."
    if possible:
        msg += f" Similar to job #{possible['id']} (same company, title and location) — check it isn't the same posting."
    return jid, True, msg


def score_job(db: DB, job_id: int) -> dict:
    job = db.one("SELECT * FROM jobs WHERE id = ?", job_id)
    fit = assess_fit(db, job)
    db.run("UPDATE jobs SET fit = ?, fit_score = ?, dealbreaker_hits = ?, updated_at = ? WHERE id = ?",
           jdump(fit), fit["score"], jdump(fit["dealbreakers"]), now(), job_id)
    return fit


def rescore_all(db: DB) -> int:
    ids = [r["id"] for r in db.all("SELECT id FROM jobs WHERE status != 'archived'")]
    for i in ids:
        score_job(db, i)
    return len(ids)


def reparse_job(db: DB, job_id: int) -> None:
    job = db.one("SELECT * FROM jobs WHERE id = ?", job_id)
    db.run("UPDATE jobs SET parsed = ? WHERE id = ?", jdump(parse_jd(job["description"], job["title"])), job_id)
    score_job(db, job_id)


# ---------------------------------------------------------------------------
# HTML / URL import
# ---------------------------------------------------------------------------

def html_to_text(html: str) -> str:
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html or "", "html.parser")
    for t in soup(["script", "style", "noscript", "svg", "nav", "footer", "header", "form"]):
        t.decompose()
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for li in soup.find_all("li"):
        li.insert_before("\n- ")
    for tag in soup.find_all(["p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "section", "tr"]):
        tag.insert_before("\n")
        tag.insert_after("\n")
    text = soup.get_text()
    text = re.sub(r"[ \t ]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return "\n".join(l.strip() for l in text.splitlines()).strip()


def parse_posting_html(html: str, url: str) -> dict:
    """Extract a posting from HTML: prefer schema.org JobPosting JSON-LD (most ATS pages include it)."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html or "", "html.parser")
    for s in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(s.string or s.get_text() or "")
        except ValueError:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            d = stack.pop(0)
            if isinstance(d, dict) and "@graph" in d:
                stack.extend(d["@graph"])
                continue
            if isinstance(d, dict) and (d.get("@type") == "JobPosting" or "JobPosting" in (d.get("@type") or [])):
                org = d.get("hiringOrganization") or {}
                loc = d.get("jobLocation") or {}
                if isinstance(loc, list):
                    loc = loc[0] if loc else {}
                addr = (loc.get("address") or {}) if isinstance(loc, dict) else {}
                location = ", ".join(x for x in [addr.get("addressLocality"), addr.get("addressRegion"), addr.get("addressCountry") if isinstance(addr.get("addressCountry"), str) else None] if x)
                remote = "remote" if d.get("jobLocationType") == "TELECOMMUTE" else None
                return {"title": unescape(d.get("title") or ""), "company": unescape(org.get("name") if isinstance(org, dict) else str(org)),
                        "location": location, "description": html_to_text(d.get("description") or ""), "remote_type": remote,
                        "employment_type": d.get("employmentType") if isinstance(d.get("employmentType"), str) else None,
                        "url": url, "via": "json-ld"}
    title = (soup.find("h1").get_text(" ", strip=True) if soup.find("h1") else "") or (soup.title.get_text(strip=True) if soup.title else "")
    og_site = soup.find("meta", property="og:site_name")
    return {"title": title, "company": og_site["content"] if og_site and og_site.get("content") else "",
            "location": "", "description": html_to_text(str(soup.body or soup)), "remote_type": None,
            "employment_type": None, "url": url, "via": "page-text"}


def fetch_url(url: str, timeout: int = 15) -> dict:
    import requests
    try:
        r = requests.get(url, headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml"}, timeout=timeout, allow_redirects=True)
    except requests.RequestException as e:
        raise ImportError_(f"Couldn't reach the page ({e.__class__.__name__}). Paste the description manually.")
    if r.status_code in (401, 403, 429) or r.status_code >= 500:
        raise ImportError_(f"The site returned HTTP {r.status_code} (it may block automated access or require login). Paste the description manually.")
    if r.status_code >= 400:
        raise ImportError_(f"The page returned HTTP {r.status_code}. Check the link or paste the description manually.")
    info = parse_posting_html(r.text, r.url)
    if len(info["description"]) < 200:
        raise ImportError_("The page loaded but the posting text wasn't readable (it may render with JavaScript). Paste the description manually.")
    return info


def import_url(db: DB, url: str, timeout: int = 15) -> tuple[int, bool, str]:
    canon = canonical_url(url)
    if canon:
        dup = db.one("SELECT * FROM jobs WHERE canonical_url = ?", canon)
        if dup:
            return dup["id"], False, f"Already imported as job #{dup['id']}."
    info = fetch_url(url, timeout)
    return add_job(db, title=info["title"], company=info["company"], description=info["description"], url=url,
                   location=info["location"], source="url", source_ref=info["via"], remote_type=info["remote_type"],
                   employment_type=info["employment_type"])


# ---------------------------------------------------------------------------
# Public job-board feeds (no credentials required)
# ---------------------------------------------------------------------------

FEEDS = {
    "greenhouse": {"label": "Greenhouse job board", "url": "https://boards-api.greenhouse.io/v1/boards/{id}/jobs?content=true",
                   "help": "Board token, e.g. the 'acme' in boards.greenhouse.io/acme"},
    "lever": {"label": "Lever postings", "url": "https://api.lever.co/v0/postings/{id}?mode=json",
              "help": "Company slug, e.g. the 'acme' in jobs.lever.co/acme"},
    "ashby": {"label": "Ashby job board", "url": "https://api.ashbyhq.com/posting-api/job-board/{id}?includeCompensation=true",
              "help": "Board name, e.g. the 'acme' in jobs.ashbyhq.com/acme"},
}


def parse_feed(kind: str, data, identifier: str) -> list[dict]:
    out = []
    if kind == "greenhouse":
        for j in (data or {}).get("jobs", []):
            out.append({"title": j.get("title", ""), "company": identifier, "location": (j.get("location") or {}).get("name", ""),
                        "description": html_to_text(unescape(j.get("content") or "")), "url": j.get("absolute_url"),
                        "source_ref": str(j.get("id"))})
    elif kind == "lever":
        for j in data or []:
            parts = [j.get("descriptionPlain") or html_to_text(j.get("description") or "")]
            for l in j.get("lists", []) or []:
                parts.append(l.get("text", "") + ":\n" + html_to_text(l.get("content", "")))
            parts.append(j.get("additionalPlain") or "")
            cats = j.get("categories") or {}
            out.append({"title": j.get("text", ""), "company": identifier, "location": cats.get("location", ""),
                        "description": "\n\n".join(p for p in parts if p), "url": j.get("hostedUrl"),
                        "apply_url": j.get("applyUrl"), "source_ref": j.get("id"),
                        "remote_type": "remote" if (j.get("workplaceType") == "remote") else None})
    elif kind == "ashby":
        for j in (data or {}).get("jobs", []):
            out.append({"title": j.get("title", ""), "company": identifier, "location": j.get("location", ""),
                        "description": j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml") or ""),
                        "url": j.get("jobUrl"), "apply_url": j.get("applyUrl"), "source_ref": j.get("id"),
                        "remote_type": "remote" if j.get("isRemote") else None})
    return out


def title_matches(title: str, targets: list[str]) -> bool:
    if not targets:
        return True
    from .textutil import content_tokens
    tt = content_tokens(title)
    for t in targets:
        tk = content_tokens(t)
        if tk and len(tk & tt) / len(tk) >= 0.5:
            return True
    return False


def run_source(db: DB, source: dict, targets: list[str], timeout: int = 15, fetcher=None) -> dict:
    """Fetch a feed and import postings whose titles match target titles."""
    kind = source["kind"]
    spec = FEEDS[kind]
    url = spec["url"].format(id=source["identifier"])
    if fetcher is None:
        import requests

        def fetcher(u):
            r = requests.get(u, headers={"User-Agent": UA}, timeout=timeout)
            r.raise_for_status()
            return r.json()
    try:
        data = fetcher(url)
    except Exception as e:  # network or HTTP errors
        res = {"ok": False, "error": f"{e.__class__.__name__}: could not fetch feed"}
        db.run("UPDATE job_sources SET last_run_at = ?, last_result = ? WHERE id = ?", now(), jdump(res), source["id"])
        return res
    created = dup = skipped = 0
    for p in parse_feed(kind, data, source.get("label") or source["identifier"]):
        if not title_matches(p["title"], targets):
            skipped += 1
            continue
        try:
            _, was_created, _ = add_job(db, title=p["title"], company=p["company"], description=p["description"], url=p.get("url"),
                                        location=p.get("location", ""), source=f"feed:{kind}", source_ref=p.get("source_ref"),
                                        apply_url=p.get("apply_url"), remote_type=p.get("remote_type"))
            created += was_created
            dup += not was_created
        except ValueError:
            skipped += 1
    res = {"ok": True, "created": created, "duplicates": dup, "skipped": skipped}
    db.run("UPDATE job_sources SET last_run_at = ?, last_result = ? WHERE id = ?", now(), jdump(res), source["id"])
    return res


def list_jobs(db: DB, include_archived: bool = False) -> list[dict]:
    from .fit import rank_key
    rows = db.all("SELECT j.*, a.id AS app_id, a.status AS app_status FROM jobs j LEFT JOIN applications a ON a.job_id = j.id"
                  + ("" if include_archived else " WHERE j.status != 'archived'"))
    for r in rows:
        r["fit_obj"] = jload(r["fit"], {}) or {}
    return sorted(rows, key=rank_key)
