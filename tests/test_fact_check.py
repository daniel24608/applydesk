"""Every route puts the master's wording back for a claim its entry doesn't show; skills and stacks the page proves
are kept; common requirement headings are read; a cut-off API reply says so. All data is fictional."""
from __future__ import annotations

import json
import types

import pytest

from applydesk import llm
from applydesk import textailor as TX
from applydesk.jd import parse_jd

from test_latex import ai_reply, entry, model


def plan_with(text, title="Example Logistics", stack=None):
    """A validated and fact-checked plan whose first bullet for one entry is `text`."""
    m = model()
    raw = json.loads(ai_reply())
    e = entry(m, title)
    row = next(r for r in raw["entries"] if r["id"] == e["id"])
    row["bullets"] = [{"sources": [e["bullets"][0]["id"]], "text": text, "rank": 1}]
    if stack:
        row["stack"] = stack
    plan = TX.validate_plan(m, raw, [])
    TX.revert_unsupported(plan, m)
    return next(p for p in plan["entries"] if p["id"] == e["id"]), plan, e


@pytest.mark.parametrize("claim", [
    "Built a Python ledger service used by 45 finance staff",
    "Built a Python ledger service with a FAISS index",
    "Built a Python ledger service with IAM and Lambda",
    "Built a Python ledger service with Flask",  # a real tool, but from another entry
])
def test_a_claim_the_entry_never_shows_reverts_to_the_master(claim):
    got, plan, e = plan_with(claim)
    assert got["bullets"][0]["text"] == e["bullets"][0]["text"]
    assert any(r["text"] == claim and r.get("reverted_to") for r in plan["rejected"]) and not plan["flagged"]


def test_an_honest_rewrite_is_kept():
    text = "Reconciled 2,000+ shipments per week with a Python service on PostgreSQL, cutting the time by 40%"
    got, plan, _ = plan_with(text)
    assert got["bullets"][0]["text"] == text and not [r for r in plan["rejected"] if r["text"] == text]


@pytest.mark.parametrize("source", ["claude_code", "api"])
def test_automatic_routes_revert_like_a_pasted_reply(monkeypatch, source):
    m, saved = model(), {}
    raw = json.loads(ai_reply())
    raw["entries"][1]["bullets"][0]["text"] = "Built a ledger service used by 45 finance staff"
    monkeypatch.setattr(TX, "build_version", lambda db, cfg, app_id, plan, **k: saved.update(plan=plan) or 1)
    monkeypatch.setattr(TX, "master_tex", lambda master: m)
    monkeypatch.setattr(TX, "build_prompt", lambda *a, **k: "prompt", raising=False)
    monkeypatch.setattr("applydesk.profile.current_master", lambda db: {})
    monkeypatch.setattr("applydesk.profile.get_preferences", lambda db: {"avoid_words": []})
    db = types.SimpleNamespace(one=lambda *a, **k: {"title": "Engineer"})
    TX.tailor_with(db, types.SimpleNamespace(page_target=1), 1, lambda prompt: json.dumps(raw), source)
    texts = [b["text"] for p in saved["plan"]["entries"] for b in p["bullets"]]
    assert texts and not any("45" in t for t in texts)


def test_a_trimmed_stack_is_accepted_but_adds_no_tool():
    text = "Replaced a mutex queue with a lock-free ring buffer"
    got, _, _ = plan_with(text, "Queue Simulator", "GoogleTest, C++17")
    assert got["heading"]["stack"] == "GoogleTest, C++17"
    e = entry(model(), "Queue Simulator")
    assert TX.trimmed_stack("C++17, Rust", e) is None and TX.trimmed_stack("", e) is None


def test_polish_cannot_add_or_launder_a_claim(monkeypatch):
    m = model()
    e = entry(m, "Example Logistics")
    b = {"text": "Built a ledger service used by 45 staff", "sources": [e["bullets"][0]["id"]], "include": True, "notes": [],
         "fact_ids": []}
    section = {"kind": "experience", "entries": [{"title": e["title"], "tex": {"id": e["id"]}, "bullets": [b]}]}
    content = {"sections": [section]}
    monkeypatch.setattr(TX, "_flagged", lambda c: [("k1", c["sections"][0], c["sections"][0]["entries"][0],
                                                    c["sections"][0]["entries"][0]["bullets"][0])])

    def polish(text):
        return TX.apply_polish(content, m, json.dumps({"bullets": [{"key": "k1", "text": text}]}), [])[1]
    assert polish("Built a Python ledger service that 45 staff used") == []  # the invented 45 is not its own source
    assert polish("Built a Python ledger service with PostgreSQL and Kubernetes") == []
    assert len(polish("Built a Python ledger service on PostgreSQL")) == 1


def skills_page(bullet, *names):
    return {"contact": {}, "sections": [
        {"heading": "Projects", "kind": "projects", "entries": [
            {"title": "Order Book", "stack": "C++17", "include": True, "bullets": [{"text": bullet, "include": True}]}]},
        {"heading": "Technical Skills", "kind": "skills", "skills": [
            {"label": "Systems", "items": [{"text": n, "fact_ids": []} for n in names]}]}]}


def test_skills_a_bullet_proves_in_other_words_are_kept():
    page = skills_page("Replaced a mutex with a lock-free ring buffer", "Lock-Free Concurrency", "ThreadSanitizer")
    assert TX.unbacked_skills(page, {"terms": {}}) == ["ThreadSanitizer"]
    asks = {"terms": {}, "essential": [{"text": "Fluency in an object oriented programming language"}]}
    page = skills_page("Built an order book", "Object-Oriented Design", "ThreadSanitizer")
    assert TX.unbacked_skills(page, asks) == ["ThreadSanitizer"]


@pytest.mark.parametrize("heading,key", [
    ("What We Look For", "essential_terms"), ("Who we are looking for", "essential_terms"),
    ("Minimum Qualification(s)", "essential_terms"), ("What it takes for you to be successful:", "essential_terms"),
    ("Is this you? You should possess the following qualifications:", "essential_terms"),
    ("What can give you a competitive edge", "preferred_terms"),
])
def test_common_requirement_headings_are_read(heading, key):
    jd = f"Backend Engineer\n\nWhat you'll do\n- Build services in Java\n\n{heading}\n- Experience with Docker and SQL\n"
    parsed = parse_jd(jd)
    assert {"docker", "sql"} <= {t.casefold() for t in parsed[key]}


def test_prompt_marks_a_cut_posting_and_an_undetected_employer():
    m = model()
    short = TX.build_prompt_text(m, {"title": "Engineer", "company": "Unknown company", "description": "x" * 20000}, {}, [])
    assert "employer not detected" in short and "Unknown company" not in short and "x" * 20000 in short
    assert "rest was cut for length" not in short
    long = TX.build_prompt_text(m, {"title": "Engineer", "company": "Northwind", "description": "x" * 40000}, {}, [])
    assert "Engineer at Northwind" in long and "rest was cut for length" in long
    assert "~70%** of" not in TX.RULES and "Engineer Intern" not in TX.RULES


def test_a_cut_off_api_reply_says_so():
    cfg = types.SimpleNamespace(anthropic_api_key="test", anthropic_model="test-model")

    def reply(stop):
        return lambda url, headers, body: {"stop_reason": stop, "content": [{"type": "text", "text": "{}"}]}
    assert llm._call(cfg, "s", "u", transport=reply("end_turn")) == "{}"
    with pytest.raises(llm.LLMUnavailable, match="stopped early .max_tokens."):
        llm._call(cfg, "s", "u", transport=reply("max_tokens"))
