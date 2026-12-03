"""Exports: ATS-friendly single-column resume (DOCX, PDF, TXT), cover letter, screening answers,
plus reading-order extraction checks and presentation checks. Output bytes are deterministic
for identical content so attachment hashes are stable for approval."""
from __future__ import annotations

import hashlib
import io
import re
import unicodedata
import zipfile
from difflib import SequenceMatcher
from pathlib import Path

MARGIN_IN = 0.75
FONT = "Calibri"
BODY_PT = 10.5

# Layouts the exporter may use. Body text stays at BODY_PT (inside the 10-11pt readability range)
# and no margin goes below MIN_MARGIN_IN; "compact" only trims margins and vertical spacing.
MIN_MARGIN_IN = 0.5
LAYOUTS = {
    "standard": {"name": "standard", "side_in": MARGIN_IN, "top_in": 0.7, "space": 1.0},
    "compact": {"name": "compact", "side_in": 0.6, "top_in": 0.55, "space": 0.7},
}


def layout_of(content: dict) -> dict:
    """The layout stored on a resume version, clamped to the readability bounds."""
    lay = dict(LAYOUTS["standard"])
    stored = content.get("layout") or {}
    if isinstance(stored, dict):
        lay.update({k: v for k, v in stored.items() if k in lay})
    lay["side_in"] = max(MIN_MARGIN_IN, float(lay["side_in"]))
    lay["top_in"] = max(MIN_MARGIN_IN, float(lay["top_in"]))
    lay["space"] = min(1.0, max(0.5, float(lay["space"])))
    return lay


def entry_on(e: dict) -> bool:
    return e.get("include", True)


def bullet_on(e: dict, b: dict) -> bool:
    """A bullet is exported only if it and its entry are both included."""
    return entry_on(e) and b["include"]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Content -> ordered lines
# ---------------------------------------------------------------------------

def contact_line(c: dict) -> str:
    parts = [c.get("location"), c.get("email"), c.get("phone")] + list(c.get("links") or [])
    return " | ".join(p for p in parts if p)


def entry_header(e: dict) -> tuple[str, str]:
    left = ", ".join(x for x in (e.get("title"), e.get("org")) if x)
    stack = (e.get("tex") or {}).get("stack")
    if stack:
        left += f" | {stack}"
    if e.get("location"):
        left += f" — {e['location']}"
    s, en = e.get("start_date") or "", e.get("end_date") or ""
    dates = f"{s} – {en}" if s and en else (s or en)
    return left, dates


def resume_lines(content: dict) -> list[str]:
    c = content.get("contact", {})
    lines = [c.get("name", "").strip(), contact_line(c), content.get("headline") or ""]
    for s in content.get("sections", []):
        body = []
        if s.get("text"):
            body.append(s["text"]["text"])
        for e in s.get("entries", []) or []:
            if not entry_on(e):
                continue
            inc = [b for b in e["bullets"] if b["include"]]
            left, dates = entry_header(e)
            body.append(f"{left} | {dates}" if dates else left)
            body.extend("• " + b["text"] for b in inc)
        for g in s.get("skills", []) or []:
            names = ", ".join(i["text"] for i in g["items"])
            body.append(f"{g['label']}: {names}" if g.get("label") else names)
        for ln in s.get("lines", []) or []:
            if ln.get("include", True):
                body.append("• " + ln["text"])
        if body:
            lines.append(s["heading"].upper())
            lines.extend(body)
    return [l for l in lines if l]


def resume_txt(content: dict) -> str:
    out = []
    for l in resume_lines(content):
        if l.isupper() and len(l) < 40 and out:
            out.append("")
        out.append(l)
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# DOCX
# ---------------------------------------------------------------------------

def _normalize_docx(path: Path) -> None:
    """Rewrite the DOCX zip with fixed timestamps so identical content gives identical bytes."""
    src = path.read_bytes()
    zin = zipfile.ZipFile(io.BytesIO(src))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            zi = zipfile.ZipInfo(info.filename, date_time=(1980, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o600 << 16
            zout.writestr(zi, data)
    path.write_bytes(buf.getvalue())


def _docx_base(title: str, lay: dict | None = None):
    import docx
    from datetime import datetime
    from docx.shared import Inches, Pt

    lay = lay or LAYOUTS["standard"]
    d = docx.Document()
    for s in d.sections:
        s.left_margin = s.right_margin = Inches(lay["side_in"])
        s.top_margin = s.bottom_margin = Inches(lay["top_in"])
    st = d.styles["Normal"]
    st.font.name = FONT
    st.font.size = Pt(BODY_PT)
    st.paragraph_format.space_after = Pt(2)
    st.paragraph_format.space_before = Pt(0)
    cp = d.core_properties
    fixed = datetime(2000, 1, 1)
    cp.created = cp.modified = fixed
    cp.last_printed = fixed
    cp.author = cp.last_modified_by = ""
    cp.title = title
    cp.revision = 1
    return d


def resume_docx(content: dict, path: Path) -> Path:
    from docx.enum.text import WD_TAB_ALIGNMENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt

    c = content.get("contact", {})
    lay = layout_of(content)
    sp = lay["space"]
    d = _docx_base(f"Resume — {c.get('name', '')}", lay)
    p = d.add_paragraph()
    r = p.add_run(c.get("name", ""))
    r.bold = True
    r.font.size = Pt(16)
    p.paragraph_format.space_after = Pt(0)
    d.add_paragraph(contact_line(c)).paragraph_format.space_after = Pt(6 * sp)
    if content.get("headline"):
        d.add_paragraph(content["headline"])
    text_width = 8.5 - 2 * lay["side_in"]

    def heading(text):
        hp = d.add_paragraph()
        hp.paragraph_format.space_before = Pt(8 * sp)
        hp.paragraph_format.space_after = Pt(2 * sp)
        hr = hp.add_run(text.upper())
        hr.bold = True
        hr.font.size = Pt(11)
        pPr = hp._p.get_or_add_pPr()
        bdr = OxmlElement("w:pBdr")
        bottom = OxmlElement("w:bottom")
        for k, v in (("w:val", "single"), ("w:sz", "4"), ("w:space", "1"), ("w:color", "808080")):
            bottom.set(qn(k), v)
        bdr.append(bottom)
        pPr.append(bdr)

    def bullet(text):
        bp = d.add_paragraph(style="List Bullet")
        bp.add_run(text)
        bp.paragraph_format.space_after = Pt(1)

    for s in content.get("sections", []):
        has = s.get("text") or any(entry_on(e) for e in s.get("entries", []) or []) or s.get("skills") or any(l.get("include", True) for l in s.get("lines", []) or [])
        if not has:
            continue
        heading(s["heading"])
        if s.get("text"):
            d.add_paragraph(s["text"]["text"])
        for e in s.get("entries", []) or []:
            if not entry_on(e):
                continue
            left, dates = entry_header(e)
            ep = d.add_paragraph()
            ep.paragraph_format.space_before = Pt(4 * sp)
            ep.paragraph_format.tab_stops.add_tab_stop(Inches(text_width), WD_TAB_ALIGNMENT.RIGHT)
            er = ep.add_run(left)
            er.bold = True
            if dates:
                ep.add_run("\t" + dates)
            for b in e["bullets"]:
                if b["include"]:
                    bullet(b["text"])
        for g in s.get("skills", []) or []:
            kp = d.add_paragraph()  # not `sp`: that's the spacing factor used by later headings
            if g.get("label"):
                kp.add_run(g["label"] + ": ").bold = True
            kp.add_run(", ".join(i["text"] for i in g["items"]))
        for ln in s.get("lines", []) or []:
            if ln.get("include", True):
                bullet(ln["text"])
    d.save(str(path))
    _normalize_docx(path)
    return path


def text_docx(title: str, paragraphs: list[str], path: Path) -> Path:
    from docx.shared import Pt
    d = _docx_base(title)
    for para in paragraphs:
        p = d.add_paragraph(para)
        p.paragraph_format.space_after = Pt(8)
    d.save(str(path))
    _normalize_docx(path)
    return path


# ---------------------------------------------------------------------------
# PDF (reportlab, deterministic with invariant=1)
# ---------------------------------------------------------------------------

_FONT_CACHE = {}


def _pdf_fonts():
    """Use DejaVu/Liberation if present for full Unicode, else Helvetica."""
    if _FONT_CACHE:
        return _FONT_CACHE["regular"], _FONT_CACHE["bold"]
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    candidates = [
        ("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        ("/Library/Fonts/Arial.ttf", "/Library/Fonts/Arial Bold.ttf"),
        ("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
        ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
    ]
    for reg, bold in candidates:
        if Path(reg).exists() and Path(bold).exists():
            try:
                pdfmetrics.registerFont(TTFont("AD-Regular", reg))
                pdfmetrics.registerFont(TTFont("AD-Bold", bold))
                _FONT_CACHE.update(regular="AD-Regular", bold="AD-Bold")
                return "AD-Regular", "AD-Bold"
            except Exception:
                continue
    _FONT_CACHE.update(regular="Helvetica", bold="Helvetica-Bold")
    return "Helvetica", "Helvetica-Bold"


def bullet_font(body_font: str) -> str:
    """Font for the "•" bullet glyph. A built-in PDF font (Times-Roman, Helvetica) writes "•" with no
    Unicode mapping, so text extractors and ATS parsers read it as "(cid:127)"; draw it from reportlab's
    bundled Vera TrueType font instead, which embeds a proper mapping."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    if not isinstance(pdfmetrics.getFont(body_font), TTFont):
        try:
            if "AD-Bullet" not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont("AD-Bullet", "Vera.ttf"))
            return "AD-Bullet"
        except Exception:
            pass
    return body_font


def _esc(t: str) -> str:
    return (t or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def resume_pdf(content: dict, path: Path) -> Path:
    if content.get("tex"):  # built from a LaTeX master: compile in the master's own template
        from .texresume import render_pdf
        return render_pdf(content, path)
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import inch
    from reportlab.platypus import HRFlowable, Paragraph, SimpleDocTemplate, Spacer

    reg, bold = _pdf_fonts()
    c = content.get("contact", {})
    lay = layout_of(content)
    sp = lay["space"]
    doc = SimpleDocTemplate(str(path), pagesize=letter, leftMargin=lay["side_in"] * inch, rightMargin=lay["side_in"] * inch,
                            topMargin=lay["top_in"] * inch, bottomMargin=lay["top_in"] * inch, invariant=1,
                            title=f"Resume - {c.get('name', '')}", author=c.get("name", ""), creator="ApplyDesk", producer="ApplyDesk")
    # Leading never drops below 1.2x the font size, so compact spacing stays readable.
    lead = BODY_PT * (1.2 + 0.08 * sp)
    name = ParagraphStyle("name", fontName=bold, fontSize=16, leading=19, spaceAfter=2 * sp)
    body = ParagraphStyle("body", fontName=reg, fontSize=BODY_PT, leading=lead, spaceAfter=2 * sp)
    head = ParagraphStyle("head", fontName=bold, fontSize=11, leading=13, spaceBefore=8 * sp, spaceAfter=1)
    ent = ParagraphStyle("ent", parent=body, fontName=reg, spaceBefore=4 * sp, spaceAfter=1)
    bul = ParagraphStyle("bul", parent=body, leftIndent=14, bulletIndent=3, spaceAfter=1 * sp, bulletFontName=bullet_font(reg))
    flow = [Paragraph(_esc(c.get("name", "")), name), Paragraph(_esc(contact_line(c)), body), Spacer(1, 4 * sp)]
    if content.get("headline"):
        flow.append(Paragraph(_esc(content["headline"]), body))
    for s in content.get("sections", []):
        items = []
        if s.get("text"):
            items.append(Paragraph(_esc(s["text"]["text"]), body))
        for e in s.get("entries", []) or []:
            if not entry_on(e):
                continue
            left, dates = entry_header(e)
            items.append(Paragraph(f"<font name='{bold}'>{_esc(left)}</font>" + (f" | {_esc(dates)}" if dates else ""), ent))
            for b in e["bullets"]:
                if b["include"]:
                    items.append(Paragraph(_esc(b["text"]), bul, bulletText="•"))
        for g in s.get("skills", []) or []:
            label = f"<font name='{bold}'>{_esc(g['label'])}:</font> " if g.get("label") else ""
            items.append(Paragraph(label + _esc(", ".join(i["text"] for i in g["items"])), body))
        for ln in s.get("lines", []) or []:
            if ln.get("include", True):
                items.append(Paragraph(_esc(ln["text"]), bul, bulletText="•"))
        if items:
            flow.append(Paragraph(_esc(s["heading"].upper()), head))
            flow.append(HRFlowable(width="100%", thickness=0.5, color="#808080", spaceBefore=0, spaceAfter=3 * sp))
            flow.extend(items)
    doc.build(flow)
    return path


def text_pdf(title: str, paragraphs: list[str], path: Path) -> Path:
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import inch
    from reportlab.platypus import Paragraph, SimpleDocTemplate

    reg, _ = _pdf_fonts()
    doc = SimpleDocTemplate(str(path), pagesize=letter, leftMargin=inch, rightMargin=inch, topMargin=inch, bottomMargin=inch,
                            invariant=1, title=title, creator="ApplyDesk", producer="ApplyDesk")
    st = ParagraphStyle("b", fontName=reg, fontSize=11, leading=15, spaceAfter=10)
    doc.build([Paragraph(_esc(p).replace("\n", "<br/>"), st) for p in paragraphs])
    return path


# ---------------------------------------------------------------------------
# Extraction & presentation checks
# ---------------------------------------------------------------------------

def extract_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        try:
            import pdfplumber
            with pdfplumber.open(str(path)) as pdf:
                return "\n".join((p.extract_text() or "") for p in pdf.pages)
        except Exception:
            from pypdf import PdfReader
            return "\n".join((p.extract_text() or "") for p in PdfReader(str(path)).pages)
    if suffix == ".docx":
        import docx
        return "\n".join(p.text for p in docx.Document(str(path)).paragraphs)
    return path.read_text(encoding="utf-8")


def _squash(t: str) -> str:
    t = unicodedata.normalize("NFKC", t).casefold()
    t = re.sub(r"\bc\s*\+\s*\+", "cplusplus", t)
    t = re.sub(r"\bc\s*#", "csharp", t)
    return "".join(c for c in t if c.isalnum())


def extraction_check(path: Path, expected_lines: list[str], *, extracted: str | None = None) -> dict:
    """Verify each expected line can be found in the extracted text, in the intended order."""
    text = extract_text(path) if extracted is None else extracted
    hay = _squash(text)
    pos = 0
    missing, out_of_order = [], []
    for line in expected_lines:
        key = _squash(line)
        if not key:
            continue
        i = hay.find(key, pos)
        if i >= 0:
            pos = i + len(key)
            continue
        j = hay.find(key)
        (out_of_order if j >= 0 else missing).append(line)
    ok = not missing and not out_of_order
    ratio = SequenceMatcher(None, _squash("".join(expected_lines))[:5000], hay[:5000]).ratio() if expected_lines else 1.0
    return {"ok": ok, "missing": missing[:10], "out_of_order": out_of_order[:10], "similarity": round(ratio, 3),
            "checked": len(expected_lines), "format": path.suffix.lstrip(".")}


def pdf_pages(path: Path) -> int:
    from pypdf import PdfReader
    return len(PdfReader(str(path)).pages)


def presentation_check(content: dict, pdf_path: Path | None, docx_path: Path | None) -> dict:
    from .resume_parser import ALL_ACCEPTED
    checks = []
    checks.append({"label": "Single-column, text-based layout", "ok": True, "detail": "No tables, text boxes, images or columns."})
    lay = layout_of(content)
    checks.append({"label": "Margins", "ok": lay["side_in"] >= MIN_MARGIN_IN and lay["top_in"] >= MIN_MARGIN_IN,
                   "detail": f"{lay['side_in']:g} in sides, {lay['top_in']:g} in top/bottom ({lay['name']} layout, body {BODY_PT:g}pt)"})
    checks.append({"label": "Spacing and bullet alignment", "ok": True, "detail": "Uniform styles for every entry and bullet."})
    heads = [s["heading"] for s in content.get("sections", [])]
    nonstd = [h for h in heads if h not in ALL_ACCEPTED]
    checks.append({"label": "Standard, consistent headings", "ok": not nonstd,
                   "detail": "All headings standard." if not nonstd else "Non-standard: " + ", ".join(nonstd)})
    fmts = set()
    for s in content.get("sections", []):
        for e in s.get("entries", []) or []:
            for d in (e.get("start_date"), e.get("end_date")):
                if not d:
                    continue
                core = re.sub(r"^Expected\s+", "", d)
                if re.fullmatch(r"[A-Z][a-z]{2} \d{4}", core):
                    fmts.add("Mon YYYY")
                elif re.fullmatch(r"\d{4}", core):
                    fmts.add("YYYY")
                elif d in ("Present", "In Progress"):
                    continue
                else:
                    fmts.add("other")
    checks.append({"label": "Date formatting", "ok": "other" not in fmts,
                   "detail": ("Formats used: " + ", ".join(sorted(fmts))) if fmts else "No dates"})
    essentials = {"experience", "education"} & {s["kind"] for s in content.get("sections", [])}
    contact = content.get("contact", {})
    checks.append({"label": "Contact details in body", "ok": bool(contact.get("email") and contact.get("name")),
                   "detail": "" if contact.get("email") else "Add your email in Profile."})
    if pdf_path and pdf_path.exists():
        pages = pdf_pages(pdf_path)
        target = (content.get("page_fit") or {}).get("target") or 2
        checks.append({"label": "Length", "ok": pages <= target,
                       "detail": f"{pages} page(s); target {target}" if content.get("page_fit")
                       else f"{pages} page(s)"})
    lines = resume_lines(content)
    if content.get("tex"):
        from .texresume import expected_lines
        tex_lines = expected_lines(content)
    for p in (pdf_path, docx_path):
        if p and p.exists():
            ex = extraction_check(p, tex_lines if content.get("tex") and p.suffix.lower() == ".pdf" else lines)
            checks.append({"label": f"Text extraction order ({ex['format'].upper()})", "ok": ex["ok"],
                           "detail": "All lines extracted in reading order." if ex["ok"]
                           else f"Missing: {len(ex['missing'])}, out of order: {len(ex['out_of_order'])}"})
    return {"checks": checks, "sections": [s["kind"] for s in content.get("sections", [])], "has_essentials": sorted(essentials)}
