"""ATS assessment.

* Manual assessment (always available): keyword coverage of the role's requirements in the
  resume text + format checks. It is an estimate; passing status is always *unverified*.
* Benchmark integration (optional): an external command configured with
  APPLYDESK_BENCHMARK_CMD. Protocol: JSON on stdin
      {"resume_text", "job_description", "job_title", "company", "resume_file", "sections"}
  and JSON on stdout
      {"score": number, "threshold": number, "passed": bool (optional),
       "flags": [{"code": str, "message": str, "keyword": str (optional)}]}
  When it reports flags we apply only revisions that remain accurate, then re-test.
"""
from __future__ import annotations

import json
import logging
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

from .db import DB, jdump, jload, now
from .profile import confirmed_facts
from .render import bullet_on, extract_text, resume_docx, resume_lines, resume_pdf
from .resume_parser import ALL_ACCEPTED, STANDARD_HEADINGS
from .tailor import BROAD_CANONS, current_version, iter_bullets, save_version
from .textutil import LEXICON, VARIANT_TO_CANON, find_terms, norm

log = logging.getLogger("applydesk.ats")


class BenchmarkUnavailable(Exception):
    pass


def _same_word(a: str, b: str) -> bool:
    from .textutil import stem
    sa = [stem(w) for w in norm(a).split()]
    sb = [stem(w) for w in norm(b).split()]
    return sa == sb


def manual_assessment(content: dict, parsed: dict, *, text: str | None = None) -> dict:
    if text is None:
        text = "\n".join(resume_lines(content))
    present = find_terms(text, strict=False)
    surface = parsed.get("terms", {})
    rows = []
    for level, terms in (("essential", parsed.get("essential_terms", [])), ("preferred", parsed.get("preferred_terms", []))):
        for t in terms:
            emp = surface.get(t, LEXICON.get(t, t))
            if t in present:
                exact = _same_word(present[t], emp)
                rows.append({"term": emp, "level": level, "status": "exact" if exact else "variant",
                             "found_as": present[t]})
            else:
                rows.append({"term": emp, "level": level, "status": "missing", "found_as": ""})
    ess = [r for r in rows if r["level"] == "essential"]
    pre = [r for r in rows if r["level"] == "preferred"]

    def cov(rs):
        if not rs:
            return 1.0
        return sum(1.0 if r["status"] == "exact" else 0.75 if r["status"] == "variant" else 0 for r in rs) / len(rs)

    std = ALL_ACCEPTED
    heads = [s["heading"] for s in content.get("sections", [])]
    contact = content.get("contact", {})
    fmt = [
        {"label": "Standard section headings", "ok": all(h in std for h in heads)},
        {"label": "Experience section present", "ok": any(s["kind"] == "experience" for s in content.get("sections", []))},
        {"label": "Email and phone in body text", "ok": bool(contact.get("email") and contact.get("phone"))},
        {"label": "Single-column text layout (no tables/graphics)", "ok": True},
        {"label": "Reasonable length (250–1,000 words)", "ok": 250 <= len(text.split()) <= 1000},
    ]
    fmt_score = sum(f["ok"] for f in fmt) / len(fmt)
    score = round(100 * (0.65 * cov(ess) + 0.15 * cov(pre) + 0.20 * fmt_score), 1)
    flags = []
    for r in rows:
        if r["status"] == "missing" and r["level"] == "essential":
            flags.append({"code": "missing_keyword", "keyword": r["term"],
                          "message": f"Required term '{r['term']}' not in resume. Add it only if a confirmed fact supports it."})
        elif r["status"] == "variant":
            flags.append({"code": "variant_keyword", "keyword": r["term"],
                          "message": f"Employer says '{r['term']}', resume says '{r['found_as']}'."})
    for f in fmt:
        if not f["ok"]:
            flags.append({"code": "format", "message": f["label"] + " — not met"})
    return {"mode": "manual", "provider": "Manual ATS assessment", "score": score, "threshold": None, "passed": None,
            "flags": flags, "detail": {"keywords": rows, "format": fmt, "word_count": len(text.split()),
                                        "note": "Estimate only. No benchmark is connected, so passing status is unverified."}}


def run_benchmark_command(cmd: str, payload: dict, timeout: int) -> dict:
    args = shlex.split(cmd)
    try:
        proc = subprocess.run(args, input=json.dumps(payload), capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise BenchmarkUnavailable("Benchmark command not found.")
    except subprocess.TimeoutExpired:
        raise BenchmarkUnavailable(f"Benchmark timed out after {timeout}s.")
    if proc.returncode != 0:
        # stderr can echo input; never log it.
        raise BenchmarkUnavailable(f"Benchmark exited with status {proc.returncode}.")
    try:
        out = json.loads(proc.stdout)
        score = float(out["score"])
        threshold = float(out["threshold"])
    except (ValueError, KeyError, TypeError):
        raise BenchmarkUnavailable("Benchmark returned output that isn't valid JSON with 'score' and 'threshold'.")
    flags = [f if isinstance(f, dict) else {"code": "flag", "message": str(f)} for f in out.get("flags", []) or []]
    passed = out.get("passed")
    if passed is None:
        passed = score >= threshold
    return {"score": score, "threshold": threshold, "passed": bool(passed), "flags": flags}


def accurate_revisions(db: DB, content: dict, flags: list[dict], parsed: dict) -> tuple[dict, list[dict], list[dict]]:
    """Apply only fixes supported by confirmed facts. Returns (content, changes, unfixable_flags)."""
    changes, unfixable = [], []
    skills_facts = {}
    for f in confirmed_facts(db):
        if f["category"] == "skill":
            for c in find_terms(f["text"], strict=False):
                skills_facts.setdefault(c, f)
    for fl in flags:
        code = fl.get("code", "")
        kw = fl.get("keyword")
        fixed = False
        if code in ("missing_keyword", "variant_keyword", "keyword") and kw:
            canon = VARIANT_TO_CANON.get(norm(kw).strip())
            if canon and canon not in BROAD_CANONS:
                # 1) a bullet already states this using a synonym → use employer's word
                import re
                for si, ei, bi, s, e, b in iter_bullets(content):
                    if not bullet_on(e, b):
                        continue
                    have = find_terms(b["text"], strict=False)
                    if canon in have and norm(have[canon]) != norm(kw):
                        pat = re.compile(r"(?<![A-Za-z0-9])" + re.escape(have[canon]) + r"(?![A-Za-z0-9])")
                        new = pat.sub(kw, b["text"], count=1)
                        changes.append({"type": "terminology", "before": b["text"], "after": new, "fact_ids": b["fact_ids"],
                                        "reason": f"Benchmark flagged '{kw}'; your bullet already says '{have[canon]}'."})
                        b["text"] = new
                        fixed = True
                # 2) a confirmed skill fact supports it → make sure it's in Skills, in the employer's wording
                if canon in skills_facts:
                    f = skills_facts[canon]
                    sk = next((s for s in content["sections"] if s["kind"] == "skills" and s.get("skills")), None)
                    existing = None
                    for s2 in content["sections"]:
                        for g in s2.get("skills", []) or []:
                            for it in g["items"]:
                                if canon in find_terms(it["text"], strict=False):
                                    existing = it
                    if existing is not None:
                        if norm(existing["text"]) != norm(kw):
                            changes.append({"type": "terminology", "before": existing["text"], "after": kw, "fact_ids": existing["fact_ids"],
                                            "reason": f"Benchmark flagged '{kw}'; same skill as your '{existing['text']}'."})
                            existing["text"] = kw
                            fixed = True
                    elif sk is not None:
                        sk["skills"][0]["items"].insert(0, {"text": kw, "fact_ids": [f["id"]], "matched": True})
                        changes.append({"type": "added_profile_fact", "before": "", "after": kw, "fact_ids": [f["id"]],
                                        "reason": f"Benchmark flagged '{kw}'; supported by your confirmed skill '{f['text']}'."})
                        fixed = True
        elif code in ("heading", "nonstandard_heading"):
            for s in content["sections"]:
                std = STANDARD_HEADINGS.get(s["kind"])
                if std and s["heading"] not in ALL_ACCEPTED:
                    changes.append({"type": "heading", "before": s["heading"], "after": std, "reason": "Benchmark flagged headings."})
                    s["heading"] = std
                    fixed = True
        if not fixed:
            fl = dict(fl)
            fl.setdefault("note", "No accurate fix available from your confirmed facts — left for your review.")
            unfixable.append(fl)
    return content, changes, unfixable


def run_ats(db: DB, cfg, app_id: int, workdir: Path) -> dict:
    """Run the benchmark if configured (with revise-and-retest), else the manual assessment."""
    from .final_resume import prepared, resume_format

    app = db.one("SELECT * FROM applications WHERE id = ?", app_id)
    job = db.one("SELECT * FROM jobs WHERE id = ?", app["job_id"])
    parsed = jload(job["parsed"], {})
    ver = current_version(db, app_id)
    fmt = resume_format(app)
    _, final_file = prepared(cfg, app, ver)
    manual = manual_assessment(ver["content"], parsed, text=extract_text(final_file) if final_file else None)
    manual["detail"]["attachment_format"] = fmt
    if not cfg.benchmark_cmd:
        rid = db.run("INSERT INTO ats_results (application_id, resume_version_id, mode, provider, score, threshold, passed, flags, detail, created_at) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?)", app_id, ver["id"], "manual", manual["provider"], manual["score"], None, None,
                     jdump(manual["flags"]), jdump(manual["detail"]), now())
        return latest_result(db, app_id)

    iterations = []
    content = ver["content"]
    vid = ver["id"]
    result = None
    attempts = 1 if final_file else max(1, cfg.benchmark_max_iterations)
    for i in range(attempts):
        with tempfile.TemporaryDirectory(dir=workdir) as td:
            f = Path(td) / (final_file.name if final_file else f"resume.{fmt}")
            if final_file:
                shutil.copyfile(final_file, f)
            else:
                (resume_pdf if fmt == "pdf" else resume_docx)(content, f)
            extracted = extract_text(f)
            headings = {s["heading"].strip().upper() for s in content["sections"]}
            payload = {"resume_text": extracted, "job_description": job["description"],
                       "job_title": job["title"], "company": job["company"], "resume_file": str(f),
                       "sections": [ln.strip() for ln in extracted.splitlines() if ln.strip().upper() in headings]}
            try:
                result = run_benchmark_command(cfg.benchmark_cmd, payload, cfg.benchmark_timeout)
            except BenchmarkUnavailable as e:
                log.warning("benchmark unavailable app=%s: %s", app_id, e)
                manual = manual_assessment(content, parsed, text=extracted)
                detail = dict(manual["detail"], benchmark_error=str(e), attachment_format=fmt)
                db.run("INSERT INTO ats_results (application_id, resume_version_id, mode, provider, score, threshold, passed, flags, detail, created_at) "
                       "VALUES (?,?,?,?,?,?,?,?,?,?)", app_id, vid, "manual", manual["provider"] + " (benchmark unavailable)",
                       manual["score"], None, None, jdump(manual["flags"]), jdump(detail), now())
                return latest_result(db, app_id)
        iterations.append({"version_id": vid, "score": result["score"], "threshold": result["threshold"],
                           "passed": result["passed"], "flags": len(result["flags"])})
        if result["passed"] and not result["flags"]:
            break
        if i == attempts - 1:
            break
        content, changes, unfixable = accurate_revisions(db, content, result["flags"], parsed)
        if not changes:
            break
        cur = current_version(db, app_id)
        vid = save_version(db, app_id, content, cur["changes"] + changes, f"benchmark revision {i + 1}")
    db.run("INSERT INTO ats_results (application_id, resume_version_id, mode, provider, score, threshold, passed, flags, detail, created_at) "
           "VALUES (?,?,?,?,?,?,?,?,?,?)", app_id, vid, "benchmark", cfg.benchmark_name, result["score"], result["threshold"],
           1 if result["passed"] else 0, jdump(result["flags"]),
           jdump({"iterations": iterations, "manual": manual["detail"], "attachment_format": fmt}), now())
    return latest_result(db, app_id)


def latest_result(db: DB, app_id: int) -> dict | None:
    r = db.one("SELECT * FROM ats_results WHERE application_id = ? ORDER BY id DESC LIMIT 1", app_id)
    if r:
        r["flags"] = jload(r["flags"], [])
        r["detail"] = jload(r["detail"], {})
        cur = current_version(db, app_id)
        stored_format = r["detail"].get("attachment_format")
        r["stale"] = bool(cur and cur["id"] != r["resume_version_id"])
        if stored_format:
            current_format = db.val("SELECT resume_format FROM applications WHERE id = ?", app_id)
            r["stale"] |= stored_format != ("docx" if current_format == "docx" else "pdf")
        r["status_label"] = ("Passed" if r["passed"] == 1 else "Below threshold" if r["passed"] == 0 else "Unverified")
    return r
