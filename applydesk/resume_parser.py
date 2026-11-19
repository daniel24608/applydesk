"""Parse a resume file (DOCX, PDF, TXT/MD) into contact info, sections, entries and bullets.

The parser is heuristic. Everything it produces is shown to the user for review and
confirmation before it can be used in an application.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .textutil import DATE_RANGE_RE, clean, extract_date_range, fmt_date, norm

BULLET_CHARS = "•●▪■◦‣∙·*-–—►▸➢✓o"
_BULLET_GLYPHS = "•●▪■◦‣∙·*►▸➢✓❖➤⁃\uf0b7\uf0a7\uf076\uf0d8\uf0fc\uf06c\uf0a8"
_BULLET_RE = re.compile(r"^\s*(\(cid:\d+\)|[" + _BULLET_GLYPHS + r"]|[-–—](?=\s)|o(?=\s{1,3}[A-Z])|\d{1,2}[.)](?=\s))\s*")
_PRIVATE_USE = re.compile(r"[\ue000-\uf8ff]|\(cid:\d+\)")
_BOLD_FONT = re.compile(r"bold|black|heavy|semibold|demi|cmbx|sfbx|-bd\b|,b\b", re.I)
GAP = " | "  # stands in for a tab stop or right-aligned column

# Wrapped-line detection
CONNECT_END = re.compile(r"(&|,|;|/|\+|\b(and|or|of|in|on|for|with|to|the|a|an|across|from|by|via|using|including|into|at|as|than|per))$", re.I)
DETAIL_LABEL = re.compile(r"^(relevant\s+)?(coursework|courses|gpa|honou?rs|awards|minor|concentration|thesis|activities|"
                          r"achievements|technologies|tech stack|tools used|dean'?s list|study abroad|scholarships?)\b\s*[:\-–]", re.I)
DEGREE_DETAIL = re.compile(r",\s*(?=(GPA|Minor|Concentration|Honou?rs|Cum Laude|Magna Cum Laude|Summa Cum Laude|Dean'?s List)\b)", re.I)
US_STATES = set("AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR "
                "PA RI SC SD TN TX UT VT VA WA WV WI WY DC PR ON BC QC AB MB NS NB NL SK UK".split())
CITY_PREFIX = {"ann", "new", "san", "los", "las", "salt", "lake", "st.", "st", "saint", "fort", "ft.", "grand", "santa", "el",
               "kansas", "oklahoma", "palo", "mountain", "long", "baton", "little", "des", "cedar", "sioux", "jersey", "carson",
               "bay", "college", "overland", "west", "east", "north", "south", "rapid", "green", "corpus", "port", "coral",
               "boca", "daly", "menlo", "redwood", "half", "cape", "virginia", "iowa", "traverse", "royal", "grosse",
               "farmington", "bloomfield", "sterling", "rancho", "costa", "pompano", "winston", "chapel", "research",
               "silver", "falls", "park", "beverly", "culver", "foster", "union", "jefferson", "eau", "la", "le", "mc",
               "city", "pointe", "rock", "spring", "springs", "hot", "white", "black", "red", "elk", "glen", "oak", "cherry"}

SECTION_MAP = {
    "summary": ["summary", "professional summary", "profile", "professional profile", "objective", "career objective",
                "about me", "about", "overview", "career summary", "qualifications summary", "summary of qualifications"],
    "experience": ["experience", "work experience", "professional experience", "employment", "employment history",
                   "work history", "relevant experience", "career history", "professional background",
                   "industry experience", "internships", "internship experience", "where i've worked",
                   "research experience", "research positions", "teaching experience", "work and research experience",
                   "work & research experience", "professional and research experience", "relevant work experience"],
    "projects": ["projects", "selected projects", "personal projects", "academic projects", "key projects",
                 "technical projects", "research projects", "project experience"],
    "education": ["education", "academic background", "education and training", "academics", "education & training"],
    "skills": ["skills", "technical skills", "core competencies", "competencies", "skills & tools", "skills and tools",
               "tools", "technologies", "key skills", "areas of expertise", "expertise", "skills & interests",
               "skills and interests", "technical proficiencies", "languages & tools", "core skills", "additional skills"],
    "leadership": ["leadership", "leadership experience", "positions of responsibility", "activities", "extracurricular",
                   "extracurricular activities", "leadership & activities", "leadership and activities",
                   "volunteer", "volunteer experience", "volunteering", "community involvement", "service"],
    "awards": ["awards", "honors", "honours", "awards & honors", "awards and honors", "achievements",
               "accomplishments", "honors & awards", "honors and awards", "recognition"],
    "certifications": ["certifications", "certificates", "licenses", "licenses & certifications",
                       "certifications & licenses", "professional certifications", "licenses and certifications"],
    "publications": ["publications", "papers", "presentations", "publications & presentations", "research"],
    "languages": ["languages", "language skills"],
    "interests": ["interests", "hobbies", "personal interests"],
}
STANDARD_HEADINGS = {
    "summary": "Summary", "experience": "Experience", "projects": "Projects", "education": "Education",
    "skills": "Skills", "leadership": "Leadership & Activities", "awards": "Awards", "certifications": "Certifications",
    "publications": "Publications", "languages": "Languages", "interests": "Interests", "other": "Additional Information",
}
# Headings ATS parsers reliably recognize. A heading already in this set is kept as written.
ACCEPTED_HEADINGS = {
    "summary": {"Summary", "Professional Summary", "Profile", "Objective", "Career Summary"},
    "experience": {"Experience", "Work Experience", "Professional Experience", "Relevant Experience", "Employment History", "Work History",
                   "Research Experience", "Teaching Experience"},
    "projects": {"Projects", "Selected Projects", "Academic Projects", "Personal Projects"},
    "education": {"Education"},
    "skills": {"Skills", "Technical Skills", "Core Competencies", "Skills & Tools"},
    "leadership": {"Leadership", "Leadership & Activities", "Leadership Experience", "Activities", "Volunteer Experience",
                   "Volunteering", "Leadership and Activities", "Extracurricular Activities"},
    "awards": {"Awards", "Honors", "Awards & Honors", "Honors & Awards", "Achievements"},
    "certifications": {"Certifications", "Licenses & Certifications", "Certifications & Licenses", "Licenses"},
    "publications": {"Publications"},
    "languages": {"Languages"},
    "interests": {"Interests"},
}
ALL_ACCEPTED = set().union(*ACCEPTED_HEADINGS.values()) | {"Additional Information"}


def standard_heading(kind: str, heading: str) -> str:
    h = (heading or "").strip()
    titled = h.title() if h.isupper() else h
    for cand in ACCEPTED_HEADINGS.get(kind, set()):
        if cand.lower() == titled.lower():
            return cand
    return STANDARD_HEADINGS.get(kind, titled)


ENTRY_KINDS = {"experience": "position", "projects": "project", "leadership": "leadership", "education": "education"}

_HEADING_LOOKUP = {}
for _kind, _names in SECTION_MAP.items():
    for _n in _names:
        _HEADING_LOOKUP[norm(_n).strip()] = _kind

ORG_HINTS = re.compile(r"\b(inc|llc|ltd|corp|corporation|company|co\.|university|college|school|institute|academy|"
                       r"labs?|group|technologies|technology|systems|solutions|bank|hospital|agency|foundation|"
                       r"partners|associates|consulting|studio|ventures|council|department|club|society|association|"
                       r"center|centre|organization|nonprofit|federal|county|city of)\b", re.I)
TITLE_HINTS = re.compile(r"\b(engineer|analyst|manager|intern|associate|director|developer|designer|coordinator|"
                         r"specialist|consultant|lead|assistant|scientist|president|officer|chair|representative|"
                         r"researcher|fellow|volunteer|founder|co-founder|captain|tutor|administrator|architect|"
                         r"technician|accountant|editor|writer|strategist|advisor|head|vp|vice president|member|"
                         r"treasurer|secretary|organizer|instructor|teaching assistant|ta|clerk|cashier|supervisor|"
                         r"owner|partner|principal|executive|agent|nurse|teacher|producer|planner|buyer|recruiter)\b", re.I)
DEGREE_HINTS = re.compile(r"\b(b\.?s\.?|b\.?a\.?|bachelor|m\.?s\.?|m\.?a\.?|master|mba|ph\.?d|doctorate|associate'?s?|"
                          r"diploma|certificate|minor|major|b\.?eng|m\.?eng|bsc|msc|ba|bs|ms|ma|jd|md)\b", re.I)
LOCATION_RE = re.compile(r"^((?i:remote|hybrid|on-?site)|[A-Z][a-zA-Z.\- ]+,\s*([A-Z]{2}|[A-Z][a-z]+)(,\s*[A-Z][a-z]+)?)$")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE_RE = re.compile(r"(\+?\d{1,2}[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}")
LINK_RE = re.compile(r"((https?://)?(www\.)?(linkedin\.com|github\.com|gitlab\.com|behance\.net|dribbble\.com)/[^\s|,;]+|https?://[^\s|,;]+)", re.I)


@dataclass
class Line:
    text: str
    bullet: bool = False
    heading_hint: bool = False
    x0: float | None = None       # PDF: left edge of the line
    text_x0: float | None = None  # PDF: left edge of the text after a bullet glyph
    bold: bool = False
    gapped: bool = False          # had a tab stop / right-aligned part


@dataclass
class ParsedEntry:
    header_lines: list[str] = field(default_factory=list)
    bullets: list[str] = field(default_factory=list)


@dataclass
class ParsedResume:
    text: str
    contact: dict
    sections: list[dict]  # {heading, kind, entries | lines | skills | text}
    layout_notes: list[str]


# ---------------------------------------------------------------------------
# File -> lines
# ---------------------------------------------------------------------------

def _lines_from_docx(path: Path, notes: list[str]) -> list[Line]:
    import docx  # python-docx
    from docx.oxml.ns import qn

    d = docx.Document(str(path))
    out: list[Line] = []
    sec = d.sections[0] if d.sections else None
    if sec is not None:
        try:
            margins = [m.inches for m in (sec.left_margin, sec.right_margin, sec.top_margin, sec.bottom_margin) if m is not None]
            if margins and min(margins) < 0.5:
                notes.append(f"Narrow margins detected ({min(margins):.2f}in). 0.5–1in is easier to read.")
        except Exception:
            pass
        try:
            cols = sec._sectPr.find(qn("w:cols"))
            if cols is not None and int(cols.get(qn("w:num"), "1")) > 1:
                notes.append("Multi-column section layout detected. Tailored versions use a single column.")
        except Exception:
            pass
    if d.tables:
        notes.append(f"{len(d.tables)} table(s) detected. Some ATS parsers read tables out of order; tailored versions avoid tables.")
    body = d.element.body
    for child in body.iterchildren():
        tag = child.tag.split("}")[-1]
        if tag == "p":
            para = docx.text.paragraph.Paragraph(child, d)
            _add_docx_para(para, out)
        elif tag == "tbl":
            table = docx.table.Table(child, d)
            for row in table.rows:
                seen = set()
                for cell in row.cells:
                    if id(cell._tc) in seen:
                        continue
                    seen.add(id(cell._tc))
                    for para in cell.paragraphs:
                        _add_docx_para(para, out)
    # header/footer text often holds contact info
    try:
        hdr = [p.text for p in d.sections[0].header.paragraphs if p.text.strip()]
        if hdr:
            out = [Line(clean(t)) for t in hdr] + out
            notes.append("Contact details found in the page header. Some ATS ignore headers; tailored versions put them in the body.")
    except Exception:
        pass
    return out


def _add_docx_para(para, out: list[Line]) -> None:
    raw = para.text
    if not raw or not raw.strip():
        return
    style = (para.style.name if para.style is not None else "") or ""
    ppr = para._p.pPr
    is_list = "List" in style or (ppr is not None and ppr.numPr is not None)
    is_heading = style.lower().startswith("heading") or style.lower() == "title"
    bold = bool(para.runs) and all((r.bold or (r.style is not None and r.style.font.bold)) for r in para.runs if r.text.strip())
    pieces = [raw.replace("\n", " ")] if is_list else raw.split("\n")
    for piece in pieces:
        bullet = is_list or bool(_BULLET_RE.match(piece.strip()))
        piece = _BULLET_RE.sub("", piece.strip()) if bullet else piece.strip()
        gapped = bool(re.search(r"\t|\s{3,}", piece))
        t = clean(_PRIVATE_USE.sub("", re.sub(r"\s*\t+\s*|\s{3,}", GAP, piece)).strip(" |"))
        if not t:
            continue
        out.append(Line(t, bullet=bullet, heading_hint=is_heading or (bold and len(t) < 40 and t.upper() == t), bold=bold, gapped=gapped))


class PDFReadError(Exception):
    """Every PDF library failed to open the file (as opposed to the file having no text)."""


def _lines_from_pdf(path: Path, notes: list[str]) -> list[Line]:
    """Try several extractors. Layout-aware pdfplumber first (keeps right-aligned columns and indents),
    then plain-text fallbacks. Only report 'no text' if an extractor actually opened the file and
    found none; if they all crashed, say so — the PDF itself is probably fine."""
    errors: list[str] = []
    opened_empty = False
    try:
        out = _pdf_layout_lines(path, notes)
        if out:
            return out
        opened_empty = True
    except Exception as e:  # noqa: BLE001 — try the next extractor
        errors.append(f"pdfplumber: {e.__class__.__name__}: {str(e)[:120]}")
    for name, fn in _PLAIN_EXTRACTORS:
        try:
            text = fn(path)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{name}: {e.__class__.__name__}: {str(e)[:120]}")
            continue
        if text and text.strip():
            notes.append(f"Read with the {name} fallback, so column positions weren't available. "
                         "Check entry titles, dates and locations closely.")
            return _lines_from_text(text)
        opened_empty = True
    if opened_empty:
        notes.append("No extractable text in the PDF (it may be a scanned image). Upload a DOCX or text version.")
        return []
    raise PDFReadError("; ".join(errors))


def _pdf_layout_lines(path: Path, notes: list[str]) -> list[Line]:
    """Layout-aware reading built only on `page.chars`, which every pdfplumber version provides.
    (Older versions lack extract_words(extra_attrs=...) and use Decimal coordinates, so we avoid
    that API and convert every number to float.)"""
    import pdfplumber
    out: list[Line] = []
    wide = total = 0
    with pdfplumber.open(str(path)) as pdf:
        for page in pdf.pages:
            lines, w = lines_from_chars(page.chars, float(page.width))
            total += len(lines)
            wide += w
            out.extend(lines)
    if total and wide / total > 0.25:
        notes.append("This PDF looks like it has two columns side by side. Check the parsed entries carefully, "
                     "or upload a single-column DOCX/TXT version.")
    return out


def _pdfplumber_text(path: Path) -> str:
    """The simple extraction earlier versions used — kept as the first fallback."""
    import pdfplumber
    with pdfplumber.open(str(path)) as pdf:
        return "\n".join((p.extract_text() or "") for p in pdf.pages)


def _char(c: dict) -> dict | None:
    try:
        t = c.get("text") or ""
        if not t or t.isspace():
            return None
        size = float(c.get("size") or 0) or abs(float(c["bottom"]) - float(c["top"])) or 10.0
        return {"text": t, "x0": float(c["x0"]), "x1": float(c["x1"]), "top": float(c["top"]), "size": size,
                "fontname": str(c.get("fontname") or "")}
    except (KeyError, TypeError, ValueError):
        return None


def lines_from_chars(raw_chars, page_width: float = 612.0) -> tuple[list[Line], int]:
    """Group characters into rows, rows into words, and words into a Line (pure function, testable)."""
    chars = [c for c in (_char(c) for c in raw_chars) if c]
    chars.sort(key=lambda c: (c["top"], c["x0"]))
    rows: list[list[dict]] = []
    for c in chars:
        if rows and abs(c["top"] - rows[-1][0]["top"]) <= max(2.5, c["size"] * 0.3):
            rows[-1].append(c)
        else:
            rows.append([c])
    out, wide = [], 0
    for row in rows:
        row.sort(key=lambda c: c["x0"])
        words: list[dict] = []
        for c in row:
            if words:
                w = words[-1]
                last = w["chars"][-1]
                if c["text"] == last["text"] and abs(c["x0"] - last["x0"]) < 0.6:
                    continue  # text drawn twice ("fake bold")
                if c["x0"] - w["x1"] <= max(1.0, c["size"] * 0.12):
                    w["text"] += c["text"]
                    w["x1"] = max(w["x1"], c["x1"])
                    w["chars"].append(c)
                    continue
            words.append({"text": c["text"], "x0": c["x0"], "x1": c["x1"], "top": c["top"], "size": c["size"],
                          "fontname": c["fontname"], "chars": [c]})
        ln = _pdf_row_to_line(words)
        if ln is None:
            continue
        segs = ln.text.split(GAP)
        if len(segs) >= 2 and all(len(x) > 25 for x in segs[:2]) and words[-1]["x0"] > page_width / 2:
            wide += 1
        out.append(ln)
    return out, wide


def _pypdfium2_text(path: Path) -> str:
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(str(path))
    try:
        return "\n".join(doc[i].get_textpage().get_text_range() for i in range(len(doc)))
    finally:
        doc.close()


def _pypdf_text(path: Path) -> str:
    from pypdf import PdfReader
    return "\n".join((p.extract_text() or "") for p in PdfReader(str(path)).pages)


def _pdfminer_text(path: Path) -> str:
    from pdfminer.high_level import extract_text
    return extract_text(str(path))


def _pdftotext_cli(path: Path) -> str:
    import shutil
    import subprocess
    exe = shutil.which("pdftotext")
    if not exe:
        raise FileNotFoundError("pdftotext not installed")
    return subprocess.run([exe, "-layout", str(path), "-"], capture_output=True, text=True, timeout=60, check=True).stdout


_PLAIN_EXTRACTORS = [("pdfplumber text", _pdfplumber_text), ("pypdfium2", _pypdfium2_text), ("pypdf", _pypdf_text), ("pdfminer", _pdfminer_text),
                     ("pdftotext", _pdftotext_cli)]


def tidy(t: str) -> str:
    """Undo spacing artifacts from font changes (bold keywords, hyperlinks, LaTeX math)."""
    t = clean(t).replace("∼", "~").replace("\u2009", " ")
    for lig, rep in (("ﬁ", "fi"), ("ﬂ", "fl"), ("ﬀ", "ff"), ("ﬃ", "ffi"), ("ﬄ", "ffl")):
        t = t.replace(lig, rep)
    t = re.sub(r"~\s+(?=[\d$])", "~", t)
    t = re.sub(r"\s+([.,;:!?%)\]])", r"\1", t)
    t = re.sub(r"([(\[])\s+", r"\1", t)
    t = re.sub(r"(?<=\w):(?=[A-Za-z])", ": ", t)   # "Coursework:Data" → "Coursework: Data"
    return t


def _pdf_row_to_line(row: list[dict]) -> Line | None:
    first = row[0]["text"]
    bullet = bool(_BULLET_RE.match(first)) and (len(row) > 1 or len(first) > 2)
    words = row
    if bullet:
        stripped = _BULLET_RE.sub("", first)
        words = ([dict(row[0], text=stripped)] if stripped else []) + row[1:]
        if not words:
            return None
    parts, prev = [], None
    for w in words:
        t = _PRIVATE_USE.sub("", w["text"])
        if not t:
            prev = w
            continue
        if prev is not None:
            gap = w["x0"] - prev["x1"]
            parts.append(GAP if gap > max(12.0, w["size"] * 1.2) else (" " if gap > w["size"] * 0.12 else ""))
        parts.append(t)
        prev = w
    text = tidy("".join(parts).strip(" |"))
    if not text:
        return None
    chars = [c for w in words for c in w.get("chars", [w]) if c["text"].strip()]
    bold_share = sum(1 for c in chars if _BOLD_FONT.search(c.get("fontname", "") or "")) / max(1, len(chars))
    caps = bool(chars) and all(re.search(r"caps|\bsc\b|smallcap", (c.get("fontname") or ""), re.I) for c in chars)
    return Line(text, bullet=bullet, x0=row[0]["x0"], text_x0=words[0]["x0"], bold=bold_share > 0.6, gapped=GAP in text,
                heading_hint=(bold_share > 0.6 and len(text) < 40 and text.upper() == text) or (caps and len(text) < 40 and not bullet))


def _lines_from_text(text: str) -> list[Line]:
    out = []
    for raw in text.splitlines():
        gapped = bool(re.search(r"\S(\t|\s{3,})\S", raw))
        t = tidy(_PRIVATE_USE.sub("", re.sub(r"(?<=\S)\s*\t+\s*(?=\S)|(?<=\S)\s{3,}(?=\S)", GAP, raw)))
        if not t:
            continue
        heading = False
        if t.startswith("#"):
            t = t.lstrip("#").strip()
            heading = True
        bullet = bool(_BULLET_RE.match(t))
        if bullet:
            t = _BULLET_RE.sub("", t)
        t = t.replace("**", "")
        out.append(Line(t, bullet=bullet, heading_hint=heading, gapped=gapped))
    return out


def read_lines(path: Path) -> tuple[list[Line], list[str]]:
    notes: list[str] = []
    suffix = path.suffix.lower()
    if suffix == ".docx":
        lines = _lines_from_docx(path, notes)
    elif suffix == ".pdf":
        lines = _lines_from_pdf(path, notes)
    elif suffix in (".txt", ".md", ".markdown", ".text"):
        lines = _lines_from_text(path.read_text(encoding="utf-8", errors="replace"))
    else:
        raise ValueError("Unsupported resume format. Upload a .docx, .pdf, .txt or .md file.")
    return merge_wrapped(lines), notes


def _is_continuation(prev: Line, ln: Line) -> bool:
    """Is `ln` the wrapped remainder of `prev` (a line broken by the page width)?"""
    if ln.bullet or ln.gapped or prev.gapped and not prev.bullet:
        return False
    if heading_kind(prev) or (heading_kind(ln) and not ln.text[:1].islower()):
        return False
    if DATE_RANGE_RE.search(ln.text) or DETAIL_LABEL.match(ln.text) or EMAIL_RE.search(ln.text):
        return False
    lower_start = ln.text[:1].islower() or ln.text[:1] in "(&+%,"
    joined_word = CONNECT_END.search(prev.text.rstrip())
    if prev.bullet:
        if lower_start or joined_word:
            return True
        # Position: wrapped bullet text lines up with the text after the bullet, not with the margin.
        if prev.text_x0 is not None and ln.x0 is not None:
            return ln.x0 >= prev.text_x0 - 2.5 and not ln.bold and not prev.text.rstrip().endswith((".", "!", "?"))
        return False
    if prev.bold != ln.bold and prev.x0 is not None:
        return False
    return bool(joined_word) or (lower_start and not prev.text.rstrip().endswith((".", ":")))


def merge_wrapped(lines: list[Line]) -> list[Line]:
    out: list[Line] = []
    for ln in lines:
        if out and _is_continuation(out[-1], ln):
            p = out[-1]
            sep = "" if re.search(r"[A-Za-z]-$", p.text) and ln.text[:1].islower() else " "
            p.text = clean(p.text + sep + ln.text)
        else:
            out.append(ln)
    return out


# ---------------------------------------------------------------------------
# Lines -> structure
# ---------------------------------------------------------------------------

def heading_kind(line: Line) -> str | None:
    t = line.text.strip().rstrip(":").strip()
    if len(t) > 48 or line.bullet:
        return None
    k = _HEADING_LOOKUP.get(norm(t).strip())
    if k:
        return k
    if line.heading_hint and len(t.split()) <= 5 and not EMAIL_RE.search(t):
        return "other"
    return None


def parse_contact(lines: list[str]) -> dict:
    contact = {"name": "", "email": "", "phone": "", "location": "", "links": []}
    blob = " | ".join(lines)
    m = EMAIL_RE.search(blob)
    if m:
        contact["email"] = m.group(0)
    m = PHONE_RE.search(blob)
    if m:
        contact["phone"] = m.group(0).strip()
    contact["links"] = [l.group(0).rstrip(".") for l in LINK_RE.finditer(blob) if "@" not in l.group(0)]
    for ln in lines:
        if not contact["name"] and not EMAIL_RE.search(ln) and not PHONE_RE.search(ln) and len(ln.split()) <= 5:
            contact["name"] = ln.strip()
            continue
        for part in re.split(r"\s*[|•·]\s*", ln):
            part = part.strip()
            if not contact["location"] and LOCATION_RE.match(part) and not EMAIL_RE.search(part):
                contact["location"] = part
    return contact


def split_location(part: str) -> tuple[str, str]:
    """'Software Engineering Intern Seattle, WA' → ('Software Engineering Intern', 'Seattle, WA');
    'University of Michigan Ann Arbor, MI' → ('University of Michigan', 'Ann Arbor, MI')."""
    m = re.match(r"^(.*?\S)\s+([A-Z][A-Za-z.'\-]+),\s*([A-Z]{2})\.?$", part.strip())
    if not m or m.group(3) not in US_STATES:
        m2 = re.match(r"^(.*?\S)\s+(Remote|Hybrid)$", part.strip())
        return (m2.group(1), m2.group(2)) if m2 and len(m2.group(1).split()) >= 2 else (part, "")
    words, city = m.group(1).split(), [m.group(2)]
    while words and words[-1].lower().rstrip(".") in CITY_PREFIX and len(city) < 3 and len(words) > 1:
        city.insert(0, words.pop())
    return " ".join(words).rstrip(" ,;-–—"), f"{' '.join(city)}, {m.group(3)}"


EXPECTED_RE = re.compile(r"\b(expected|anticipated|graduating|est\.?|exp\.?)(\s+graduation)?\s*:?\s*(?=[A-Za-z]{3,9}\.?\s+\d{4}|\d{4})", re.I)
ONGOING_RE = re.compile(r"(?<![A-Za-z])(in progress|ongoing|present|current)(?![A-Za-z])", re.I)


def parse_header(header_lines: list[str], kind: str) -> dict:
    joined = " | ".join(header_lines)
    start, end, matched = extract_date_range(joined)
    expected = ongoing = ""
    if matched and start == end:
        pre = joined[:joined.find(matched)]
        m = EXPECTED_RE.search(pre[-30:] + " ") if pre else None
        if m or re.search(r"(expected|anticipated|graduating)\s*:?\s*$", pre, re.I):
            expected = "Expected " + fmt_date(start)
            matched = joined[joined.lower().rfind(re.search(r"(expected|anticipated|graduating|est\.?|exp\.?)", pre, re.I).group(1).lower(), 0, joined.find(matched)):joined.find(matched) + len(matched)]
    rest = joined.replace(matched, " ") if matched else joined
    if not matched:
        m = ONGOING_RE.search(rest)
        if m:
            ongoing = "In Progress" if m.group(1).lower() in ("in progress", "ongoing") else "Present"
            rest = rest[:m.start()] + " " + rest[m.end():]
    segs = [p.strip(" ,|") for p in re.split(r"\s*(?:\||•|·|\t|\s{3,})\s*", rest) if p.strip(" ,|")]
    meaningful = [p for p in segs if not LOCATION_RE.match(p)]
    if len(meaningful) >= 2:
        parts = segs  # names like "DelayAgent – RAG Travel Claim Navigator" keep their dash
    else:
        parts = [p.strip(" ,|") for p in re.split(r"\s*(?:—|–|\s-\s)\s*", " | ".join(segs)) for p in p.split(" | ") if p.strip(" ,|")]
    details: list[str] = []
    peeled: list[str] = []
    loc_found = ""
    for p in parts:
        if DETAIL_LABEL.match(p):
            details.append(p)
            continue
        if kind == "education":
            bits = DEGREE_DETAIL.split(p)
            p, extra = bits[0], [b for i, b in enumerate(bits[1:]) if i % 2 == 1]
            details.extend(x.strip() for x in extra if x.strip())
            p = p.strip(" ,")
        if not LOCATION_RE.match(p):
            p, loc = split_location(p)
            if loc and not loc_found:
                loc_found = loc
                peeled.append(loc)
        if p:
            peeled.append(p)
    parts = peeled
    # split "Title, Org" / "Org, City, ST" carefully: only split commas when there are no other separators
    if len(parts) == 1 and "," in parts[0]:
        parts = [p.strip() for p in parts[0].split(",") if p.strip()]
        # re-join trailing "City, ST"
        if len(parts) >= 3 and re.fullmatch(r"[A-Z]{2}", parts[-1]):
            parts = parts[:-2] + [parts[-2] + ", " + parts[-1]]
    title = org = location = ""
    remaining = []
    for p in parts:
        if not location and LOCATION_RE.match(p) and not TITLE_HINTS.search(p):
            location = p
        else:
            remaining.append(p)
    if kind == "education":
        for p in remaining:
            if not org and ORG_HINTS.search(p):
                org = p
            elif not title and DEGREE_HINTS.search(p):
                title = p
        leftovers = [p for p in remaining if p not in (org, title)]
        if not org and leftovers:
            org = leftovers.pop(0)
        if not title and leftovers:
            title = leftovers.pop(0)
    else:
        titled = [p for p in remaining if TITLE_HINTS.search(p) and not ORG_HINTS.search(p)]
        orged = [p for p in remaining if ORG_HINTS.search(p) and not TITLE_HINTS.search(p)]
        if titled:
            title = titled[0]
        if orged:
            org = orged[0]
        leftovers = [p for p in remaining if p not in (title, org)]
        if not title and leftovers:
            title = leftovers.pop(0)
        if not org and leftovers and kind != "project":
            org = leftovers.pop(0)
    if kind == "project" and org and not title:
        title, org = org, ""
    if kind == "project":
        # "Trailmix | Python, Flask, PostgreSQL" → the stack is a detail, not part of the name
        stack = [p for p in remaining if p != title]
        details.extend(f"Technologies: {x}" for x in stack)
        org = ""
    start_date = fmt_date(start) if start else ""
    end_date = (fmt_date(end) if end != start else "") if start else ""
    if expected:
        start, start_date, end_date = None, "", expected
    elif ongoing:
        start, end, start_date, end_date = None, None, "", ongoing
    return {
        "title": title, "org": org, "location": location,
        "start": start, "end": end, "start_date": start_date, "end_date": end_date,
        "header_raw": joined.replace(GAP, " | "),
        "details": details,
    }


def structure(lines: list[Line]) -> tuple[dict, list[dict]]:
    contact_lines: list[str] = []
    sections: list[dict] = []
    cur = None
    for ln in lines:
        k = heading_kind(ln)
        if k:
            cur = {"heading": ln.text.strip().rstrip(":"), "kind": k, "raw": []}
            sections.append(cur)
            continue
        if cur is None:
            contact_lines.append(ln.text)
        else:
            cur["raw"].append(ln)
    contact = parse_contact(contact_lines[:8])
    leftover_top = contact_lines[8:]
    if leftover_top:
        sections.insert(0, {"heading": "Summary", "kind": "summary", "raw": [Line(t) for t in leftover_top]})

    out = []
    for s in sections:
        kind = s["kind"]
        raw: list[Line] = s.pop("raw")
        if kind in ENTRY_KINDS:
            s["entries"] = _group_entries(raw, kind)
        elif kind == "skills":
            s["skills"] = _parse_skills(raw)
        elif kind == "summary":
            s["text"] = " ".join(l.text for l in raw).strip()
        else:
            s["lines"] = [l.text for l in raw]
        out.append(s)
    return contact, out


def _group_entries(raw: list[Line], kind: str) -> list[dict]:
    entries: list[ParsedEntry] = []
    cur: ParsedEntry | None = None
    for ln in raw:
        if ln.bullet or (cur is not None and DETAIL_LABEL.match(ln.text)):
            if cur is None:
                cur = ParsedEntry()
                entries.append(cur)
            cur.bullets.append(ln.text)
            continue
        has_date = bool(extract_date_range(ln.text)[2])
        cur_has_date = cur is not None and any(extract_date_range(h)[2] for h in cur.header_lines)
        same_shape = (cur is not None and not cur.bullets and not has_date and not cur_has_date and cur.header_lines
                       and GAP not in ln.text and GAP not in cur.header_lines[-1]
                       and bool(TITLE_HINTS.search(ln.text)) and bool(TITLE_HINTS.search(cur.header_lines[-1])))
        start_new = (
            cur is None
            or bool(cur.bullets)
            or len(cur.header_lines) >= 3
            or (has_date and cur_has_date)
            or same_shape  # e.g. "Member, Club A" / "Member, Club B" — one item per line
        )
        # long non-bullet sentences after a header are descriptions, treat as bullets
        if cur is not None and not cur.bullets and cur.header_lines and len(ln.text) > 110 and not has_date:
            cur.bullets.append(ln.text)
            continue
        if cur is not None and cur.bullets and len(ln.text) > 110 and not has_date:
            cur.bullets.append(ln.text)
            continue
        if start_new:
            cur = ParsedEntry()
            entries.append(cur)
        cur.header_lines.append(ln.text)
    result = []
    for e in entries:
        h = parse_header(e.header_lines, ENTRY_KINDS[kind]) if e.header_lines else {
            "title": "", "org": "", "location": "", "start": None, "end": None, "start_date": "", "end_date": "",
            "header_raw": "", "details": []}
        h["bullets"] = h.pop("details") + e.bullets
        result.append(h)
    return result


def _parse_skills(raw: list[Line]) -> list[dict]:
    groups = []
    for ln in raw:
        t = ln.text
        label = ""
        if ":" in t and len(t.split(":", 1)[0]) <= 40:
            label, t = [x.strip() for x in t.split(":", 1)]
        items = [i.strip(" .") for i in re.split(r"\s*[,;|•·]\s*|\s{2,}", t) if i.strip(" .")]
        if items:
            groups.append({"label": label, "items": items})
    return groups


def parse_resume(path: Path) -> ParsedResume:
    lines, notes = read_lines(path)
    contact, sections = structure(lines)
    text = "\n".join(("• " if l.bullet else "") + l.text for l in lines)
    if lines and not any(s["kind"] == "experience" for s in sections):
        notes.append("No 'Experience' section heading was recognized. Check the parsed sections below.")
    return ParsedResume(text=text, contact=contact, sections=sections, layout_notes=notes)
