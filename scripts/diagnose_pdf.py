"""Diagnose why a PDF won't import:  python scripts/diagnose_pdf.py path/to/resume.pdf

Prints your Python and library versions and what each PDF reader extracts (character counts and
the first line only — not your resume text). Safe to paste the output when asking for help."""
from __future__ import annotations

import platform
import sys
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    path = Path(sys.argv[1]).expanduser()
    print(f"Python {platform.python_version()} at {sys.executable} ({platform.platform()})")
    for pkg in ("pdfplumber", "pdfminer.six", "pypdfium2", "pypdf", "flask", "python-docx", "reportlab"):
        try:
            print(f"  {pkg:13} {metadata.version(pkg)}")
        except metadata.PackageNotFoundError:
            print(f"  {pkg:13} NOT INSTALLED")
    if not path.exists():
        print(f"File not found: {path}")
        return 1
    print(f"File: {path.name}, {path.stat().st_size:,} bytes")
    from applydesk import resume_parser as R
    checks = [("pdfplumber (layout)", lambda p: "\n".join(l.text for l in R._pdf_layout_lines(p, [])))] + list(R._PLAIN_EXTRACTORS)
    for name, fn in checks:
        try:
            text = fn(path) or ""
            print(f"  {name:20} OK — {len(text.strip()):,} characters")
        except Exception as e:  # noqa: BLE001
            print(f"  {name:20} FAILED — {e.__class__.__name__}: {str(e)[:160]}")
    try:
        r = R.parse_resume(path)
        n = sum(len(s.get("entries", []) or []) for s in r.sections)
        print(f"Parsed: {len(r.sections)} section(s), {n} entr(ies). Notes: {r.layout_notes or 'none'}")
    except Exception as e:  # noqa: BLE001
        print(f"Parse FAILED — {e.__class__.__name__}: {str(e)[:300]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
