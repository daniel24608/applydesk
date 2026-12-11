"""Profile: master resume import, verified facts, answer bank, preferences."""
from __future__ import annotations

import hashlib
import re
import shutil
from pathlib import Path

from .db import DB, jdump, jload, now
from .resume_parser import ENTRY_KINDS, parse_resume, standard_heading
from .textutil import clean, norm

CATEGORY_BY_SECTION = {
    "experience": "accomplishment", "projects": "accomplishment", "leadership": "responsibility",
    "education": "education_detail", "awards": "award", "certifications": "certification",
    "publications": "publication", "languages": "language", "interests": "interest", "other": "other",
}

# Standard screening topics the user can answer once and reuse. Sensitive topics are only
# ever answered from here, never inferred.
ANSWER_BANK_KEYS = [
    ("work_authorization", "Are you legally authorized to work in the country of the job? (Answer per country if needed.)"),
    ("sponsorship", "Will you now or in the future require visa sponsorship?"),
    ("salary_expectation", "What are your salary expectations?"),
    ("availability", "When can you start? / What is your notice period?"),
    ("relocation", "Are you willing to relocate?"),
    ("onsite", "Are you able to work on-site or hybrid as required?"),
    ("travel", "Are you willing to travel? How much?"),
    ("clearance", "Do you hold or can you obtain a security clearance?"),
    ("drivers_license", "Do you have a valid driver's license?"),
    ("background_check", "Are you willing to undergo a background check?"),
    ("age_18", "Are you at least 18 years old?"),
    ("eeo_gender", "Voluntary self-identification: gender"),
    ("eeo_race", "Voluntary self-identification: race/ethnicity"),
    ("eeo_veteran", "Voluntary self-identification: veteran status"),
    ("eeo_disability", "Voluntary self-identification: disability status"),
    ("pronouns", "Pronouns (optional)"),
    ("how_heard", "How did you hear about this role?"),
]


def file_sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Master resume import
# ---------------------------------------------------------------------------

HIDDEN = ("rejected", "retired")


class EmptyResumeError(Exception):
    """Nothing usable was parsed; the profile is left untouched."""

    def __init__(self, notes):
        super().__init__("No resume content found.")
        self.notes = notes


def import_master_resume(db: DB, files_dir: Path, src_path: Path, filename: str, mode: str = "replace",
                         keep_manual: bool = True) -> dict:
    """Store the original file untouched and propose experiences/facts as *pending*.

    Facts whose text exactly matches an existing fact are linked to it (keeping its confirmation)
    rather than duplicated.

    mode="replace" (default): entries and facts from earlier uploads that are not in this resume
    are retired — hidden and unused, but restorable with restore_retired(). Facts you added by
    hand are kept if their entry is still in the new resume (keep_manual=True).
    mode="add": nothing existing is touched."""
    tex = None
    if src_path.suffix.lower() == ".tex":
        from .texresume import parse_tex
        tex = parse_tex(src_path.read_text(encoding="utf-8", errors="replace"))
        parsed = parsed_from_tex(tex)
    else:
        parsed = parse_resume(src_path)
    if not any(s.get("entries") or s.get("skills") or s.get("text") or s.get("lines") for s in parsed.sections):
        # Never let an unreadable file wipe the profile in replace mode.
        raise EmptyResumeError(parsed.layout_notes)
    sha = file_sha(src_path)
    dest_dir = files_dir / "master"
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe_name = "".join(c for c in filename if c.isalnum() or c in "._- ") or "resume"
    dest = dest_dir / f"{sha[:12]}_{safe_name}"
    if not dest.exists():
        shutil.copyfile(src_path, dest)

    # Prefer live rows over retired ones when the same text exists twice.
    existing_facts = {}
    for f in db.all("SELECT * FROM facts WHERE status != 'rejected' ORDER BY status = 'retired' DESC, id"):
        existing_facts[norm(f["text"])] = f
    existing_exps = {}
    for e in db.all("SELECT * FROM experiences WHERE status != 'rejected' ORDER BY status = 'retired' DESC, id"):
        existing_exps[(norm(e["title"] or ""), norm(e["org"] or ""), e["start_date"] or "")] = e
    created_facts = linked_facts = created_exps = updated_exps = 0
    ts = now()
    with db.tx():
        db.run("UPDATE master_resumes SET is_current = 0")
        mid = db.run(
            "INSERT INTO master_resumes (filename, file_path, sha256, text, structure, layout_notes, uploaded_at, is_current) "
            "VALUES (?,?,?,?,?,?,?,1)",
            filename, str(dest), sha, parsed.text, "{}", jdump(parsed.layout_notes), ts)

        def add_fact(text, category, exp_id=None, group_label=None, pos=0):
            nonlocal created_facts, linked_facts
            t = clean(text)
            ex = existing_facts.get(norm(t))
            if ex:
                linked_facts += 1
                if ex.get("status") == "retired":  # came back in this resume → restore its earlier status
                    db.run("UPDATE facts SET status = COALESCE(retired_from, 'pending'), retired_by = NULL, retired_from = NULL WHERE id = ?", ex["id"])
                    ex["status"] = "restored"
                if exp_id and ex.get("experience_id") != exp_id:  # the new resume decides which entry it belongs to
                    db.run("UPDATE facts SET experience_id = ? WHERE id = ?", exp_id, ex["id"])
                    ex["experience_id"] = exp_id
                return ex["id"]
            fid = db.run(
                "INSERT INTO facts (experience_id, text, category, group_label, source, source_ref, status, position, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                exp_id, t, category, group_label, "resume_import", f"master:{mid}", "pending", pos, ts)
            existing_facts[norm(t)] = {"id": fid, "text": t}
            created_facts += 1
            return fid

        struct_sections = []
        for si, s in enumerate(parsed.sections):
            kind = s["kind"]
            sec = {"heading": s["heading"], "kind": kind, "standard_heading": standard_heading(kind, s["heading"]), "items": []}
            if "entries" in s:
                for ei, e in enumerate(s["entries"]):
                    key = (norm(e["title"]), norm(e["org"]), e["start_date"])
                    ex = existing_exps.get(key)
                    if ex:
                        exp_id = ex["id"]
                        if ex.get("status") == "retired":
                            db.run("UPDATE experiences SET status = COALESCE(retired_from, 'pending'), retired_by = NULL, retired_from = NULL WHERE id = ?", exp_id)
                            ex["status"] = "restored"
                        db.run("UPDATE experiences SET position = ? WHERE id = ?", si * 100 + ei, exp_id)
                        cur = db.one("SELECT * FROM experiences WHERE id = ?", exp_id)
                        changed = {k: v for k, v in (("end_date", e["end_date"]), ("location", e["location"])) if v and v != (cur[k] or "")}
                        if changed:  # the newer resume wins; changed details need your re-check
                            db.run("UPDATE experiences SET end_date = ?, end_ym = ?, location = ?, header_raw = ?, status = 'pending', "
                                   "confirmed_at = NULL WHERE id = ?", e["end_date"] or cur["end_date"],
                                   jdump(e["end"]) if "end_date" in changed else cur["end_ym"],
                                   e["location"] or cur["location"], e["header_raw"], exp_id)
                            updated_exps += 1
                    else:
                        exp_id = db.run(
                            "INSERT INTO experiences (master_resume_id, section, kind, title, org, location, start_date, end_date, "
                            "start_ym, end_ym, header_raw, position, status, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            mid, kind, ENTRY_KINDS[kind], e["title"], e["org"], e["location"], e["start_date"], e["end_date"],
                            jdump(e["start"]), jdump(e["end"]), e["header_raw"], si * 100 + ei, "pending", ts)
                        existing_exps[key] = {"id": exp_id}
                        created_exps += 1
                    fids = [add_fact(b, CATEGORY_BY_SECTION[kind], exp_id, None, bi) for bi, b in enumerate(e["bullets"])]
                    alt = [add_fact(a, "alternate wording", exp_id, None, 100 + ai) for ai, a in enumerate(e.get("alternates") or [])]
                    sec["items"].append({"type": "entry", "experience_id": exp_id, "fact_ids": fids, "alt_fact_ids": alt})
            elif "skills" in s:
                for g in s["skills"]:
                    fids = [add_fact(it, "skill", None, g["label"], ii) for ii, it in enumerate(g["items"])]
                    sec["items"].append({"type": "skills_group", "label": g["label"], "fact_ids": fids})
            elif "text" in s:
                if s["text"]:
                    sec["items"].append({"type": "text", "fact_ids": [add_fact(s["text"], "summary")]})
            else:
                for li, line in enumerate(s.get("lines", [])):
                    sec["items"].append({"type": "line", "fact_ids": [add_fact(line, CATEGORY_BY_SECTION.get(kind, "other"), None, None, li)]})
            struct_sections.append(sec)
        struct = {"contact": parsed.contact, "sections": struct_sections}
        if tex is not None:
            link_tex_facts(tex, struct_sections)
            struct["tex"] = tex
            # You wrote the LaTeX master as your source of truth, so its entries and wordings start confirmed.
            keep_ids = {fid for sec in struct_sections for it in sec["items"] for fid in it.get("fact_ids", []) + it.get("alt_fact_ids", [])}
            for fid in keep_ids:
                db.run("UPDATE facts SET status = 'confirmed', confirmed_at = ? WHERE id = ? AND status = 'pending'", ts, fid)
            for it in (it for sec in struct_sections for it in sec["items"] if it.get("experience_id")):
                db.run("UPDATE experiences SET status = 'confirmed', confirmed_at = ? WHERE id = ? AND status = 'pending'", ts, it["experience_id"])
        db.run("UPDATE master_resumes SET structure = ? WHERE id = ?", jdump(struct), mid)

        retired_facts = retired_exps = 0
        if mode == "replace":
            keep_f = {fid for sec in struct_sections for it in sec["items"] for fid in it.get("fact_ids", []) + it.get("alt_fact_ids", [])}
            keep_e = {it["experience_id"] for sec in struct_sections for it in sec["items"] if it.get("experience_id")}
            parents = {r["id"]: r["supersedes_id"] for r in db.all("SELECT id, supersedes_id FROM facts")}

            def descends_from_kept(fid):
                seen = set()
                while fid and fid not in seen:
                    if fid in keep_f:
                        return True
                    seen.add(fid)
                    fid = parents.get(fid)
                return False

            for f in db.all("SELECT * FROM facts WHERE status IN ('pending', 'confirmed')"):
                if f["id"] in keep_f:
                    continue
                if f["supersedes_id"] and descends_from_kept(f["supersedes_id"]):
                    continue  # your confirmed/pending revision of a fact that is still in the resume
                manual = f["source"] != "resume_import"
                if manual and keep_manual and (f["experience_id"] is None or f["experience_id"] in keep_e):
                    continue
                db.run("UPDATE facts SET retired_from = status, status = 'retired', retired_by = ? WHERE id = ?", mid, f["id"])
                retired_facts += 1
            for e in db.all("SELECT id FROM experiences WHERE status IN ('pending', 'confirmed')"):
                if e["id"] not in keep_e:
                    db.run("UPDATE experiences SET retired_from = status, status = 'retired', retired_by = ? WHERE id = ?", mid, e["id"])
                    retired_exps += 1

        # Prefill empty profile contact fields from the resume (user can edit).
        prof = db.one("SELECT * FROM profile WHERE id = 1")
        c = parsed.contact
        db.run(
            "UPDATE profile SET full_name = COALESCE(NULLIF(full_name,''), ?), email = COALESCE(NULLIF(email,''), ?), "
            "phone = COALESCE(NULLIF(phone,''), ?), location = COALESCE(NULLIF(location,''), ?), "
            "links = COALESCE(NULLIF(links,''), ?), updated_at = ? WHERE id = 1",
            c["name"], c["email"], c["phone"], c["location"], "\n".join(c["links"]), ts)
    return {"master_resume_id": mid, "facts_created": created_facts, "facts_linked": linked_facts,
            "facts_retired": retired_facts, "experiences_retired": retired_exps, "experiences_updated": updated_exps, "mode": mode,
            "experiences_created": created_exps, "layout_notes": parsed.layout_notes, "had_profile": bool(prof and prof.get("full_name"))}


def parsed_from_tex(tex: dict):
    """The LaTeX model in the shape the importer expects (sections of entries, skills or lines)."""
    from .resume_parser import ParsedResume
    from .textutil import extract_date_range
    sections, text = [], [tex["contact"].get("name", "")]
    for s in tex["sections"]:
        text.append(s["heading"].upper())
        out = {"heading": s["heading"], "kind": s["kind"]}
        if s.get("type") == "entries":
            kind = s["kind"] if s["kind"] in ENTRY_KINDS else "projects"
            out["kind"] = kind
            out["entries"] = []
            for e in s["entries"]:
                start, end, _ = extract_date_range(" – ".join(x for x in (e.get("start_date"), e.get("end_date")) if x))
                out["entries"].append({"title": e["title"], "org": e.get("org") or "", "location": e.get("location") or "",
                                       "start": start, "end": end, "start_date": e.get("start_date") or "",
                                       "end_date": e.get("end_date") or "", "header_raw": " | ".join(tex_plain_args(e)),
                                       "bullets": [b["text"] for b in e["bullets"]],
                                       "alternates": [a["text"] for a in e["alternates"]]})
                text.append(" | ".join(tex_plain_args(e)))
                text += ["• " + b["text"] for b in e["bullets"]]
        elif s.get("type") == "skills":
            out["skills"] = [{"label": g["label"], "items": list(g["items"])} for g in s["groups"]]
            text += [f"{g['label']}: {', '.join(g['items'])}" for g in s["groups"]]
        else:
            out["lines"] = list(s.get("lines") or [])
            text += out["lines"]
        sections.append(out)
    return ParsedResume(text="\n".join(text), contact=dict(tex["contact"]), sections=sections, layout_notes=[])


def tex_plain_args(e: dict) -> list[str]:
    from .texresume import tex_to_plain
    return [tex_to_plain(a)[0] for a in e.get("args", [])]


def link_tex_facts(tex: dict, struct_sections: list[dict]) -> None:
    """Record the fact and entry ids on the LaTeX model so tailored bullets link to your profile."""
    for s, ss in zip(tex["sections"], struct_sections):
        if s.get("type") == "entries":
            for e, it in zip(s["entries"], ss["items"]):
                e["experience_id"] = it.get("experience_id")
                for b, fid in zip(e["bullets"], it.get("fact_ids", [])):
                    b["fact_id"] = fid
                for a, fid in zip(e["alternates"], it.get("alt_fact_ids", [])):
                    a["fact_id"] = fid
        elif s.get("type") == "skills":
            for g, it in zip(s["groups"], ss["items"]):
                g["fact_ids"] = it.get("fact_ids", [])
        elif s.get("type") == "lines":
            s["fact_ids"] = [fid for it in ss["items"] for fid in it.get("fact_ids", [])]


def restore_retired(db: DB, master_id: int) -> int:
    """Undo a replace: bring back everything the given upload retired, with its earlier status."""
    n = 0
    for table in ("facts", "experiences"):
        n += db.conn.execute(f"UPDATE {table} SET status = COALESCE(retired_from, 'pending'), retired_by = NULL, retired_from = NULL "
                             f"WHERE status = 'retired' AND retired_by = ?", (master_id,)).rowcount
    return n


def retired_by_upload(db: DB, master_id: int) -> int:
    return (db.val("SELECT COUNT(*) FROM facts WHERE status = 'retired' AND retired_by = ?", master_id) or 0) + \
           (db.val("SELECT COUNT(*) FROM experiences WHERE status = 'retired' AND retired_by = ?", master_id) or 0)


def remove_items(db: DB, fact_ids=(), experience_ids=()) -> int:
    """Remove facts and entries from the profile. Removing an entry removes its facts too."""
    n = 0
    with db.tx():
        for eid in experience_ids:
            n += db.conn.execute("UPDATE experiences SET status = 'rejected' WHERE id = ? AND status != 'rejected'", (eid,)).rowcount
            n += db.conn.execute("UPDATE facts SET status = 'rejected' WHERE experience_id = ? AND status != 'rejected'", (eid,)).rowcount
        for fid in fact_ids:
            n += db.conn.execute("UPDATE facts SET status = 'rejected' WHERE id = ? AND status != 'rejected'", (fid,)).rowcount
    return n


def clear_profile(db: DB, scope: str) -> int:
    """scope='pending': remove everything not yet confirmed. scope='all': remove every entry and fact
    (contact details, preferences and saved screening answers are kept)."""
    where = "status = 'pending'" if scope == "pending" else "status NOT IN ('rejected')"
    with db.tx():
        n = db.conn.execute(f"UPDATE facts SET status = 'rejected' WHERE {where}").rowcount
        n += db.conn.execute(f"UPDATE experiences SET status = 'rejected' WHERE {where}").rowcount
        if scope == "pending":
            # facts under an entry that was just removed go too
            n += db.conn.execute("UPDATE facts SET status = 'rejected' WHERE status != 'rejected' AND experience_id IN "
                                 "(SELECT id FROM experiences WHERE status = 'rejected')").rowcount
    return n


def current_master(db: DB) -> dict | None:
    m = db.one("SELECT * FROM master_resumes WHERE is_current = 1 ORDER BY id DESC LIMIT 1")
    if m:
        m["structure"] = jload(m["structure"], {})
        m["layout_notes"] = jload(m["layout_notes"], [])
    return m


# ---------------------------------------------------------------------------
# Facts
# ---------------------------------------------------------------------------

def active_fact(db: DB, fact_id: int) -> dict | None:
    """Follow the supersede chain to the newest *confirmed* revision of a fact."""
    f = db.one("SELECT * FROM facts WHERE id = ?", fact_id)
    if not f:
        return None
    seen = {f["id"]}
    while True:
        nxt = db.one("SELECT * FROM facts WHERE supersedes_id = ? AND status = 'confirmed' ORDER BY id DESC LIMIT 1", f["id"])
        if not nxt or nxt["id"] in seen:
            return f
        seen.add(nxt["id"])
        f = nxt


def confirmed_facts(db: DB) -> list[dict]:
    """Confirmed facts that are not superseded by a newer confirmed revision."""
    rows = db.all(
        "SELECT f.*, e.title AS exp_title, e.org AS exp_org, e.kind AS exp_kind, e.status AS exp_status "
        "FROM facts f LEFT JOIN experiences e ON e.id = f.experience_id "
        "WHERE f.status = 'confirmed' AND NOT EXISTS (SELECT 1 FROM facts g WHERE g.supersedes_id = f.id AND g.status = 'confirmed')")
    return [r for r in rows if r["experience_id"] is None or r["exp_status"] == "confirmed"]


def confirm_fact(db: DB, fact_id: int) -> None:
    db.run("UPDATE facts SET status = 'confirmed', confirmed_at = ? WHERE id = ?", now(), fact_id)


def parse_warnings(e: dict) -> list[str]:
    """Signs that an entry header was parsed wrongly (shown as a 'check parsing' badge)."""
    w = []
    title = (e.get("title") or "").strip()
    if not title:
        w.append("no title found")
    elif title[:1].islower() or title.endswith(".") or len(title) > 80:
        w.append("title looks like part of a sentence — maybe a wrapped line from the entry above")
    if e.get("kind") == "position" and not e.get("org"):
        w.append("no organization found")
    if e.get("kind") in ("position", "education") and not (e.get("start_date") or e.get("end_date")):
        w.append("no dates found")
    if re.search(r",\s*[A-Z]{2}$", title):
        w.append("title ends with what looks like a location")
    return w


def _move_structure_item(db: DB, from_exp: int, to_exp: int, extra_fact_ids: list[int]) -> None:
    m = db.one("SELECT id, structure FROM master_resumes WHERE is_current = 1 ORDER BY id DESC LIMIT 1")
    if not m:
        return
    st = jload(m["structure"], {})
    moved, target = [], None
    for sec in st.get("sections", []):
        keep = []
        for it in sec["items"]:
            if it.get("experience_id") == from_exp:
                moved.extend(it.get("fact_ids", []))
            else:
                keep.append(it)
                if it.get("experience_id") == to_exp:
                    target = it
        sec["items"] = keep
    if target is not None:
        target["fact_ids"] = target.get("fact_ids", []) + extra_fact_ids + moved
    db.run("UPDATE master_resumes SET structure = ? WHERE id = ?", jdump(st), m["id"])


def merge_into_previous(db: DB, exp_id: int) -> int:
    """Fix a wrapped line that was parsed as its own entry: append its header text to the last
    fact of the entry above, move its facts there, and remove it. Returns the target entry id."""
    visible = db.all("SELECT * FROM experiences WHERE status NOT IN ('rejected','retired') ORDER BY position, id")
    idx = next((i for i, e in enumerate(visible) if e["id"] == exp_id), None)
    if not idx:
        raise ValueError("There's no entry above this one to merge into.")
    cur, prev = visible[idx], visible[idx - 1]
    header = re.sub(r"\s*\|\s*", " ", cur["header_raw"] or "").strip()
    extra = []
    with db.tx():
        last = db.one("SELECT * FROM facts WHERE experience_id = ? AND status NOT IN ('rejected','retired') "
                      "ORDER BY position DESC, id DESC LIMIT 1", prev["id"])
        if header:
            if last:
                edit_fact(db, last["id"], last["text"].rstrip() + " " + header)
            else:
                fid = add_fact(db, header, CATEGORY_BY_SECTION.get(prev["section"], "accomplishment"), prev["id"], source="merge")
                extra.append(fid)
        base = (db.val("SELECT MAX(position) FROM facts WHERE experience_id = ?", prev["id"]) or 0) + 1
        for i, f in enumerate(db.all("SELECT id FROM facts WHERE experience_id = ? ORDER BY position, id", cur["id"])):
            db.run("UPDATE facts SET experience_id = ?, position = ? WHERE id = ?", prev["id"], base + i, f["id"])
        db.run("UPDATE experiences SET status = 'rejected' WHERE id = ?", cur["id"])
        _move_structure_item(db, cur["id"], prev["id"], extra)
    return prev["id"]


def reject_experience(db: DB, exp_id: int) -> None:
    remove_items(db, experience_ids=[exp_id])


def reject_fact(db: DB, fact_id: int) -> None:
    db.run("UPDATE facts SET status = 'rejected' WHERE id = ?", fact_id)


def edit_fact(db: DB, fact_id: int, text: str) -> None:
    """Editing a fact returns it to pending so the user re-confirms the exact wording."""
    db.run("UPDATE facts SET text = ?, status = 'pending', confirmed_at = NULL WHERE id = ?", clean(text), fact_id)


def add_fact(db: DB, text: str, category: str, experience_id: int | None = None, source: str = "user",
             supersedes_id: int | None = None, status: str = "pending", source_ref: str | None = None,
             group_label: str | None = None) -> int:
    return db.run(
        "INSERT INTO facts (experience_id, text, category, group_label, source, source_ref, supersedes_id, status, position, created_at, confirmed_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        experience_id, clean(text), category, group_label, source, source_ref, supersedes_id, status, 999, now(),
        now() if status == "confirmed" else None)


def confirm_experience(db: DB, exp_id: int) -> None:
    db.run("UPDATE experiences SET status = 'confirmed', confirmed_at = ? WHERE id = ?", now(), exp_id)


def update_experience(db: DB, exp_id: int, **fields) -> None:
    allowed = {"title", "org", "location", "start_date", "end_date"}
    sets = {k: clean(v) for k, v in fields.items() if k in allowed and v is not None}
    if not sets:
        return
    from .textutil import parse_one_date
    if "start_date" in sets:
        sets["start_ym"] = jdump(parse_one_date(sets["start_date"]) if sets["start_date"] else None)
    if "end_date" in sets:
        sets["end_ym"] = jdump(parse_one_date(sets["end_date"]) if sets["end_date"] and sets["end_date"].lower() != "present" else None)
    sql = ", ".join(f"{k} = ?" for k in sets) + ", status = 'pending', confirmed_at = NULL"
    db.run(f"UPDATE experiences SET {sql} WHERE id = ?", *sets.values(), exp_id)


def pending_counts(db: DB) -> dict:
    return {
        "facts": db.val("SELECT COUNT(*) FROM facts WHERE status = 'pending'"),
        "experiences": db.val("SELECT COUNT(*) FROM experiences WHERE status = 'pending'"),
    }


# ---------------------------------------------------------------------------
# Profile / preferences / answer bank
# ---------------------------------------------------------------------------

def get_profile(db: DB) -> dict:
    p = db.one("SELECT * FROM profile WHERE id = 1") or {}
    p["links_list"] = [l for l in (p.get("links") or "").splitlines() if l.strip()]
    return p


def save_profile(db: DB, **f) -> None:
    db.run("UPDATE profile SET full_name=?, email=?, phone=?, location=?, links=?, updated_at=? WHERE id = 1",
           clean(f.get("full_name", "")), clean(f.get("email", "")), clean(f.get("phone", "")),
           clean(f.get("location", "")), (f.get("links") or "").strip(), now())
    if "bank_hidden_links" in f:
        db.run("UPDATE profile SET bank_hidden_links = ? WHERE id = 1", (f.get("bank_hidden_links") or "").strip())


def _lines(v) -> list[str]:
    if isinstance(v, list):
        return [clean(x) for x in v if clean(x)]
    return [clean(x) for x in (v or "").replace(",", "\n").splitlines() if clean(x)]


def get_preferences(db: DB) -> dict:
    p = db.one("SELECT * FROM preferences WHERE id = 1") or {}
    from .textutil import DEFAULT_AVOID_WORDS
    return {
        "target_titles": jload(p.get("target_titles"), []),
        "seniority": jload(p.get("seniority"), []),
        "locations": jload(p.get("locations"), []),
        "remote_pref": p.get("remote_pref") or "any",
        "dealbreakers": jload(p.get("dealbreakers"), []),
        "avoid_words": jload(p.get("avoid_words"), None) or list(DEFAULT_AVOID_WORDS),
        "min_salary": p.get("min_salary"),
    }


def save_preferences(db: DB, target_titles, seniority, locations, remote_pref, dealbreakers, avoid_words=None, min_salary=None):
    db.run(
        "UPDATE preferences SET target_titles=?, seniority=?, locations=?, remote_pref=?, dealbreakers=?, avoid_words=?, "
        "min_salary=?, updated_at=? WHERE id = 1",
        jdump(_lines(target_titles)), jdump([s.lower() for s in _lines(seniority)]), jdump(_lines(locations)),
        remote_pref or "any", jdump(_lines(dealbreakers)), jdump(_lines(avoid_words)) if avoid_words is not None else None,
        int(min_salary) if str(min_salary or "").strip().isdigit() else None, now())


def answer_bank(db: DB) -> dict[str, dict]:
    rows = {r["key"]: r for r in db.all("SELECT * FROM answer_bank")}
    out = {}
    for key, q in ANSWER_BANK_KEYS:
        r = rows.get(key) or {"key": key, "question": q, "answer": "", "confirmed": 0}
        r["question"] = r.get("question") or q
        out[key] = r
    for k, r in rows.items():
        out.setdefault(k, r)
    return out


def save_answer(db: DB, key: str, answer: str, question: str | None = None) -> None:
    answer = (answer or "").strip()
    q = question or dict(ANSWER_BANK_KEYS).get(key, key)
    db.run(
        "INSERT INTO answer_bank (key, question, answer, confirmed, updated_at) VALUES (?,?,?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET answer = excluded.answer, question = excluded.question, "
        "confirmed = excluded.confirmed, updated_at = excluded.updated_at",
        key, q, answer, 1 if answer else 0, now())


def confirmed_answer(db: DB, key: str) -> str | None:
    r = db.one("SELECT answer FROM answer_bank WHERE key = ? AND confirmed = 1 AND answer != ''", key)
    return r["answer"] if r else None
