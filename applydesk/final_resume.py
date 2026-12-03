"""Render and check the exact resume offered after a pasted Claude reply."""
from __future__ import annotations

import json
import re
import shutil
import tempfile
from pathlib import Path

from . import ats, texresume
from .db import jload
from .pagefit import fit_to_pages, undo_fit
from .render import extract_text, extraction_check, pdf_pages, resume_docx, resume_lines, resume_pdf, sha256_file
from .tailor import claims_report
from .textailor import resume_filename
from .textutil import find_terms


def resume_format(app: dict) -> str:
    return "docx" if app["resume_format"] == "docx" else "pdf"


def _folder(cfg, app: dict, version: dict) -> Path:
    return cfg.files_dir / "applications" / str(app["id"]) / "final-resume" / str(version["id"]) / resume_format(app)


def _shown(content: dict) -> list[tuple[str, str]]:
    return [(e.get("title") or s["heading"], b["text"]) for s in content["sections"] for e in s.get("entries", []) or []
            if e.get("include", True) for b in e["bullets"] if b.get("include")]


def prepare(db, cfg, app: dict, job: dict, version: dict) -> dict:
    fmt = resume_format(app)
    folder = _folder(cfg, app, version)
    folder.mkdir(parents=True, exist_ok=True)
    content = version["content"]
    parsed = jload(job["parsed"], {})
    contact = content.get("contact") or {}
    filename = resume_filename(contact.get("name") or "Candidate", job["title"] or "Resume", fmt)

    with tempfile.TemporaryDirectory(dir=folder) as td:
        path = Path(td) / filename
        target = (content.get("page_fit") or {}).get("target")
        if fmt == "docx" and target and content.get("role_ranked"):
            # DOCX uses the single-column layout, which fits a different set of
            # bullets than the LaTeX template. Refit from the same ranked pool.
            content, _ = undo_fit({**content, "tex": None}, [])
            content, _ = fit_to_pages(content, target, "DOCX export")
        (resume_pdf if fmt == "pdf" else resume_docx)(content, path)
        text = extract_text(path)
        template_pdf = fmt == "pdf" and bool(content.get("tex"))
        expected = texresume.expected_lines(content) if template_pdf else resume_lines(content)
        extraction = extraction_check(path, expected, extracted=text)
        plain_layout = template_pdf and (texresume.last_render()["approximate"] or not extraction["ok"])
        if plain_layout:
            content = {**content, "tex": None}
            if target:
                if content.get("role_ranked"):
                    content, _ = undo_fit(content, [])
                content, _ = fit_to_pages(content, target, "Plain PDF export")
            resume_pdf(content, path)
            text = extract_text(path)
            extraction = extraction_check(path, resume_lines(content), extracted=text)

        section_headings = {s["heading"].strip().upper() for s in content["sections"]}
        headings = [line.strip() for line in text.splitlines() if line.strip().upper() in section_headings]
        present = set(find_terms(text, strict=False))
        required_terms, review_requirements = set(), []
        for requirement in parsed.get("essential", []):
            alternatives = re.search(r"\bor\b", requirement["text"], re.I)
            if not alternatives:
                required_terms.update(requirement["terms"])
            if alternatives or requirement["years"] or requirement["degree"] or not requirement["terms"]:
                review_requirements.append(requirement["text"])
        missing_terms = [parsed.get("terms", {}).get(term, term) for term in sorted(required_terms - present)]
        issues = []
        if not extraction["ok"]:
            issues.append("Some expected resume text is missing or out of order in the export.")
        if not contact.get("name") or not contact.get("email") or contact["email"].casefold() not in text.casefold():
            issues.append("Check that your name and email appear in the exported resume.")
        if claims_report(db, content)["blocking"]:
            issues.append("Some resume content refers to facts that need confirmation.")
        pages = pdf_pages(path) if fmt == "pdf" else None
        if pages and target and pages > target:
            issues.append(f"The PDF has {pages} pages. Your target is {target}.")
        if fmt == "docx" and target and content.get("role_ranked") and not content["page_fit"]["ok"]:
            issues.append(f"The DOCX layout exceeds the estimated page target of {target}.")

        benchmark = benchmark_error = None
        if cfg.benchmark_cmd and not issues:
            benchmark_file = Path(td) / "benchmark" / filename
            benchmark_file.parent.mkdir()
            shutil.copyfile(path, benchmark_file)
            payload = {"resume_file": str(benchmark_file), "resume_text": text, "sections": headings,
                       "job_description": job["description"], "job_title": job["title"], "company": job["company"]}
            try:
                benchmark = ats.run_benchmark_command(cfg.benchmark_cmd, payload, cfg.benchmark_timeout)
            except ats.BenchmarkUnavailable as exc:
                benchmark_error = str(exc)

        # The export layout can hold less than the saved version. Say exactly what this file leaves out.
        exported = set(_shown(content))
        fit_omitted = [{"where": where, "text": text} for where, text in _shown(version["content"]) if (where, text) not in exported]
        digest = sha256_file(path)
        report = {"filename": filename, "sha256": digest, "format": fmt, "fit_omitted": fit_omitted,
                  "extraction_ok": extraction["ok"], "plain_layout": plain_layout, "issues": issues,
                  "missing_terms": missing_terms, "review_requirements": review_requirements,
                  "benchmark": benchmark, "benchmark_error": benchmark_error, "benchmark_name": cfg.benchmark_name}
        artifact = folder / digest / filename
        artifact.parent.mkdir(exist_ok=True)
        path.replace(artifact)
        report_file = Path(td) / "report.json"
        report_file.write_text(json.dumps(report), encoding="utf-8")
        report_file.replace(folder / "report.json")
    return report


def prepared(cfg, app: dict, version: dict) -> tuple[dict | None, Path | None]:
    """Return only the checked artifact for the current version and attachment format."""
    folder = _folder(cfg, app, version)
    try:
        report = json.loads((folder / "report.json").read_text(encoding="utf-8"))
        digest, filename = report["sha256"], report["filename"]
        if not re.fullmatch(r"[0-9a-f]{64}", digest) or Path(filename).name != filename:
            return None, None
        path = folder / digest / filename
        if sha256_file(path) == digest:
            return report, path
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None, None
