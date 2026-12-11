"""LaTeX master resumes: parse, render and compile.

Supports the widely used "Jake's resume" family of templates: entries written with
\\resumeSubheading{..}{..}{..}{..} or \\resumeProjectHeading{..}{..}, bullets with \\resumeItem{..},
and skills/activities written as \\item{ ... \\\\ ... } blocks. The tailored resume is rendered with
the master's own preamble, macros and header, so it looks exactly like the master.

What the parser keeps from the master:
  * primary bullets (the uncommented \\resumeItem lines);
  * alternate wordings kept as comments inside an entry ("% \\resumeItem{...}", or a labelled
    "% SWE variant:" line followed by indented "%   ..." lines);
  * heading options ("% Title variants:", "% Other titles used: a; b");
  * notes (any other comment), including the top-of-file comment block (tailoring guide);
  * blocked material: commented lines under a "RETIRED", "don't use", "not measured" or
    "target numbers" comment are never offered as wording, and their numbers are off limits.
"""
from __future__ import annotations

import hashlib
import os
import re
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

from .textutil import extract_date_range, fmt_date, norm


class TexParseError(Exception):
    pass


class TexCompileError(Exception):
    pass


class LatexUnavailable(TexCompileError):
    pass


ENTRY_MACROS = {"resumeSubheading": 4, "resumeProjectHeading": 2}
BLOCK_CUES = re.compile(r"retired|don'?t use|do not use|not measured|target numbers?|placeholder|unverified|made[- ]up", re.I)


# ---------------------------------------------------------------------------
# Low-level scanning
# ---------------------------------------------------------------------------

def strip_comment(line: str) -> str:
    """Remove an unescaped % comment from one line."""
    m = re.search(r"(?<!\\)%", line)
    return line[:m.start()] if m else line


def strip_comments(text: str) -> str:
    return "\n".join(strip_comment(l) for l in text.split("\n"))


def read_group(s: str, i: int) -> tuple[str, int]:
    """s[i] must be '{'. Return (content, index after the matching '}'). Comments inside are removed."""
    if i >= len(s) or s[i] != "{":
        raise TexParseError("expected '{'")
    depth, j, out = 0, i, []
    while j < len(s):
        c = s[j]
        if c == "\\" and j + 1 < len(s):
            out.append(s[j:j + 2])
            j += 2
            continue
        if c == "%":
            nl = s.find("\n", j)
            j = len(s) if nl < 0 else nl + 1
            continue
        if c == "{":
            depth += 1
            if depth > 1:
                out.append(c)
        elif c == "}":
            depth -= 1
            if depth == 0:
                return "".join(out), j + 1
            out.append(c)
        else:
            out.append(c)
        j += 1
    raise TexParseError("unbalanced braces")


def skip_space(s: str, i: int) -> int:
    """Skip whitespace and whole comment lines between macro arguments."""
    while i < len(s):
        if s[i].isspace():
            i += 1
        elif s[i] == "%":
            nl = s.find("\n", i)
            i = len(s) if nl < 0 else nl + 1
        else:
            break
    return i


def read_args(s: str, i: int, n: int) -> tuple[list[str], int]:
    args = []
    for _ in range(n):
        i = skip_space(s, i)
        a, i = read_group(s, i)
        args.append(a)
    return args, i


# ---------------------------------------------------------------------------
# LaTeX <-> plain text
# ---------------------------------------------------------------------------

_ACCENTS = {("'", "e"): "é", ("'", "a"): "á", ("'", "o"): "ó", ("'", "i"): "í", ("'", "u"): "ú", ("`", "e"): "è",
            ("`", "a"): "à", ('"', "o"): "ö", ('"', "u"): "ü", ('"', "a"): "ä", ("~", "n"): "ñ", ("c", "c"): "ç",
            ("'", "E"): "É", ('"', "O"): "Ö", ('"', "U"): "Ü"}
_MATH = {r"\sim": "~", "|": "|", ">": ">", "<": "<", r"\times": "×", r"\to": "→", r"\rightarrow": "→",
         r"\approx": "≈", r"\geq": "≥", r"\leq": "≤", r"\pm": "±", r"\cdot": "·", r"\%": "%", r"\$": "$"}


def _unwrap(s: str, cmd: str, fn) -> str:
    """Replace every \\cmd{X} with fn(X), innermost content parsed with brace matching."""
    pat = "\\" + cmd
    out, i = [], 0
    while True:
        j = s.find(pat + "{", i)
        if j < 0:
            j2 = s.find(pat + " {", i)
            if j2 < 0:
                out.append(s[i:])
                return "".join(out)
            j = j2
        k = s.find("{", j)
        try:
            inner, end = read_group(s, k)
        except TexParseError:
            out.append(s[i:])
            return "".join(out)
        out.append(s[i:j])
        out.append(fn(inner))
        i = end


def tex_to_plain(tex: str) -> tuple[str, list[str]]:
    """Plain text of a LaTeX fragment plus the phrases that were bold (\\textbf)."""
    s = strip_comments(tex)
    bold: list[str] = []

    def mark_bold(inner):
        return "\x01" + inner + "\x02"

    s = _unwrap(s, "textbf", mark_bold)
    for cmd in ("emph", "textit", "texttt", "underline", "small", "textsc", "mbox", "text", "href_text"):
        s = _unwrap(s, cmd, lambda x: x)
    s = _unwrap(s, "href", lambda x: "")  # \href{url}{text}: drop the url, keep the text group
    s = re.sub(r"\\(vspace|hspace)\*?\{[^}]*\}", "", s)
    s = re.sub(r"\\(hfill|noindent|newline|par|centering|quad|qquad)\b", " ", s)
    s = re.sub(r"\\\\(\[[^\]]*\])?", " ", s)
    s = re.sub(r"(?<!\\)~", " ", s)  # tie
    s = re.sub(r"\\([,;:! ])", " ", s)
    s = s.replace(r"\ ", " ")

    def math(m):
        body = m.group(1).strip()
        if body in _MATH:
            return _MATH[body]
        return re.sub(r"\\([A-Za-z]+)", lambda mm: _MATH.get("\\" + mm.group(1), ""), body)
    s = re.sub(r"(?<!\\)\$(.+?)(?<!\\)\$", math, s)
    s = re.sub(r"\\([`'\"~c])\{?([A-Za-z])\}?", lambda m: _ACCENTS.get((m.group(1), m.group(2)), m.group(2)), s)
    for a, b in ((r"\%", "%"), (r"\&", "&"), (r"\$", "$"), (r"\#", "#"), (r"\_", "_"), (r"\{", "{"), (r"\}", "}"),
                 ("---", "—"), ("--", "–"), ("``", '"'), ("''", '"'), (r"\textbackslash{}", "\\"), (r"\textbar{}", "|"),
                 (r"\textasciitilde{}", "~")):
        s = s.replace(a, b)
    s = re.sub(r"\\[A-Za-z]+\*?", "", s)  # any remaining command word
    s = s.replace("{", "").replace("}", "")
    s = re.sub(r"\s+", " ", s).strip()
    # Collect bold phrases from the markers, then remove the markers.
    for m in re.finditer("\x01(.*?)\x02", s):
        ph = re.sub(r"\s+", " ", m.group(1).replace("\x01", "")).strip()
        if ph and ph not in bold:
            bold.append(ph)
    s = s.replace("\x01", "").replace("\x02", "")
    s = re.sub(r"\s+([,.;:)])", r"\1", s)
    return re.sub(r"\s+", " ", s).strip(), bold


_ESC = {"\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_", "{": r"\{", "}": r"\}",
        "~": r"\textasciitilde{}", "^": r"\^{}", "–": "--", "—": "---", "|": r"$|$", "<": r"$<$", ">": r"$>$", "×": r"$\times$",
        "→": r"$\rightarrow$", "≈": r"$\approx$", "≥": r"$\geq$", "≤": r"$\leq$", "±": r"$\pm$", "\u00a0": "~",
        "‘": "`", "’": "'"}


def escape_tex(s: str) -> str:
    out, open_q = [], True
    for ch in s:
        if ch in ('"', "“", "”"):
            out.append("``" if (ch == "“" or (ch == '"' and open_q)) else "''")
            open_q = not open_q if ch == '"' else (ch == "”")
            continue
        out.append(_ESC.get(ch, ch))
    t = "".join(out)
    t = re.sub(r"\b(vs|e\.g|i\.e|etc)\. ", lambda m: m.group(1) + r".\ ", t)
    return t


def plain_to_tex(text: str, bold: list[str] | None = None) -> str:
    """Escape plain text for LaTeX and bold every occurrence of the given phrases (longest first)."""
    text = text or ""
    spans = []
    for ph in sorted({b for b in (bold or []) if b}, key=len, reverse=True):
        for m in re.finditer(re.escape(ph), text):
            if not any(m.start() < e and s < m.end() for s, e in spans):
                spans.append((m.start(), m.end()))
    spans.sort()
    out, i = [], 0
    for s, e in spans:
        out.append(escape_tex(text[i:s]))
        out.append(r"\textbf{" + escape_tex(text[s:e]) + "}")
        i = e
    out.append(escape_tex(text[i:]))
    return "".join(out)


def split_list(s: str) -> list[str]:
    """Split a comma list, keeping commas inside parentheses."""
    out, depth, cur = [], 0, []
    for ch in s:
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    out.append("".join(cur).strip())
    return [x.strip(" .") for x in out if x.strip(" .")]


def numbers_of(text: str) -> set[str]:
    return {m.group(0).replace(",", "") for m in re.finditer(r"\d[\d,]*(\.\d+)?", text or "")}


# ---------------------------------------------------------------------------
# Parse
# ---------------------------------------------------------------------------

def _comment_text(line: str) -> str:
    return line.strip()[1:]  # drop the leading %


def _cplain(cs: str) -> str:
    """Plain text of a comment's content. A bare % inside a comment is a literal percent sign."""
    return tex_to_plain(re.sub(r"(?<!\\)%", r"\\%", cs))[0]


def _is_rule(c: str) -> bool:
    return bool(re.fullmatch(r"\s*[-=_*#~]{3,}.*?[-=_*#~]{0,}\s*", c)) and not re.search(r"[A-Za-z]{3,}", c)


def _heading_options(text: str, macro: str, label: str = "") -> list[dict]:
    """'Other titles used: A; B' style lists. 'Title | stack' splits into both parts; an option that is
    a list of technologies (under a "stack" label, or 2+ commas under "titles/stacks") is a stack option."""
    stack_label = "stack" in label.lower()
    only_stack = stack_label and "title" not in label.lower()
    parts = [p.strip() for p in (text.split(";") if ";" in text else
                                 (text.split(",") if macro == "resumeSubheading" and not stack_label else [text]))]
    out = []
    for p in parts:
        p = re.sub(r"\s{2,}\(.*\)\s*$", "", p).strip()  # trailing "(SWE / Amazon)" annotations
        if not p:
            continue
        title, _, stack = p.partition(" | ")
        title_plain = re.sub(r"\s+alone$", "", _cplain(title)).strip()
        stack_plain = _cplain(stack) if stack else ""
        if not title_plain:
            continue
        if only_stack or (stack_label and not stack and title_plain.count(",") >= 2):
            out.append({"title": "", "stack": title_plain})
        else:
            out.append({"title": title_plain, "stack": stack_plain})
    return out


def _date_parts(text: str) -> tuple[str, str]:
    start, end, matched = extract_date_range(text)
    if not matched:
        return "", ""
    if re.search(r"(?i)expected", text):
        return "", text.strip()
    s = fmt_date(start) if start else ""
    e = fmt_date(end) if end else "Present"
    if start and end and tuple(start) == tuple(end):
        e = ""
    return s, e


def _looks_like_date(text: str) -> bool:
    t = text.strip()
    return bool(extract_date_range(t)[2]) or bool(re.fullmatch(r"(?i)(in progress|present|ongoing|current)", t))


def _split_links(arg: str) -> tuple[str, list[dict]]:
    """Take \\href{url}{label} links out of a heading argument. Returns the LaTeX left over and the links.
    A project heading's right-hand slot can hold "GitHub | Demo" links; they are not a date."""
    links, out, i = [], [], 0
    src = strip_comments(arg)
    while True:
        m = re.search(r"\\href\s*\{", src[i:])
        if not m:
            out.append(src[i:])
            break
        out.append(src[i:i + m.start()])
        try:
            url, j = read_group(src, i + m.end() - 1)
            label, j = read_group(src, skip_space(src, j))
        except Exception:
            out.append(src[i + m.start():])
            break
        if re.match(r"https?://", url.strip()):
            links.append({"url": url.strip(), "label": tex_to_plain(label)[0].strip()})
        else:
            out.append(src[i + m.start():j])
        i = j
    rest = "".join(out)
    if links:  # separators between links ("$|$", "·", ",") are not content
        rest = re.sub(r"\$\s*\|\s*\$|\\textbar\b(\{\})?|\\cdot\b|[|,·;]", " ", rest)
    return rest, links


def link_labels(e: dict) -> str:
    """The link text a project heading shows on its right, e.g. "GitHub | Demo"."""
    return " | ".join(l["label"] for l in ((e.get("tex") or e).get("links") or []) if l.get("label"))


def _entry_fields(macro: str, args: list[str]) -> dict:
    links: list[dict] = []
    if macro == "resumeProjectHeading" and len(args) > 1:
        rest, links = _split_links(args[1])
        plain = [tex_to_plain(args[0])[0], tex_to_plain(rest)[0].strip()]
    else:
        plain = [tex_to_plain(a)[0] for a in args]
    f = {"title": "", "org": "", "location": "", "dates": "", "name": "", "stack": "", "start_date": "", "end_date": ""}
    if macro == "resumeSubheading":
        a1, a2, a3, a4 = plain
        # Jake's order is {org}{location}{title}{dates}; many people swap dates and location.
        if _looks_like_date(a2) and not _looks_like_date(a4):
            f.update(org=a1, dates=a2, title=a3, location=a4)
        else:
            f.update(org=a1, location=a2, title=a3, dates=a4)
    else:
        raw = args[0]
        m_name = re.search(r"\\textbf\{", raw)
        if m_name:
            name, _ = read_group(raw, m_name.end() - 1)
            f["name"] = tex_to_plain(name)[0]
        m_stack = re.search(r"\\(emph|textit)\{", raw)
        if m_stack:
            stack, _ = read_group(raw, m_stack.end() - 1)
            f["stack"] = tex_to_plain(stack)[0]
        if not f["name"]:
            f["name"] = plain[0].split("|")[0].strip()
        f["title"] = f["name"]
        f["dates"] = plain[1]
    s, e = _date_parts(f["dates"])
    if not s and not e and f["dates"]:
        e = f["dates"]
    f["start_date"], f["end_date"] = s, e
    if links:
        f["links"] = links
    return f


def _section_kind(heading: str) -> str:
    from .resume_parser import _HEADING_LOOKUP
    return _HEADING_LOOKUP.get(norm(heading).strip(), "other")


def _parse_contact(header: str) -> dict:
    plain = tex_to_plain(header)[0]
    name = ""
    m = re.search(r"\\textbf\{", header)
    if m:
        name = tex_to_plain(read_group(header, m.end() - 1)[0])[0]
    email = re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", plain)
    phone = re.search(r"(\+?\d{1,2}[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}", plain)
    links = re.findall(r"\\href\{(https?://[^}]+)\}", header)
    links = [re.sub(r"^https?://(www\.)?", "", u).rstrip("/") for u in links if not u.startswith("mailto:")]
    loc = re.search(r"([A-Z][A-Za-z.\- ]+,\s*[A-Z]{2})\b", plain)
    return {"name": name, "email": email.group(0) if email else "", "phone": phone.group(0).strip() if phone else "",
            "location": loc.group(1).strip() if loc else "", "links": links}


def _parse_item_block(body: str) -> tuple[str, str, str] | None:
    """For skills/activities written as ...\\item{ CONTENT }...: return (prefix, content, suffix)."""
    clean_body = strip_comments(body)
    m = re.search(r"\\item\s*\{", clean_body)
    if not m:
        return None
    k = clean_body.find("{", m.start())
    content, end = read_group(clean_body, k)
    return clean_body[:k + 1], content, clean_body[end - 1:]


def _skills_from(content: str) -> list[dict]:
    groups = []
    i = 0
    while True:
        m = re.search(r"\\textbf\s*\{", content[i:])
        if not m:
            break
        k = i + m.end() - 1
        label, j = read_group(content, k)
        j = skip_space(content, j)
        if j < len(content) and content[j] == "{":
            items, j = read_group(content, j)
        else:
            nxt = re.search(r"\\\\|\\textbf", content[j:])
            end = j + nxt.start() if nxt else len(content)
            items, j = content[j:end], end
        items_plain = tex_to_plain(items)[0].lstrip(":").strip()
        groups.append({"label": tex_to_plain(label)[0].rstrip(":").strip(), "items": split_list(items_plain)})
        i = j
    return groups


def parse_tex(source: str) -> dict:
    """Parse a LaTeX master into a model the tailoring pipeline can work with."""
    src = source.replace("\r\n", "\n")
    lines = src.split("\n")
    note_lines = []
    for ln in lines:
        if ln.strip().startswith("%") or not ln.strip():
            note_lines.append(ln)
        else:
            break
    notes = "\n".join(_comment_text(l) for l in note_lines if l.strip()).strip()
    rest = "\n".join(lines[len(note_lines):])
    bd = re.search(r"^[ \t]*\\begin\{document\}", rest, re.M)
    ed = re.search(r"^[ \t]*\\end\{document\}", rest, re.M)
    if not bd or not ed:
        raise TexParseError("No \\begin{document} ... \\end{document} found.")
    preamble = rest[:bd.start()].rstrip() + "\n"
    body = rest[bd.end():ed.start()]
    if not re.search(r"\\resumeItem\b", strip_comments(preamble)) or not re.search(r"\\(resumeSubheading|resumeProjectHeading)\b", strip_comments(body)):
        raise TexParseError("This LaTeX file doesn't use the \\resumeSubheading / \\resumeProjectHeading / \\resumeItem "
                            "macros (Jake's resume template), so it can't be tailored in place.")
    secs = [m for m in re.finditer(r"^[ \t]*\\section\*?\s*\{", body, re.M)]
    header = body[:secs[0].start()] if secs else body
    model = {"notes": notes, "preamble": preamble, "header": strip_comments(header).strip("\n") + "\n",
             "contact": _parse_contact(header), "sections": []}
    for si, m in enumerate(secs):
        k = body.find("{", m.start())
        heading_tex, after = read_group(body, k)
        end = secs[si + 1].start() if si + 1 < len(secs) else len(body)
        sbody = body[after:end]
        heading = tex_to_plain(heading_tex)[0]
        sec = {"id": f"S{si}", "heading": heading, "heading_tex": heading_tex, "kind": _section_kind(heading)}
        if re.search(r"\\(resumeSubheading|resumeProjectHeading)\b", strip_comments(sbody)):
            sec["type"] = "entries"
            sec["entries"] = _parse_entries(sbody, sec["id"])
        else:
            blk = _parse_item_block(sbody)
            groups = _skills_from(blk[1]) if blk else []
            if blk and groups and sec["kind"] in ("skills", "other", "languages"):
                sec.update(type="skills", prefix=blk[0], suffix=blk[2], groups=groups)
                sec["kind"] = "skills"
            elif blk:
                parts = [tex_to_plain(p)[0] for p in re.split(r"\\\\", blk[1])]
                sec.update(type="lines", prefix=blk[0], suffix=blk[2], lines=[p for p in parts if p],
                           lines_tex=[p.strip() for p in re.split(r"\\\\", blk[1]) if tex_to_plain(p)[0]])
            else:
                sec.update(type="raw", raw=strip_comments(sbody).strip("\n"))
        model["sections"].append(sec)
    return model


def _parse_entries(sbody: str, sid: str) -> list[dict]:
    """Walk a section body: entry headings, bullets, commented alternates and notes."""
    entries: list[dict] = []
    pending: list[str] = []  # comment lines seen before the next entry heading
    cur = None
    in_list = False
    i = 0
    n = len(sbody)
    while i < n:
        line_end = sbody.find("\n", i)
        line_end = n if line_end < 0 else line_end
        line = sbody[i:line_end]
        st = line.strip()
        if st.startswith("%"):
            (cur["_comments"] if (cur is not None and in_list) else pending).append(line)
            i = line_end + 1
            continue
        m = re.search(r"\\(resumeSubheading|resumeProjectHeading|resumeItemListStart|resumeItemListEnd|resumeItem)\b",
                      strip_comment(line))
        if not m:
            i = line_end + 1
            continue
        macro = m.group(1)
        pos = i + m.end()
        if macro in ENTRY_MACROS:
            args, pos = read_args(sbody, pos, ENTRY_MACROS[macro])
            cur = {"id": f"{sid}E{len(entries)}", "macro": macro, "args": [a.strip() for a in args], "bullets": [],
                   "alternates": [], "notes": [], "heading_options": [], "blocked": [], "_comments": [], "_before": pending}
            cur.update(_entry_fields(macro, args))
            entries.append(cur)
            pending = []
            in_list = False
        elif macro == "resumeItemListStart":
            in_list = cur is not None
        elif macro == "resumeItemListEnd":
            in_list = False
        elif macro == "resumeItem" and cur is not None:
            (arg,), pos = read_args(sbody, pos, 1)
            text, bold = tex_to_plain(arg)
            if text:
                cur["bullets"].append({"id": f"{cur['id']}B{len(cur['bullets'])}", "latex": arg.strip(), "text": text,
                                       "bold": bold})
            # a comment on the same line after the closing brace (e.g. "% TODO: ...") is a note
            rest_end = sbody.find("\n", pos)
            tail = sbody[pos:(n if rest_end < 0 else rest_end)]
            if "%" in tail:
                cur["_comments"].append(tail[tail.find("%"):])
        if macro in ENTRY_MACROS or macro == "resumeItem":
            # continue from the end of the macro's arguments, at the next line start
            nl = sbody.find("\n", pos)
            i = n if nl < 0 else nl + 1
        else:
            i = line_end + 1
    for e in entries:
        _attach_comments(e)
    return entries


def _attach_comments(e: dict) -> None:
    before, inside = e.pop("_before"), e.pop("_comments")
    # Before the heading: heading variants and notes.
    collecting_titles = False
    for raw in before:
        c = _comment_text(raw)
        cs = c.strip()
        if not cs or _is_rule(cs):
            continue
        if re.match(r"(?i)^(title|heading)s?( variants?)?\b.*:\s*$", cs):
            collecting_titles = True
            continue
        if collecting_titles and re.match(r"\s{2,}\S", c):
            e["heading_options"] += _heading_options(cs, e["macro"])
            continue
        collecting_titles = False
        m = re.match(r"(?i)^(title variant|other titles?(/stacks?)? used|other title/stack used|other stacks? used)\s*(\(([^)]*)\))?\s*:\s*(.+)$", cs)
        if m and not BLOCK_CUES.search(cs):
            e["heading_options"] += _heading_options(m.group(5), e["macro"], m.group(1))
        else:
            e["notes"].append(_cplain(cs) if "\\" in cs else cs)
    # Inside the item list: alternates, labelled variants, notes, blocked regions.
    blocked = False
    label = ""
    k = 0
    while k < len(inside):
        c = _comment_text(inside[k])
        cs = c.strip()
        k += 1
        if not cs:
            continue
        item = re.match(r"^\\resumeItem\s*\{", cs)
        if item:
            try:
                arg, _ = read_group(cs, cs.find("{"))
            except TexParseError:
                arg = cs[cs.find("{") + 1:]
            text, bold = tex_to_plain(arg)
            if blocked:
                e["blocked"].append(_cplain(arg))
            elif text:
                e["alternates"].append({"id": f"{e['id']}A{len(e['alternates'])}", "text": text, "bold": bold, "label": label})
            continue
        if _is_rule(cs) or re.fullmatch(r"-+\s*(other wordings?.*|bullets)\s*-*", cs, re.I):
            blocked = bool(BLOCK_CUES.search(cs))
            label = ""
            continue
        if BLOCK_CUES.search(cs):
            blocked = True
            text = [cs]
            while k < len(inside) and re.match(r"\s{2,}\S", _comment_text(inside[k])) and not _comment_text(inside[k]).strip().startswith("\\resumeItem"):
                text.append(_comment_text(inside[k]).strip())
                k += 1
            e["blocked"].append(_cplain(" ".join(text)))
            continue
        m = re.match(r"(?i)^(other titles?(/stacks?)? used|other title/stack used|other stacks? used)\s*:\s*(.+)$", cs)
        if m:
            text = m.group(3)
            while k < len(inside) and re.match(r"\s{2,}\S", _comment_text(inside[k])):  # wrapped continuation lines
                text += " " + _comment_text(inside[k]).strip()
                k += 1
            if not blocked:  # a stack listed right under blocked drafts belongs to those drafts
                e["heading_options"] += _heading_options(text, e["macro"], m.group(1))
            blocked = False
            continue
        if cs.endswith(":") and k < len(inside) and re.match(r"\s{2,}\S", _comment_text(inside[k])):
            # "% SWE variant:" followed by indented continuation lines = one alternate wording
            lbl = cs.rstrip(":").strip()
            body = []
            while k < len(inside) and re.match(r"\s{2,}\S", _comment_text(inside[k])):
                body.append(_comment_text(inside[k]).strip())
                k += 1
            text, bold = tex_to_plain(" ".join(body))
            if text:
                (e["blocked"].append(text) if blocked else
                 e["alternates"].append({"id": f"{e['id']}A{len(e['alternates'])}", "text": text, "bold": bold, "label": lbl}))
            continue
        blocked = False
        note = _cplain(cs) if "\\" in cs else cs
        if note:
            e["notes"].append(note)
    # Numbers that only appear in blocked material are off limits.
    allowed = set()
    for t in [b["text"] for b in e["bullets"]] + [a["text"] for a in e["alternates"]]:
        allowed |= numbers_of(t)
    e["blocked_numbers"] = sorted({x for t in e["blocked"] for x in numbers_of(t)} - allowed)
    # Keep heading options unique and different from the current heading.
    seen, opts = set(), []
    for o in e["heading_options"]:
        key = (norm(o["title"]), norm(o["stack"]))
        if key not in seen:
            seen.add(key)
            opts.append(o)
    e["heading_options"] = opts


# ---------------------------------------------------------------------------
# Render tailored content back to LaTeX
# ---------------------------------------------------------------------------

def _bullet_tex(b: dict) -> str:
    if b.get("latex") and not b.get("edited") and b.get("text") == b.get("orig_text"):
        # "$\sim$70%" in a master prints U+223C, which some resume parsers garble; print a plain tilde
        return re.sub(r"\$\s*\\sim\s*\$(?=\s*\\?[\d(\\])", r"\\textasciitilde{}", b["latex"])
    return plain_to_tex(b["text"], b.get("bold"))


def _entry_tex(e: dict) -> str:
    t = e.get("tex") or {}
    args = list(t.get("args") or [])
    macro = t.get("macro", "resumeSubheading")
    if macro == "resumeProjectHeading":
        name, stack = e.get("title") or t.get("name") or "", t.get("stack") or ""
        if name != t.get("name") or stack != t.get("orig_stack", stack) or not args:
            head = r"\textbf{" + escape_tex(name) + "}" + (r" $|$ \emph{" + escape_tex(stack) + "}" if stack else "")
            args = [head, args[1] if len(args) > 1 else ""]
        lines = ["  \\resumeProjectHeading", f"    {{{args[0]}}}{{{args[1]}}}"]
    else:
        if e.get("title") != t.get("orig_title") and len(args) == 4:
            args[2] = escape_tex(e.get("title") or "")
        while len(args) < 4:
            args.append("")
        lines = ["  \\resumeSubheading", f"    {{{args[0]}}}{{{args[1]}}}", f"    {{{args[2]}}}{{{args[3]}}}"]
    inc = [b for b in e.get("bullets", []) if b.get("include")]
    if inc:
        lines.append("    \\resumeItemListStart")
        for b in inc:
            lines.append("      \\resumeItem{" + _bullet_tex(b) + "}")
        lines.append("    \\resumeItemListEnd")
    return "\n".join(lines)


def content_to_tex(content: dict) -> str:
    """Full LaTeX source for a tailored resume version (master preamble + header + tailored body)."""
    t = content["tex"]
    preamble = t["preamble"].rstrip()
    meta = content.get("meta") or {}
    if re.search(r"\\usepackage(\[[^\]]*\])?\{[^}]*hyperref", strip_comments(preamble)) and meta.get("job_title"):
        name = (content.get("contact") or {}).get("name") or ""
        def m(x):
            return escape_tex(x).replace(",", "{,}")
        preamble += ("\n\\hypersetup{pdftitle={" + m(f"{name} - {meta['job_title']} Resume") + "}, pdfauthor={" + m(name)
                     + "}, pdfsubject={" + m(meta["job_title"]) + "}, pdfkeywords={" + m(", ".join(meta.get("keywords") or [])) + "}}")
    out = [preamble, "", r"\begin{document}", "", t["header"].rstrip(), ""]
    for s in content.get("sections", []):
        st = s.get("tex") or {}
        body = []
        if s.get("entries") is not None and st.get("type", "entries") == "entries":
            shown = [e for e in s["entries"] if e.get("include", True)
                     and (any(b.get("include") for b in e.get("bullets", [])) or s.get("kind") in ("education", "experience"))]
            if not shown:
                continue
            body.append(r"\resumeSubHeadingListStart")
            body.extend(_entry_tex(e) for e in shown)
            body.append(r"\resumeSubHeadingListEnd")
        elif s.get("skills") is not None:
            groups = [g for g in s["skills"] if g.get("items")]
            if not groups:
                continue
            rows = []
            for g in groups:
                items = escape_tex(", ".join(i["text"] for i in g["items"]))
                rows.append((r"\textbf{" + escape_tex(g["label"]) + "}{: " + items + "}") if g.get("label") else items)
            inner = " \\\\\n    ".join(rows)
            body.append(st.get("prefix", r"\begin{itemize}[leftmargin=0.15in, label={}]" + "\n  \\small{\\item{").rstrip()
                        + "\n    " + inner + "\n  " + st.get("suffix", "}}\n\\end{itemize}").lstrip())
        elif s.get("lines") is not None:
            lines = [ln for ln in s["lines"] if ln.get("include", True)]
            if not lines:
                continue
            rows = [(ln["latex"] if ln.get("latex") and ln.get("text") == ln.get("orig_text") else plain_to_tex(ln["text"]))
                    for ln in lines]
            inner = " \\\\\n    ".join(rows)
            body.append(st.get("prefix", r"\begin{itemize}[leftmargin=0.15in, label={}]" + "\n  \\small{\\item{").rstrip()
                        + "\n    " + inner + "\n  " + st.get("suffix", "}}\n\\end{itemize}").lstrip())
        elif st.get("raw"):
            body.append(st["raw"])
        else:
            continue
        out.append("% " + "-" * 69)
        out.append("\\section{" + st.get("heading_tex", escape_tex(s["heading"])) + "}")
        out.extend(body)
        out.append("")
    out.append(r"\end{document}")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# Compile
# ---------------------------------------------------------------------------

ENGINES = ("pdflatex", "tectonic", "xelatex", "lualatex")
FIXED_EPOCH = "946684800"  # 2000-01-01: identical source gives identical PDF bytes (stable approval hashes)


def find_engine(cmd: str | None = None) -> list[str] | None:
    """The LaTeX command to use: APPLYDESK_LATEX_CMD if set, else the first engine found on PATH."""
    if cmd:
        argv = shlex.split(cmd)
        exe = shutil.which(argv[0]) if argv else None
        return [exe] + argv[1:] if exe else None
    for name in ENGINES:
        exe = shutil.which(name)
        if exe:
            return [exe]
    return None


def engine_name(cmd: str | None = None) -> str | None:
    argv = find_engine(cmd)
    return Path(argv[0]).stem if argv else None


def _engine_argv(argv: list[str]) -> list[str]:
    name = Path(argv[0]).stem.lower()
    if len(argv) > 1:
        return argv + ["resume.tex"]
    if name == "tectonic":
        return argv + ["--keep-logs", "resume.tex"]
    return argv + ["-interaction=nonstopmode", "-halt-on-error", "-no-shell-escape", "resume.tex"]


def _determinism(source: str) -> str:
    """pdfTeX: omit dates and the random trailer ID so identical source gives identical bytes."""
    hook = ("\\ifdefined\\pdftrailerid\\pdftrailerid{}\\fi"
            "\\ifdefined\\pdfinfoomitdate\\pdfinfoomitdate=1\\fi\n")
    return re.sub(r"(\\documentclass(\[[^\]]*\])?\{[^}]*\})", lambda m: m.group(1) + "\n" + hook, source, count=1)


def compile_tex(source: str, cmd: str | None = None, cache_dir: Path | None = None, timeout: int = 90) -> bytes:
    argv = find_engine(cmd)
    if not argv:
        raise LatexUnavailable("No LaTeX engine found (pdflatex, tectonic, xelatex or lualatex).")
    src = _determinism(source)
    key = hashlib.sha256((" ".join(Path(a).name for a in argv) + "\n" + src).encode("utf-8")).hexdigest()
    if cache_dir:
        hit = Path(cache_dir) / f"{key}.pdf"
        if hit.exists():
            return hit.read_bytes()
    env = dict(os.environ, SOURCE_DATE_EPOCH=FIXED_EPOCH, FORCE_SOURCE_DATE="1")
    with tempfile.TemporaryDirectory() as td:
        (Path(td) / "resume.tex").write_text(src, encoding="utf-8")
        try:
            p = subprocess.run(_engine_argv(argv), cwd=td, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=timeout, env=env, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise TexCompileError(f"LaTeX didn't finish within {timeout} seconds.")
        except OSError as e:
            raise LatexUnavailable(f"Couldn't start {argv[0]} ({e.strerror or e}).")
        pdf = Path(td) / "resume.pdf"
        if p.returncode != 0 or not pdf.exists():
            log = (Path(td) / "resume.log")
            text = log.read_text(encoding="utf-8", errors="replace") if log.exists() else (p.stdout or "") + (p.stderr or "")
            errs = [l for l in text.splitlines() if l.startswith("!")] or text.strip().splitlines()[-3:]
            ctx = re.findall(r"^l\.(\d+) (.*)$", text, re.M)
            detail = "; ".join(errs[:2]) + (f" (line {ctx[0][0]}: {ctx[0][1][:80]})" if ctx else "")
            raise TexCompileError("LaTeX failed: " + (detail or "unknown error"))
        data = pdf.read_bytes()
    if cache_dir:
        Path(cache_dir).mkdir(parents=True, exist_ok=True)
        (Path(cache_dir) / f"{key}.pdf").write_bytes(data)
    return data


# ---------------------------------------------------------------------------
# Approximate renderer (no LaTeX installed)
# ---------------------------------------------------------------------------

def _serif_fonts():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    sets = [("/usr/share/fonts/truetype/liberation/LiberationSerif-%s.ttf", ("Regular", "Bold", "Italic", "BoldItalic")),
            ("/usr/share/fonts/truetype/dejavu/DejaVuSerif%s.ttf", ("", "-Bold", "-Italic", "-BoldItalic")),
            ("C:/Windows/Fonts/times%s.ttf", ("", "bd", "i", "bi")),
            ("/Library/Fonts/Times New Roman%s.ttf", ("", " Bold", " Italic", " Bold Italic")),
            ("/System/Library/Fonts/Supplemental/Times New Roman%s.ttf", ("", " Bold", " Italic", " Bold Italic"))]
    for pat, sfx in sets:
        paths = [pat % s for s in sfx]
        if all(Path(p).exists() for p in paths):
            try:
                names = ["ADS-R", "ADS-B", "ADS-I", "ADS-BI"]
                for nm, pth in zip(names, paths):
                    if nm not in pdfmetrics.getRegisteredFontNames():
                        pdfmetrics.registerFont(TTFont(nm, pth))
                return names
            except Exception:
                continue
    return ["Times-Roman", "Times-Bold", "Times-Italic", "Times-BoldItalic"]


def fallback_pdf(content: dict, path: Path) -> Path:
    """Approximate the Jake template (serif, small-caps headings with a rule, right-aligned dates)
    with reportlab, for when no LaTeX engine is installed. Page fitting with it is approximate."""
    from xml.sax.saxutils import escape, unescape

    from reportlab.lib.pagesizes import letter
    from reportlab.pdfbase.pdfmetrics import stringWidth
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import inch
    from reportlab.platypus import HRFlowable, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    from .render import entry_header  # noqa: F401  (kept for parity with the generic exporter)

    R, B, I, BI = _serif_fonts()
    c = content.get("contact", {})
    doc = SimpleDocTemplate(str(path), pagesize=letter, leftMargin=0.5 * inch, rightMargin=0.5 * inch, topMargin=0.5 * inch,
                            bottomMargin=0.5 * inch, invariant=1, title=f"Resume - {c.get('name', '')}",
                            author=c.get("name", ""), creator="ApplyDesk", producer="ApplyDesk")
    W = letter[0] - inch
    name = ParagraphStyle("n", fontName=B, fontSize=24, leading=28, alignment=1)
    small = ParagraphStyle("s", fontName=R, fontSize=10, leading=12, alignment=1)
    head = ParagraphStyle("h", fontName=R, fontSize=13, leading=15, spaceBefore=4)
    body = ParagraphStyle("b", fontName=R, fontSize=10, leading=11.6)
    from .render import bullet_font
    bul = ParagraphStyle("u", parent=body, leftIndent=0.35 * inch, bulletIndent=0.2 * inch, spaceAfter=0.5,
                         bulletFontName=bullet_font(R))
    left_b = ParagraphStyle("lb", fontName=B, fontSize=11, leading=13)
    right = ParagraphStyle("r", fontName=R, fontSize=11, leading=13, alignment=2)
    left_i = ParagraphStyle("li", fontName=I, fontSize=10, leading=12)
    right_i = ParagraphStyle("ri", fontName=I, fontSize=10, leading=12, alignment=2)

    def rich(text, bold=()):
        out, i, spans = [], 0, []
        for ph in sorted({b for b in bold if b}, key=len, reverse=True):
            for m in re.finditer(re.escape(ph), text):
                if not any(m.start() < e and s < m.end() for s, e in spans):
                    spans.append((m.start(), m.end()))
        for s, e in sorted(spans):
            out.append(escape(text[i:s]) + f"<font name='{B}'>" + escape(text[s:e]) + "</font>")
            i = e
        out.append(escape(text[i:]))
        return "".join(out)

    def smallcaps(t):
        return "".join(f"<font size='13'>{escape(w[0])}</font><font size='10'>{escape(w[1:].upper())}</font> " for w in t.split())

    def row(l, r, ls, rs):
        # Like the template's tabular*: the right column (dates/location) takes only the width its text
        # needs and the left side gets the rest, so a long project heading doesn't wrap into a phantom column.
        avail = W - 0.15 * inch
        if not r:
            tb = Table([[Paragraph(l, ls)]], colWidths=[avail])
        else:
            rw = min(stringWidth(unescape(r), rs.fontName, rs.fontSize) + 2, W * 0.4)
            tb = Table([[Paragraph(l, ls), Paragraph(r, rs)]], colWidths=[avail - rw, rw])
        tb.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                                ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
        tb.hAlign = "RIGHT"
        return tb

    contact = " | ".join(x for x in [c.get("phone"), c.get("email")] + list(c.get("links") or []) if x)
    flow = [Paragraph(escape(c.get("name", "")), name), Paragraph(escape(contact), small)]
    if c.get("location"):
        flow.append(Paragraph(escape(c["location"]), small))
    for s in content.get("sections", []):
        items = []
        for e in s.get("entries", []) or []:
            if not e.get("include", True):
                continue
            inc = [b for b in e["bullets"] if b.get("include")]
            if not inc and s.get("kind") not in ("education", "experience"):
                continue
            t = e.get("tex") or {}
            dates = " – ".join(x for x in (e.get("start_date"), e.get("end_date")) if x)
            if t.get("macro") == "resumeProjectHeading":
                head_txt = f"<font name='{B}'>{escape(e.get('title') or '')}</font>"
                if t.get("stack"):
                    head_txt += f" | <font name='{I}'>{escape(t['stack'])}</font>"
                side = " | ".join(f'<link href="{escape(l["url"], {'"': "&quot;"})}"><u>{escape(l["label"])}</u></link>'
                                  for l in t.get("links") or [] if l.get("label")) or escape(dates)
                items.append(row(head_txt, side, ParagraphStyle("p", parent=body, fontSize=10), right))
            else:
                items.append(row(escape(e.get("org") or ""), escape(dates), left_b, right))
                items.append(row(escape(e.get("title") or ""), escape(e.get("location") or ""), left_i, right_i))
            for b in inc:
                items.append(Paragraph(rich(b["text"], b.get("bold") or []), bul, bulletText="•"))
            items.append(Spacer(1, 2))
        for g in s.get("skills", []) or []:
            items.append(Paragraph((f"<font name='{B}'>{escape(g['label'])}</font>: " if g.get("label") else "")
                                   + escape(", ".join(i["text"] for i in g["items"])), ParagraphStyle("k", parent=body, leftIndent=0.15 * inch)))
        for ln in s.get("lines", []) or []:
            if ln.get("include", True):
                items.append(Paragraph(escape(ln["text"]), ParagraphStyle("l", parent=body, leftIndent=0.15 * inch)))
        if items:
            flow.append(Paragraph(smallcaps(s["heading"]), head))
            flow.append(HRFlowable(width="100%", thickness=0.6, color="#000000", spaceBefore=1, spaceAfter=3))
            flow.extend(items)
    doc.build(flow)
    return path


# ---------------------------------------------------------------------------
# Page measurement
# ---------------------------------------------------------------------------

def page_fill(pdf_path: Path) -> float:
    """How far down the last page the text reaches, as a fraction of the usable height (0-1)."""
    try:
        import pdfplumber
        with pdfplumber.open(str(pdf_path)) as pdf:
            pg = pdf.pages[-1]
            bottoms = [ch["bottom"] for ch in pg.chars]
            if not bottoms:
                return 0.0
            tops = [ch["top"] for ch in pdf.pages[0].chars]
            top = min(tops) if tops else 36.0
            usable = pg.height - 2 * top
            return max(0.0, min(1.0, (max(bottoms) - top) / usable)) if usable > 0 else 0.0
    except Exception:
        return 0.0


# ---------------------------------------------------------------------------
# Rendering entry point used by the exporter
# ---------------------------------------------------------------------------

SETTINGS = {"cmd": None, "cache_dir": None}
_LAST = {"engine": None, "error": None, "approximate": False}


def configure(cmd: str | None = None, cache_dir: Path | None = None) -> None:
    SETTINGS["cmd"] = cmd or None
    SETTINGS["cache_dir"] = Path(cache_dir) if cache_dir else None


def render_pdf(content: dict, path: Path) -> Path:
    """Compile the version with LaTeX. Without a LaTeX engine (or if compiling fails), draw an
    approximation of the template with reportlab and record why, so the UI can say so."""
    try:
        data = compile_tex(content_to_tex(content), SETTINGS["cmd"], SETTINGS["cache_dir"])
        Path(path).write_bytes(data)
        _LAST.update(engine=engine_name(SETTINGS["cmd"]), error=None, approximate=False)
        return Path(path)
    except LatexUnavailable as e:
        _LAST.update(engine=None, error=str(e), approximate=True)
    except TexCompileError as e:
        _LAST.update(engine=engine_name(SETTINGS["cmd"]), error=str(e), approximate=True)
    return fallback_pdf(content, Path(path))


def last_render() -> dict:
    return dict(_LAST)


# ---------------------------------------------------------------------------
# Measuring the compiled PDF (line counts per bullet, margin overflow)
# ---------------------------------------------------------------------------

def pdf_measure(pdf_path: Path) -> dict:
    """Read line geometry from the PDF: each bullet's line count and how full its last line is,
    and any line that runs past the right margin (e.g. a long project heading)."""
    import pdfplumber
    bullets, overflow = [], []
    with pdfplumber.open(str(pdf_path)) as pdf:
        for pg in pdf.pages:
            chars = sorted([c for c in pg.chars if c["text"].strip()], key=lambda c: (c["top"], c["x0"]))
            lines: list[list[dict]] = []
            for ch in chars:
                if lines and abs(ch["top"] - lines[-1][0]["top"]) <= 3.5:
                    lines[-1].append(ch)
                else:
                    lines.append([ch])
            if not lines:
                continue
            left = min(c["x0"] for ln in lines for c in ln)
            right = pg.width - left  # symmetric margins
            cur = None
            for ln in lines:
                ln.sort(key=lambda c: c["x0"])
                glyph = ln[0]["text"] in "•∙●◦"
                body = ln[1:] if glyph else ln
                if not body:
                    continue
                x0, x1 = body[0]["x0"], max(c["x1"] for c in body)
                text = "".join(c["text"] for c in body)
                if x1 > right + 1.5:
                    overflow.append({"text": text, "over_pt": round(x1 - right, 1)})
                if glyph:
                    cur = {"lines": 1, "x0": x0, "last_x1": x1, "right": right, "text": text}
                    bullets.append(cur)
                elif cur is not None and abs(x0 - cur["x0"]) < 2.0:
                    cur["lines"] += 1
                    cur["last_x1"] = x1
                    cur["text"] += text
                else:
                    cur = None
    for b in bullets:
        width = b["right"] - b["x0"]
        b["last_fill"] = round((b["last_x1"] - b["x0"]) / width, 3) if width > 0 else 1.0
    return {"bullets": bullets, "overflow": overflow}


def expected_lines(content: dict) -> list[str]:
    """Lines as the template lays them out, for the reading-order extraction check."""
    c = content.get("contact", {})
    lines = [c.get("name", "")] + [x for x in (c.get("email"),) if x]
    for s in content.get("sections", []):
        body = []
        for e in s.get("entries", []) or []:
            inc = [b for b in e["bullets"] if b.get("include")]
            if not e.get("include", True) or (not inc and s.get("kind") not in ("education", "experience")):
                continue
            t = e.get("tex") or {}
            dates = " – ".join(x for x in (e.get("start_date"), e.get("end_date")) if x)
            if t.get("macro") == "resumeProjectHeading":
                body.append(" | ".join(x for x in (e.get("title"), t.get("stack")) if x))
            else:
                args = [tex_to_plain(a)[0] for a in (t.get("args") or [])]
                if len(args) == 4:
                    body += [args[0] + " " + args[1], (e.get("title") or args[2]) + " " + args[3]]
                else:
                    body.append(" ".join(x for x in (e.get("title"), e.get("org"), dates) if x))
            body += [b["text"] for b in inc]
        for g in s.get("skills", []) or []:
            body.append((g["label"] + ": " if g.get("label") else "") + ", ".join(i["text"] for i in g["items"]))
        body += [ln["text"] for ln in s.get("lines", []) or [] if ln.get("include", True)]
        if body:
            lines += [s["heading"]] + body
    return [l for l in lines if l]
