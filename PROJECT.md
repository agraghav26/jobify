Read this entire document before responding to anything.
# PROJECT.md — Original Product Vision

> Historical context only. This file captures the original product vision and may describe unimplemented or dropped ideas. The current implementation contract, feature status, identity policy, architecture, and operating guide are in [`docs/JOBIFY_GUIDE.md`](docs/JOBIFY_GUIDE.md).

---

## How to Begin

**Do not start building anything yet.** This document is my vision and project goal. Before any
planning or code, I want us to have a conversation first until we get a completely clear picture of:

- What success looks like for this project
- What would make this project particularly valuable and meaningful to me personally

Then, together we will identify the major tasks needed to complete this project.
For each task, one at a time, we'll discuss:
- What specific skills, knowledge, or AI capabilities are needed?
- Which parts would benefit from uniquely human judgment?
- Which parts could leverage AI capabilities well?
- Where would human-AI collaboration have the most impact?

Only after that conversation will we create a proper project plan with major tasks,
delegation decisions, and a phased build order.

---

## Context

Building this for **personal use first** (just me), with the potential to open-source it for
multiple users later. For now: single-user, runs locally, no multi-tenant auth needed.

---

## Vision & Features

### 1. Job Discovery
- Search and scrape jobs from LinkedIn, Naukri.com, InstaHyre, and company career pages
- **Two-layer filtering:**
  - A **fixed priority company watchlist** (specific companies I care about — manageable via dashboard)
  - **Criteria-based discovery** (industry, role, location, salary range, experience level, etc. — also configurable via dashboard)
- Deduplicate across all sources
- Store everything in a local DB with full status tracking

### 2. Notification & Alert System *(discuss best approach — see note below)*
- When a new matching job is found, send me a single consolidated alert containing:
  - Job details and direct link
  - Potential referral candidates from my LinkedIn network at that company
  - Pre-filled application form ready for my review
- Deliver via **Telegram bot** (preferred) — evaluate if WhatsApp is better
- **Important — discuss the best notification strategy:** Continuous scraping every minute is
  too resource-heavy. Polling every 5 hours risks missing time-sensitive roles. One strong
  alternative worth evaluating: subscribe to job alert emails on these platforms, parse incoming
  alert emails via Gmail API or IMAP as the trigger instead of scraping — much lighter, near
  real-time, no bot risk. Recommend the best approach or combination, considering cloud hosting
  feasibility vs. local running.

### 3. Resume Customization
- I'll provide one master resume (PDF or DOCX)
- For each job, AI tailors it: reorder/emphasize relevant skills, adjust the summary,
  mirror JD keywords
- Output a job-specific resume version ready to attach

### 4. LinkedIn Outreach — Hybrid Approach
- For each new job, identify the best referral candidates (2nd-degree connections, alumni,
  current employees at that company)
- The agent **prepares everything**: drafted personalized message, candidate profile link,
  suggested connection note
- I review in the dashboard and click one **"Send"** button — the agent executes the action
- Same hybrid flow for recruiter connection requests
- *Note: fully auto-sending on LinkedIn is intentionally avoided due to ToS/ban risk —
  the hybrid model keeps me in control*

### 5. Recruiter Connection Requests *(Dashboard Feature)*
- Separate section in the dashboard showing recommended recruiters at target companies
- Shows: recruiter name, company, role relevance, suggested personalized note
- I approve and send via one click

### 6. Application Pre-fill & Submit
- For LinkedIn Easy Apply and simpler career portals: pre-fill the form automatically,
  I review and click submit
- For complex portals (Workday, Greenhouse, Lever, custom pages): attempt best-effort pre-fill,
  flag as **"Manual Review Needed"** regardless — I always get final visibility
- **No auto-submitting anything without my explicit confirmation**

### 7. Job Tracker — Kanban Board *(Dashboard Feature)*
- Visual board inside the dashboard to track every application's status:
  `New → Applied → Referral Requested → Interview Scheduled → Offer / Rejected`
- Auto-updated by the agent where detectable; manually updatable by me otherwise

### 8. HR & Interview Prep *(Planned — Lowest Priority, Build Last)*
- Per application: AI-generated answer to "Why do you want to join [Company]?" using live
  company research
- Likely HR questions + suggested answers based on JD and my resume
- Role-specific technical and behavioral interview questions
- *Plan the architecture for this now, but build only after everything else is complete and stable*

---

## AI Integration Strategy — Discuss This Carefully

This is an important architectural question that must be resolved in our conversation
before building anything.

**Where AI is genuinely needed vs. where plain code is enough:**
- Pure code handles: scraping, deduplication, scheduling, form pre-filling, DB operations,
  notifications
- AI handles: resume tailoring, personalizing outreach messages, generating referral/connection
  notes, company research summarization, HR prep answers, ranking/scoring referral candidates

**The core question — how does this tool call AI?**

I want a modular, provider-agnostic AI layer. Discuss and recommend the best approach for:

- **Local-first (current):** Should we use a local model (e.g., Ollama + Mistral/LLaMA) so it
  runs fully offline with zero API cost? Or call a cloud API (OpenAI, Anthropic, Gemini) with
  my own API key stored in `.env`?
- **Provider abstraction:** The AI calls should go through a single abstraction layer
  (a single `ai_client.py` module) so swapping providers later requires changing config,
  not rewriting code
- **Multi-user future:** When we move to multi-user/cloud, should each user bring their own
  API key (BYOK — Bring Your Own Key), or do we run a single shared API key on the backend?
  Discuss tradeoffs of both models
- **Identify clearly** which specific features/modules make AI calls, what the prompt structure
  looks like for each, and approximately how many tokens/calls a typical session would consume —
  so we can reason about cost and latency early

**Design principle:** AI should be modular and optional where possible. If someone runs this
without an API key, the non-AI features (scraping, tracking, notifications, pre-fill) should
still work. AI features gracefully degrade or clearly indicate they need a model configured.

---

## Dashboard (Web UI, runs locally in browser)
- Manage priority company watchlist
- Configure job criteria (role, salary, location, experience, etc.)
- View all discovered jobs with status
- Kanban board for application tracking
- Recruiter outreach queue (review + one-click send)
- Referral candidate suggestions per job
- Resume versions per application

---

## Technical Preferences
- **Language:** Python
- **Browser automation:** Recommend best option (Playwright / Selenium / browser-use) given
  LinkedIn anti-bot detection
- **Storage:** SQLite locally for now; design so it can migrate to a hosted DB later
- **Config:** All credentials and API keys via `.env`
- **Scheduling:** Should work as a scheduled/background job
- **Single-user for now** — keep architecture simple, but don't make multi-user support
  impossible to add later
- **Modularity is a first-class requirement** — every major component (scraper, AI layer,
  notifier, dashboard, tracker) should be independently replaceable or disableable without
  breaking the rest

---

## What I Want From Our First Conversation
Before any plan or code:
1. Ask me questions to understand what success truly looks like for me
2. Challenge any assumptions in this document — if something seems technically risky,
   infeasible, or if there's a clearly better approach, say so
3. Suggest any features or approaches I may not have considered
4. Help me identify and prioritize the major tasks together
5. Clarify the AI integration strategy — local vs. cloud, BYOK vs. shared key,
   which modules need AI and which don't
6. Only then propose a phased project plan with clear delegation — what AI handles,
   what needs my input, where collaboration matters most
