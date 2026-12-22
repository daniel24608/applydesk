"""Optional LLM drafting via the Anthropic Messages API (only when ANTHROPIC_API_KEY is set).

Output is always a *suggestion* that the user reviews. Every suggestion is grounding-checked:
numbers and named skills/tools must already appear in the confirmed facts supplied, otherwise
the suggestion is rejected. Prompts and responses are never logged.
"""
from __future__ import annotations

import json
import logging

from .textutil import find_terms, numbers_in

log = logging.getLogger("applydesk.llm")
API_URL = "https://api.anthropic.com/v1/messages"


class LLMUnavailable(Exception):
    pass


def _call(cfg, system: str, user: str, max_tokens: int = 800, transport=None) -> str:
    if not cfg.anthropic_api_key:
        raise LLMUnavailable("No ANTHROPIC_API_KEY configured.")
    body = {"model": cfg.anthropic_model, "max_tokens": max_tokens, "system": system,
            "messages": [{"role": "user", "content": user}]}
    headers = {"x-api-key": cfg.anthropic_api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
    if transport is None:
        import requests

        def transport(url, headers, body):
            r = requests.post(url, headers=headers, data=json.dumps(body), timeout=(10, 540))
            if r.status_code >= 400:
                raise LLMUnavailable(f"LLM API returned HTTP {r.status_code}.")
            return r.json()
    try:
        data = transport(API_URL, headers, body)
    except LLMUnavailable:
        raise
    except Exception as e:
        raise LLMUnavailable(f"LLM request failed ({e.__class__.__name__}).")
    if data.get("stop_reason") not in (None, "end_turn", "stop_sequence"):
        raise LLMUnavailable(f"Claude stopped early ({data['stop_reason']}); nothing was saved. Try again.")
    parts = [c.get("text", "") for c in data.get("content", []) if c.get("type") == "text"]
    return "".join(parts).strip()


def grounding_problems(text: str, fact_texts: list[str]) -> list[str]:
    have_nums, have_terms = set(), set()
    for f in fact_texts:
        have_nums |= numbers_in(f)
        have_terms |= set(find_terms(f, strict=False))
    probs = []
    extra_nums = sorted(numbers_in(text) - have_nums)
    if extra_nums:
        probs.append("introduces numbers not in your facts: " + ", ".join(extra_nums))
    extra_terms = sorted(set(find_terms(text, strict=True)) - have_terms)
    if extra_terms:
        probs.append("introduces skills/tools not in your facts: " + ", ".join(extra_terms))
    return probs


SYSTEM_BULLET = (
    "You rewrite one resume bullet. Use ONLY the facts provided; do not add numbers, tools, outcomes, team sizes, "
    "or responsibilities that are not stated. Start with a precise past-tense action verb describing what the person "
    "personally did. Keep it under 30 words. Use the employer's terminology only where it is an exact synonym of the "
    "candidate's wording. Return only the bullet text."
)


def suggest_bullet(cfg, bullet: str, fact_texts: list[str], requirements: list[str], transport=None) -> dict:
    user = ("FACTS (verified):\n- " + "\n- ".join(fact_texts) + "\n\nCURRENT BULLET:\n" + bullet +
            "\n\nROLE REQUIREMENTS (for emphasis only, do not claim them unless the facts support it):\n- " + "\n- ".join(requirements[:8]))
    out = _call(cfg, SYSTEM_BULLET, user, 200, transport).strip().lstrip("•-* ").strip()
    probs = grounding_problems(out, fact_texts)
    return {"suggestion": out, "ok": not probs, "problems": probs}


SYSTEM_LETTER = (
    "You draft a concise cover letter (under 250 words) using ONLY the verified facts provided. Do not invent "
    "motivations, numbers, tools, or achievements. Where the candidate's personal motivation is needed, insert the "
    "placeholder [[ADD: why this role/company interests you]] for them to write. Plain text, no markdown."
)


def draft_letter(cfg, company: str, title: str, name: str, fact_texts: list[str], requirements: list[str], transport=None) -> dict:
    user = (f"ROLE: {title} at {company}\nCANDIDATE NAME: {name}\n\nVERIFIED FACTS:\n- " + "\n- ".join(fact_texts) +
            "\n\nKEY REQUIREMENTS:\n- " + "\n- ".join(requirements[:8]))
    out = _call(cfg, SYSTEM_LETTER, user, 900, transport)
    probs = grounding_problems(out, fact_texts + [company, title, name] + requirements)
    return {"text": out, "ok": not probs, "problems": probs}
