# Change log

Every change to ApplyDesk, newest first. Earlier history: `git log --first-parent main`.

## 2026-12-30

### Tailoring always uses Opus 5.6 on high effort
- The Claude Code buttons (tailor, polish, rewrite) named no model, so they used whatever Claude Code was set to, which was Sonnet. They now ask for Opus 5.6 on high effort every time, so changing Claude Code's own default no longer changes your resumes.
- `APPLYDESK_CLAUDE_CMD` still replaces the whole command, including the model. The API-key option keeps its own setting, `APPLYDESK_LLM_MODEL`.
- Checked with a real run on the fictional sample resume: 64 seconds, within the 5-minute limit.
- Tests: `tests/test_airewrite.py` checks the model and effort.

## 2026-12-21

### Password and hosting removed
- ApplyDesk is only ever used on its own computer, so the login, logout, lockout and HTTPS code are gone. So are `Dockerfile`, `.dockerignore`, `render.yaml`, `applydesk/wsgi.py` and `scripts/site.sh`.
- In their place, ApplyDesk answers only browsers on the same computer. Requests for any other address, or passed on by a tunnel or proxy, get a 403, so an old tunnel can't expose the resume or applications.
- `APPLYDESK_PASSWORD`, `APPLYDESK_HOST` and `APPLYDESK_INSECURE_COOKIE` no longer do anything.
- Tests: `tests/test_local_only.py` replaces `tests/test_login.py`.

### Six tailoring fixes
- **Fact check:** Claude Code and API runs now put your wording back when a bullet has a number, tool or product name its entry never shows, as pasted replies already did. The line-fitting pass can no longer add or hide a claim. Inflated adjectives still aren't caught.
- **Skills:** a skill stays when a bullet shows it in other words (a lock-free ring buffer shows Lock-Free Concurrency) or the posting asks for it without the hyphen ("object oriented").
- **Project stacks:** a shortened stack is accepted if every item is already in that project's stack lines.
- **Prompt:** removed examples that broke its own rules ("~70%", intern titles), told Claude about the stricter check, raised the posting limit from 14,000 to 30,000 characters with a visible cut-off note, and asks Claude to read the employer's name when it wasn't detected.
- **Posting headings:** "What We Look For", "Who we are looking for", "Minimum Qualification(s)", "Competitive edge" and similar are now read as requirements or preferences.
- **API:** longer time and token limits, and a clear error when a reply is cut off.
- Tests: `tests/test_fact_check.py`.

### Master resume (local data, not in git)
- Recorded confirmed answers in the master's notes and added one alternate bullet. Backup: `data/applydesk.backup-before-confirmed-facts.db`.
