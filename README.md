# LocalJobAgent 🚀

**An AI-Powered Autonomous Job Search, Scoring & Application Agent — Runs Fully Locally**

All LLM inference via [Ollama](https://ollama.com). No data leaves your machine. Ever.

---

## What It Does

```
┌─────────────────────────────────────────────────────┐
│                    Agent Loop                        │
│                                                     │
│  1. parse_vault()          → structured profile JSON│
│  2. discover_jobs()        → raw JDs from platforms │
│  3. deduplicate()          → hash JD text, skip dups│
│  4. embed_filter()         → nomic cosine similarity│
│  5. llm_score()            → 0-100 + reasoning JSON │
│  6. fetch_salary()         → Glassdoor estimate     │
│  7. surface_for_review()   → dashboard + notify     │
│  8. [USER APPROVES/SKIPS]                           │
│  9. tailor_resume()        → JD-specific PDF + docx │
│ 10. generate_cover_letter()→ if required by JD      │
│ 11. auto_apply()           → Playwright form fill   │
│ 12. log_outcome()          → SQLite + dashboard     │
│                                                     │
│  Runs on schedule (configurable, default: daily 9am)│
└─────────────────────────────────────────────────────┘
```

**Key features:**
- 🔍 Scrapes LinkedIn, Naukri, Indeed, and Wellfound
- 🧠 Two-stage matching: fast embedding filter → deep LLM scoring
- 💰 Salary estimates via Glassdoor + JD extraction + fallback table
- 📄 Auto-generates tailored resumes (PDF + DOCX) per job
- ✉️ Cover letters when required
- 🤖 Auto-applies via Playwright (with human-in-the-loop for unknowns)
- 📊 Beautiful web dashboard + terminal TUI for approvals
- 📈 Skill gap tracking with weekly reports
- 🔒 All local — no cloud APIs, no data leaves your machine

---

## Quick Start

### 1. Install Ollama & Pull Models

```bash
# Install Ollama (macOS/Linux)
curl -fsSL https://ollama.com/install.sh | sh

# Pull required models
ollama pull mistral          # For scoring, parsing, tailoring
ollama pull nomic-embed-text # For embedding similarity
```

### 2. Clone & Set Up

```bash
git clone <repo-url>
cd localJobAgent

# Create virtual environment
python3 -m venv .venv
source .venv/bin/activate

# Install dependencies
pip install -r requirements.txt
playwright install chromium
```

### 3. Prepare Your Resume Vault

```bash
# Copy the template
cp vault/resume_vault_template.docx vault/resume_vault.docx
```

Open `vault/resume_vault.docx` and fill it in. The vault is your **single source of truth** — it's a superset of all your experience, not a traditional resume. The AI selects what's relevant per job.

**Vault Structure:**
```
=== PERSONAL INFO ===
Name, Email, Phone, LinkedIn, GitHub, Location, Target Roles

=== ROLE-TYPE NOTES ===
[For Backend Roles]
Emphasise: distributed systems, API design...
De-emphasise: frontend, UI/UX...

=== WORK EXPERIENCE ===
[Job N]
Title, Company, Duration, Bullets (impact-quantified), Tags

=== PROJECTS ===
[Project N]
Name, Stack, Highlights, Tags

=== SKILLS ===
Languages (Proficient/Comfortable/Familiar), Frameworks, Tools, Concepts

=== EDUCATION ===
Degree, Institution, Year, GPA

=== CERTIFICATIONS ===

=== SCREENING QUESTION ANSWERS ===
Common Q&A pairs for application forms
```

### 4. Configure

```bash
cp config.example.yaml config.yaml
# Edit config.yaml with your preferences
```

Key settings to customize:
- `search.keywords` — Job titles to search for
- `search.location` — Your target location
- `search.platforms` — Enable/disable platforms
- `scoring.llm_score_threshold` — Minimum score to surface jobs (default: 70)
- `schedule.time` — When to run daily discovery

### 5. Run

```bash
# Full agent: scheduler + web dashboard
python main.py

# Run discovery immediately
python main.py --run-now

# Dry run (fill forms but never submit)
python main.py --dry-run

# Use a different profile
python main.py --profile lead_manager

# Just the approval TUI
python main.py --tui-only
```

---

## Dashboard

### Web Dashboard (http://localhost:8000)

| Route | Description |
|-------|-------------|
| `/` | Overview stats: jobs found, applied, pending, response rate |
| `/jobs` | All jobs with filters (platform, score, status) |
| `/jobs/{id}` | Full job detail with score breakdown, approve/skip |
| `/applications` | Track all applied jobs with status updates |
| `/skill-gaps` | See your most common skill gaps across JDs |
| `/resumes/{job_id}` | Download tailored resume PDF |

### Terminal TUI

Quick approval interface right in your terminal:
- Arrow keys to navigate
- `Enter` to view details
- `A` to approve, `S` to skip, `B` to bookmark
- `R` to refresh, `Q` to quit

---

## Configuration Reference

See `config.example.yaml` for the full schema. Key sections:

### Ollama
```yaml
ollama:
  base_url: "http://localhost:11434"
  model: "mistral"               # or "llama3"
  embedding_model: "nomic-embed-text"
```

### Scoring Thresholds
```yaml
scoring:
  embedding_similarity_threshold: 0.45  # Stage 1 filter
  llm_score_threshold: 70               # Only surface jobs ≥ this
```

### Application Safety
```yaml
apply:
  headed: true       # Watch the browser in real time
  dry_run: false     # Set true to never submit
  delay_between_applications_min: 300  # 5 min between apps
  delay_between_applications_max: 900  # 15 min max
```

### Cookie Sessions
For platforms requiring login, export your browser cookies and point to the JSON file:
```yaml
sessions:
  linkedin_cookies_path: "cookies/linkedin.json"
```

---

## Safety Guarantees

1. **No cloud calls** — All LLM inference via Ollama only
2. **No data leaves machine** — Everything stays in local SQLite
3. **Approval required** — Jobs require explicit user approval before applying
4. **No double-apply** — DB-level check prevents applying twice
5. **Content integrity** — Resume tailorer can only select/rephrase vault content, never invent
6. **Headed browser** — Watch every automation action in real time
7. **Dry-run mode** — `--dry-run` fills forms but never clicks Submit

---

## Troubleshooting

### Ollama not running
```
⚠ Ollama is not reachable — start it with: ollama serve
```

### Playwright browsers not installed
```bash
playwright install chromium
```

### Platform blocking/CAPTCHA
The agent will pause and log a warning. For LinkedIn/Naukri, export your browser cookies and configure `sessions.linkedin_cookies_path` in `config.yaml`.

### weasyprint installation issues (macOS)
```bash
brew install pango
pip install weasyprint
```

---

## Project Structure

```
localJobAgent/
├── main.py                    # Entry point
├── config.yaml                # Your configuration
├── requirements.txt           # Python dependencies
├── scheduler.py               # APScheduler setup
├── answers.yaml               # Auto-populated screening Q&A
│
├── vault/
│   └── resume_vault.docx      # Your master resume vault
│
├── modules/
│   ├── parser.py              # Vault → JSON profile
│   ├── discoverer.py          # LinkedIn/Naukri/Indeed/Wellfound scrapers
│   ├── deduplicator.py        # SHA-256 JD dedup
│   ├── scorer.py              # Embedding + LLM two-stage scoring
│   ├── salary.py              # Glassdoor + JD salary extraction
│   ├── classifier.py          # JD → role type classification
│   ├── tailorer.py            # JD-specific resume generation
│   ├── cover_letter.py        # Cover letter generation
│   ├── applier.py             # Playwright auto-application
│   ├── gap_tracker.py         # Skill gap aggregation
│   ├── notifier.py            # Desktop + email notifications
│   ├── profiles.py            # Multi-profile management
│   ├── interview_prep.py      # DEFERRED STUB
│   ├── config.py              # YAML config loader
│   └── ollama_client.py       # Async Ollama API client
│
├── ui/
│   ├── tui.py                 # Textual terminal UI
│   └── web/
│       ├── app.py             # FastAPI web dashboard
│       ├── templates/         # Jinja2 HTML templates
│       └── static/            # CSS + JS
│
├── templates/
│   ├── resume_base.html       # Resume PDF template
│   └── cover_letter_base.html # Cover letter template
│
├── db/
│   ├── models.py              # SQLAlchemy ORM models
│   ├── session.py             # Async session management
│   └── jobs.db                # SQLite database (auto-created)
│
├── tests/
│   ├── test_deduplicator.py
│   ├── test_scorer.py
│   └── test_tailorer.py
│
└── logs/
    ├── applications/          # Screenshots per application
    ├── resumes/               # Generated PDFs + DOCX
    └── gap_reports/           # Weekly gap exports
```

---

## Deferred: Interview Prep Module

A stub exists at `modules/interview_prep.py`. When implemented, it will:
- Generate interview prep sheets from JD + tailored resume
- Suggest answers from your vault experience
- Scrape company background
- Produce a PDF prep sheet

Route `/prep/{job_id}` is reserved.

---

## License

MIT
