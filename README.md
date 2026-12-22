# ApplyDesk

ApplyDesk is a local-first job application assistant. It automates the slow parts of applying for jobs: parsing your resume into facts, reading job postings, assessing fit, tailoring your resume, drafting answers, building the packet and tracking each application. **You** make every decision that matters. Nothing is submitted, and no email is sent, without your explicit approval of the exact packet. Any later change clears that approval.

It runs on your machine with a web interface at `http://127.0.0.1:5055` and stores everything in a local SQLite database.

---

## Quick start

Requires Python 3.10+.

```bash
cd applydesk
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python run.py                                           # → http://127.0.0.1:5055
```

**Try it with fictional data first:**

```bash
python scripts/seed_demo.py                             # creates ./demo-data with a made-up person and two made-up jobs
APPLYDESK_DATA_DIR=./demo-data python run.py            # Windows: set APPLYDESK_DATA_DIR=demo-data && python run.py
```

Then open **Profile** and confirm the parsed facts. Open **Jobs → Senior Data Analyst → Start application** to walk through the review screen.

**Run the verification suite:**

```bash
python -m pytest -q          # all fictional data, no network (LaTeX tests skip without a TeX engine)
```

Optional integrations are configured by copying `.env.example` to `.env`, which is git-ignored.

---

## The workflow

### 1. Profile and preferences
- **Upload your master resume** (.tex recommended; also DOCX, PDF, TXT or MD). The original file is stored untouched as the source of truth. Tailored versions are saved separately, per application.
- Every experience entry, bullet, skill and summary parsed from it arrives as **pending**. You review, edit and **confirm** them on the Profile page. Only confirmed facts are ever used.
- **Uploading a newer resume replaces the previous one** (default):
  - Entries and facts that aren't in the new file are removed from your profile and no longer count toward fit. One click restores them.
  - Anything that appears in both versions keeps its confirmed status.
  - If an entry's dates or location changed, it's updated and goes back to pending.
  - Facts you added by hand stay if their entry is still there, unless you tick "Also remove facts I added by hand".
  - Choose **Add** instead to keep everything.
- **Bulk controls** on the Profile page: tick items, then *Confirm selected* or *Remove selected*. Selecting an entry selects its facts. You can also *Remove all pending* or *Clear entire profile*, which keeps your contact details, preferences and saved answers.
- Add facts that aren't in your resume: metrics, scope, responsibilities, projects, skills. They also start as pending.
- **Screening answers:** save reusable answers for work authorization, sponsorship, salary, availability, relocation, voluntary self-identification and similar questions. If you leave one blank, that question stays unresolved in every application.
- **Preferences:** target titles, seniority, locations, work arrangement, minimum salary, deal-breakers, and words to avoid in your resume.

### 2. Jobs: import, deduplicate, screen, rank
- **Paste** a description, **fetch a link**, or add **public job-board feeds** (Greenhouse, Lever, Ashby). If a page can't be read, you're asked to paste the text, with the URL kept.
- The original posting URL is stored. Listings are **deduplicated** by canonical URL (tracking parameters stripped) and by description content. Same-company/title/location near-duplicates are flagged.
- Each posting is analyzed into **essential** and **preferred** qualifications, **eligibility and location requirements** (work authorization, sponsorship, on-site days, clearance, travel and so on), responsibilities and the employer's terminology.
- The **job-fit assessment** ranks jobs using your confirmed facts and preferences. It shows the strongest matches with linked evidence, material gaps, and unresolved questions. Deal-breakers rank a job last. This assessment is kept **separate from the ATS check**.

### 3. Tailored resume from a LaTeX master (recommended)

Upload your master as a **.tex** file written with Jake's resume template macros (`\resumeSubheading`, `\resumeProjectHeading`, `\resumeItem`). Each application then gets a **one-page resume in your own template**, previewed on the review screen as the exact PDF that will be attached.

**What ApplyDesk reads from your master**
- Every entry and primary bullet.
- Alternate wordings kept as comments inside an entry: `% \resumeItem{...}`, or a labelled block such as `% SWE variant:` followed by indented `%   ...` lines.
- Heading and stack variants (`% Title variants:`, `% Other titles used: A; B`, `% Other stack used: ...`).
- Notes: any other comment, plus the comment block at the top of the file (your tailoring guide).
- **Blocked material.** Commented lines under a comment containing *RETIRED*, *don't use*, *not measured* or *target numbers* are never offered, and numbers that appear only there are refused.

These entries and wordings are confirmed on import, because you wrote the file as your source of truth.

**Tailor with Claude** (Claude Code on this computer, an API key, or copy-paste into Cowork/claude.ai). Claude gets the full posting, your master and your notes, plus the rubric:
- relevance-first selection;
- the posting's exact terminology where your master supports it;
- action verb + what you did + measurable result (XYZ form);
- bullets that fill exactly one or two lines;
- varied opening verbs;
- no filler or first person.

It returns a plan with each bullet's sources and a page-wide rank. Code then checks every bullet against the master wording it cites. A bullet is refused and reverts to your wording if it:
- adds a tool, product name or number that appears nowhere in that entry, counting its alternate wordings (accurate mirroring is allowed: a FastAPI service is a REST API, a pipeline is a data pipeline);
- changes a figure your master states (70% → 85%), or uses a number from a RETIRED / don't-use comment;
- claims leadership the sources don't state;
- drops team attribution;
- uses an avoid-listed word.

This is the same for a pasted reply, Claude Code and the API. The line-fitting pass afterwards may only reword: a line that adds a claim is dropped. Inflated adjectives ("enterprise-scale") are not caught, so read the page before you send it.

**Build and download from a pasted reply.** Paste the complete reply from Claude and click **Build and download resume**. ApplyDesk restores your wording for refused bullets, then prioritizes examples of required skills while fitting the page. It checks the rendered attachment in the selected PDF or DOCX format and offers those same checked bytes for download. The result shows missing terms, qualifications to verify, and the result from a benchmark when one is configured. If the LaTeX output cannot be verified, ApplyDesk checks a plain-layout PDF instead. A local extraction check leaves employer ATS results unverified.

**Job titles.** Organizations and dates never change. A job title changes only to a heading variant your master lists. Claude may suggest a better-matching title (e.g. "Software Engineer" for a SWE posting), and it's applied only if you click **Use this title**. The header stays exactly as your template has it: no headline or summary line is added under your name. The one exception: links you list under **Leave these links off bank and finance applications** in Profile are dropped from the header for jobs at banks and finance firms (or postings clearly about banking). The resume card says why, and **Include it anyway** puts the link back for that application. Skills and coursework can only be reordered or trimmed from the master. A project title can be reworded if it keeps the project's name.

**ATS & recruiter checklist.** Each version is scored against these rules:
- one page, filled;
- the ATS reads every line in order (the plain text it extracts is shown);
- standard headings, and contact details with location;
- the posting's exact title on the page;
- required skills you have are on the page, and the top posting skills appear 2–3 times (everyday tools like Git and Linux only need to be in Skills);
- acronyms written both ways (an Amazon Web Services (AWS) skill is expanded automatically);
- bullets with numbers and strong, varied verbs;
- 2–3 bullets per entry (4 for the top role);
- clean line endings;
- short coursework;
- every claim traced to your master;
- the upload file name.

Downloads are named `First_Last_Role_Year.pdf`, and the PDF's title, subject and keywords metadata name the role.

**Fitting.** The resume is compiled with **your preamble** (pdflatex, tectonic, xelatex or lualatex; set `APPLYDESK_LATEX_CMD` to choose). The lowest-ranked bullets are left out until it fits the page target (`APPLYDESK_PAGE_TARGET`, default 1). A project left with a single bullet is dropped rather than shown thin.

**Polish.** The compiled PDF is measured. A project heading that runs past the margin is shortened. Bullets that end mid-line (leaving white space) or run to three lines get one more Claude pass that rewrites only those bullets, under the same checks. The review screen shows:
- pages and how full the page is;
- keyword coverage: terms used, terms your master supports but the resume doesn't use, and terms you can't claim (never added);
- Claude's angle and notes, and every refused suggestion.

Download the PDF or the `.tex`. The `.tex` compiles the same in Overleaf. **Rebuild without AI** picks your master's own bullets by keyword relevance. Without a LaTeX engine, the preview approximates your template and says so.

### 3b. Tailored resume from DOCX/PDF/TXT (rubric applied to every application)
| Criterion | What ApplyDesk does |
|---|---|
| ATS match | Orders evidence for required qualifications first. Uses the employer's word only when it's a true synonym (Postgres → PostgreSQL, or equivalences you confirm). Standard headings, single-column text layout. Runs a benchmark if one is connected and re-tests after accurate revisions. Otherwise shows a manual assessment marked **Unverified**. |
| Action and impact | Meaning-preserving rewrites only (e.g. "Responsible for managing X" → "Managed X"). Flags weak openers ("Helped…") and bullets with no number or scope, and asks you a **focused question** instead of inventing one. |
| Concision | Removes filler ("successfully", "in order to", "utilized"). Flags avoid-listed words, clichés, excess length and repeated opening verbs. Keeps technical terms. |
| Responsibility | Keeps and promotes bullets that show leading, owning, mentoring or coordinating. **Official titles are never changed.** |
| Competencies | Tags evidence for analytical thinking, communication, leadership, teamwork and initiative, and reports gaps for your review. |
| Presentation | Keeps your essential sections. Uses consistent margins, spacing, bullets, headings and dates, verifies that exported PDF/DOCX text **extracts in reading order**, and **fits the page count of your master resume** (see below). |

Every bullet, skill and summary **links to the confirmed fact** it came from, and you can hover to see the fact. Facts that aren't confirmed are left out and listed. If you edit a bullet and add a number that isn't in the linked fact, it's flagged, and you can save the edit as a new fact to confirm.

**Page length.** The tailored PDF is fitted to one page by default (`APPLYDESK_PAGE_TARGET`). Set it to `master` to use your master's page count instead (read from the PDF, or from Word's saved page count for a DOCX; 2 pages if it can't be read). Fitting never rewrites anything. It only leaves content out, in this order:

1. Bullets with no overlap with the posting's requirements, project and activity bullets before work experience.
2. If that isn't enough, a compact layout (0.6 in sides, 0.55 in top/bottom, tighter spacing). Body text stays 10.5 pt and margins never go below 0.5 in.
3. Then the least relevant remaining bullets. A project or activity entry is left out entirely only once it's down to one bullet.

Education is never cut, each job keeps at least one bullet, and every section keeps at least one entry. Each cut is listed under *Changes*. Re-check a bullet, or *include entry*, to restore it; anything you re-check is never cut by a later fit. *Fit to page limit* (with an optional page number) saves your edits and fits again from scratch. If the target can't be met within these rules, the review screen says so and nothing more is forced.

When you answer a focused question, your answer becomes a **pending revised fact**. You edit the wording until it's exactly true and confirm it. Only then is it applied to the resume.

**AI rewrites (uses your Claude subscription, no API credits).** On the review screen, *AI rewrites* asks Claude to rewrite your included experience, project and activity bullets: precise verbs that match what you did, outcome or verified scope first, less repetition, and bullets that make the same point combined. Two ways to reach Claude:

- **Claude Code on this computer.** If Claude Code is installed and logged in with your Claude account, click *Rewrite with Claude Code*. ApplyDesk runs `claude -p --output-format json` in an empty temporary folder and sends the prompt on stdin. It counts against your plan's usage limits. Change the command with `APPLYDESK_CLAUDE_CMD` and the time limit with `APPLYDESK_CLAUDE_TIMEOUT` (seconds, default 300).
- **Copy-paste.** Copy the prompt into a Cowork or claude.ai chat, then paste Claude's whole reply back and click *Check reply*.

Claude only sees each bullet's confirmed facts (never pending ones), the posting's requirements and your avoid words. Every suggestion is then checked in code. It can't be accepted if it adds numbers, tools or skills not in the linked facts, uses leadership wording (led, managed, mentored...) the facts don't state, drops team attribution, uses avoid-listed words, or combines bullets from different entries. Suggestions that pass are pre-selected; you accept them, which creates a new resume version and clears any approval. Your profile facts never change. Any follow-up question Claude asks becomes a focused question on the review screen. Resume text sent to Claude goes through your own Claude account; ApplyDesk doesn't log it.

### 4. Review screen and packet
For each application, one screen shows:
- the original posting
- the fit rationale
- the editable resume with fact links
- the changes from the master resume
- questions for you
- ATS status
- a rubric summary
- the cover letter
- screening answers
- the destination
- a checklist of incomplete fields
- submission and tracking

- **Cover letters** are generated when you ask for one or when the posting requires one. They're drafted only from confirmed facts, with `[[ADD: …]]` placeholders for things only you can say. Approval is blocked until the placeholders are filled.
- **Screening answers** come from your profile and saved answers. Work authorization, salary, availability and anything not in your profile stay **pending**. **Legal attestations are never pre-filled.**
- **Export** a copy-ready packet (.zip): the resume and optional cover letter (PDF or DOCX), screening answers, plain-text resume, original posting and a manifest. Before approval, the zip is labeled DRAFT.

### 5. Approval, submission, tracking
- **Approval** shows the company, role, destination, **exact attachments** (with size and SHA-256) and **every final response**. You tick a confirmation and approve. The approval stores a hash of all of it.
- **If anything changes, approval is cleared.** That includes a word in a bullet, an answer, the cover letter, the attachment format, the destination, or even a direct database edit, because the hash is re-checked at submit time. Approving from a stale page is refused.
- **Submitting:**
  - *Manual (default):* ApplyDesk opens the official application. You complete the employer's normal flow, including logins, verification challenges and attestations, using the copy-ready packet. Then you confirm receipt in ApplyDesk.
  - *Email (if SMTP is configured):* sends the approved packet. Your mail server accepting the email isn't treated as the employer receiving it, so you still confirm receipt.
  - *Sandbox (testing only):* a local fake employer that can confirm, time out or reject.
- An application is marked **submitted only** when an integration confirms receipt or you confirm it manually.
- **Timeouts and unclear outcomes** become `unknown`. ApplyDesk refuses any retry until you verify the outcome, either with an integration status check or by marking it received or not received. Retries reuse the same idempotency key. Attempts left in flight by a crash become `unknown` automatically.
- **Duplicates are prevented:** one application per job, no new attempt while one is pending or unclear, and no submission to a posting that's already been submitted under another job record.
- **Tracking:** after submission, update the status (interviewing, offer, rejected, withdrawn, closed) and add notes, follow-ups with due dates, interviews and decisions. Due follow-ups appear on the dashboard.
- **Messages to employers** (such as follow-ups) need approval of the exact recipient, subject and body. Edits clear that approval.

---

## What works where

| Step | Status | Notes |
|---|---|---|
| Resume import, fact review, preferences, saved answers | **Local** | Offline |
| Paste a job description, analysis, fit ranking | **Local** | Offline |
| Tailoring, rubric, focused questions, manual ATS assessment | **Local** | Offline |
| Cover letter, screening answers, PDF/DOCX/zip export, extraction checks | **Local** | Offline |
| Approval, submission state machine, tracking | **Local** | Offline |
| Import from a job link | **Connected** (public web) | Uses schema.org `JobPosting` data or page text. Pages behind a login or built with JavaScript fall back to manual paste. |
| Greenhouse / Lever / Ashby feeds | **Connected** (public APIs, no credentials) | Add a company's board token. Postings are filtered by your target titles. |
| ATS benchmark | **Connected when configured** | See the protocol below. Without one, ATS status is **Unverified**. |
| AI rewrites via Claude Code | **Connected when Claude Code is installed** | Uses your Claude subscription. Copy-paste through Cowork or claude.ai works without it. |
| LLM drafting (Anthropic API) | **Connected when configured** | Optional bullet-wording and cover-letter suggestions. Each one is grounding-checked: if it adds numbers or skills that aren't in your facts, it's discarded. |
| Email (SMTP) | **Connected when configured** | Sends approved follow-ups and email applications. You confirm receipt. |
| Employer portals (Workday, Greenhouse apply forms, etc.) | **Manual completion** | ApplyDesk opens the official application, and you complete it there. No form automation, no CAPTCHA handling, no attestations on your behalf. |

> These connected steps were verified with recorded fixtures and stubs, not live sites, because the build environment has no network access. Run a link import and one feed on your machine to confirm they work for the boards you use.

---

## ATS benchmark protocol

Set `APPLYDESK_BENCHMARK_CMD` to any command that:
- reads JSON from stdin: `{"resume_text", "job_description", "job_title", "company", "resume_file", "sections"}`
- writes JSON to stdout: `{"score": 82, "threshold": 75, "passed": true, "flags": [{"code": "missing_keyword", "keyword": "dbt", "message": "…"}]}`

ApplyDesk records the actual score, threshold and remaining flags. When the benchmark flags something, ApplyDesk applies only revisions that stay accurate, then re-tests, up to `APPLYDESK_BENCHMARK_MAX_ITER` times. Accurate revisions are:
- using the employer's word for a synonym you already use
- adding a skill you've confirmed
- normalizing headings

A keyword with no confirmed evidence is **never added**. It stays as a remaining flag. If the command is missing, fails or times out, the result falls back to the manual assessment, marked **Unverified**.

`tools/example_benchmark.py` is a **test stub** that speaks the protocol. It is not a real ATS.

---

## Hosting (one person, from any device)

ApplyDesk is built to run on your own computer with no login. To open it from other devices you can host it, with one password in front of every page.

**What the hosted copy needs**
- `APPLYDESK_PASSWORD`: the server entry point (`applydesk.wsgi`) refuses to start without it. Five wrong tries lock the login for five minutes.
- A **persistent disk mounted at `/data`**. The database, your master resume and generated PDFs live there. Without one, every deploy erases them.
- `ANTHROPIC_API_KEY` for **Tailor with API key**. "Tailor with Claude Code" uses the Claude login on your own computer and is not available on a server; copy-paste still works.
- HTTPS, which Render and Railway provide. The login cookie is only sent over HTTPS.

The `Dockerfile` installs Python, pdflatex with the packages Jake's template uses, and gunicorn.

**Render**: New → Blueprint → choose this repository. `render.yaml` sets up the service, a 1 GB disk at `/data` and the health check, and asks for the two secret values.

**Railway**: New project → Deploy from GitHub repo (it builds the `Dockerfile`), add a volume mounted at `/data`, and set the same two variables.

A new hosted copy starts empty: log in and upload your master resume on the Master resume page. Your applications on your own computer stay there.

**Free alternative: your own computer behind a Cloudflare Tunnel.** ApplyDesk keeps running on your machine, so your data stays there and "Tailor with Claude Code" keeps using your Claude login. Put a domain on Cloudflare (free plan), then `cloudflared tunnel login`, `cloudflared tunnel create applydesk`, point the tunnel's ingress at `http://127.0.0.1:5055` in `~/.cloudflared/config.yml`, and `cloudflared tunnel route dns applydesk your.domain`. Set `APPLYDESK_PASSWORD` in `.env` and start both with `sh scripts/site.sh` (Ctrl-C stops both). The site is up only while that computer is awake. Without a password, ApplyDesk answers 503 to anything that arrives through a tunnel or proxy.

**Not built for several people.** There are no accounts: everyone who has the password sees the same resume and applications.

## Privacy and security
- Data stays in `./data` (or `APPLYDESK_DATA_DIR`). The server binds to `127.0.0.1` only.
- Credentials come from environment variables or `.env`. They're never stored in the database. `.env`, `data/` and `demo-data/` are in `.gitignore`.
- Logs record IDs, event types and error locations only. A test checks that resume text, names and answers never reach the logs, and a logging filter strips query strings and truncates long messages.
- POST forms are CSRF-protected, and the session cookie is `SameSite=Strict`.

## Limitations
- Resume and posting parsing is heuristic. That's why every parsed fact needs your confirmation and job details are editable.
  - PDFs are read by position. Right-aligned dates and locations become their own fields, and wrapped bullet or coursework lines are rejoined. DOCX tab stops and pasted text with wide gaps are handled the same way.
  - Entries that still look wrong get a **check parsing** badge.
  - **Merge into entry above** repairs a wrapped line that was split off as its own entry.
  - Two-column PDFs get a warning. Upload a single-column version if you can.
  - If a PDF won't import, ApplyDesk says whether the file has no text (scanned) or the PDF libraries failed, and it never changes your profile. Run `python scripts/diagnose_pdf.py your_resume.pdf` to see your Python and library versions and what each PDF reader extracts.
- Fit scores and the manual ATS estimate are heuristics to help you prioritize. They aren't predictions of hiring outcomes.
- For DOCX/PDF/TXT masters, page fitting measures ApplyDesk's own sans-serif export, not your master's font. For a LaTeX master it measures the PDF compiled from your own template, so what you see is what gets attached. The DOCX export always uses ApplyDesk's plain layout.
- LaTeX masters must use Jake's resume template macros. Other templates are refused with a message; upload a PDF of them instead.
- There's no automated form filling on employer portals. That's deliberate: you stay in the employer's normal flow.

## Project layout
```
applydesk/
  profile.py        master resume import, facts, answers, preferences
  resume_parser.py  DOCX/PDF/TXT → sections, entries, bullets
  texresume.py      LaTeX master: parse (alternates, variants, notes, retired), render in your template, compile, measure
  textailor.py      AI tailoring of a LaTeX master: prompt, fact checks, one-page fit, polish, keyword coverage
  jd.py, jobs.py    posting analysis, import (paste/URL/feeds), dedupe
  fit.py            fit assessment (separate from ATS)
  rubric.py, tailor.py  rubric checks, tailoring, fact links, questions
  pagefit.py        fit the tailored resume to the master's page count (cuts only, undoable)
  airewrite.py      AI bullet rewrites via Claude Code or copy-paste, checked against confirmed facts
  ats.py            manual assessment + benchmark integration
  drafting.py, llm.py   screening answers, cover letters, optional LLM
  render.py         PDF/DOCX/TXT export, extraction and presentation checks
  packet.py         packet manifest, checklist, approvals (hash), export
  submit.py         submission state machine, adapters, outbound messages
  workflow.py       operations that invalidate approval on change
  web.py, templates/, static/   the web interface
tests/              end-to-end verification with fictional data
scripts/            sample data and demo seeding
tools/              example benchmark (test stub)
```
