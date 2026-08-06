# Job-search product research

Status: dated research input, not a product contract

Research date: 2026-08-02

Scope: representative products relevant to a private, single-user Jobify roadmap

## How to read this document

This is a point-in-time review of public product pages, help centers, and project
sites. It is not an exhaustive market census, a security audit, or independent
verification of marketing claims. Paid/sign-in-only behavior was not tested. Product
features, pricing, limits, and privacy terms can change; revisit the linked primary
sources before relying on them.

[JOBIFY_GUIDE.md](JOBIFY_GUIDE.md) remains the current implementation contract.
[ROADMAP.md](ROADMAP.md) turns the useful findings below into explicitly proposed
future phases.

## Executive conclusion

Jobright and its closest commercial competitors already cover broad job aggregation,
AI matching, resume assistance, application tracking, browser autofill, and—in some
products—automated application submission. Other products already offer self-hosted
or local job search, so "self-hosted" by itself is not a sufficient differentiator.

Jobify's strongest direction is a narrower personal career-intelligence system:

```text
authoritative source discovery
    -> exact and durable job history
    -> explainable personal fit
    -> deliberate shortlist
    -> evidence-safe tailored material
    -> human-approved application
    -> follow-up and outcome learning
```

The defensible combination is trustworthy source provenance, conservative lifecycle
semantics, crash-safe local automation, explainable decisions, and human control.
No reviewed public product documentation described the same full combination of
verified Board-ID admission, exact source-occurrence identity, partial-snapshot
closure protection, durable coalesced/fenced work, reconciliation-gated
notifications, and local operational history. That is an inference from public
documentation, not proof that no product has those properties internally.

## Jobright.ai reference model

Jobright is the broadest direct reference for the experience a user can see. Its
public site currently presents:

- a large aggregated job feed with freshness, salary/location/work-mode,
  experience/seniority, company, visa, and early-applicant signals;
- resume- and preference-based AI matching with a match score and explanation;
- an AI Agent that can match jobs, customize a resume, fill forms, submit, and track;
- resume creation/review, browser application autofill, and an application tracker;
- insider/referral discovery, an Orion career copilot, H-1B search, and interview
  question resources;
- employer-side talent-network and candidate-screening offerings.

Primary references: [home](https://jobright.ai/),
[AI job match](https://jobright.ai/ai-job-match),
[application autofill](https://jobright.ai/job-autofill),
[AI Agent](https://jobright.ai/ai-agent),
[resume builder](https://jobright.ai/ai-resume-builder),
[job tracker](https://jobright.ai/tools/job-tracker),
[referral search](https://jobright.ai/job-referral),
[Orion](https://jobright.ai/orion-copilot),
[H-1B jobs](https://jobright.ai/h1b-jobs), and
[interview resources](https://jobright.ai/interview-landing).

Its public privacy policy says the service processes account and career material such
as resumes, cover letters, employment, education, and skills, and describes service
provider and AI-provider sharing. The comparison here is therefore not "Jobright is
unsafe"; it is that Jobify can make local storage and explicit provider choice a
first-class product boundary. See [Jobright's privacy policy](https://jobright.ai/legal/privacy).

### What Jobify should learn from it

- Rank a job by personal relevance instead of presenting a purely chronological
  inbox.
- Explain why a job fits, what is missing, and what is unknown.
- Connect discovery, application material, tracking, and follow-up in one flow.
- Make high-value signals—work mode, compensation, seniority, experience, skills,
  authorization, and recency—easy to scan and filter.

### What Jobify should not copy now

- Marketplace scale claims and broad aggregation without source-integrity proof.
- Autonomous high-volume applications. They introduce quality, consent, account,
  anti-abuse, and employer-form correctness risks disproportionate to a personal
  tool.
- Referral-network, employer marketplace, or candidate-fraud businesses. Those are
  multi-sided products with identity, moderation, and compliance requirements.
- A generic conversational layer before the underlying profile, evidence, and job
  workflow are structured and trustworthy.

## Representative commercial products

| Product | Strongest public capabilities | Relevant lesson for Jobify | Official references |
|---|---|---|---|
| Simplify | Job discovery/matching, browser autofill across many application portals, automatic tracking, resume scoring/tailoring, and AI answers | Best benchmark for the next reviewed browser-assist flow and low-friction tracking; breadth is much greater than Jobify today | [Copilot](https://simplify.jobs/copilot), [features and pricing](https://help.simplify.jobs/en/help/articles/5623502-whats-included-in-simplify-features-and-pricing), [privacy](https://simplify.jobs/privacy) |
| Teal | Job tracker/clipper, resume builder, keyword matching, tailored versions, and LinkedIn review | Strong reference for a persistent application workspace and versioned job-specific resumes | [How it works](https://www.tealhq.com/how-it-works), [job tracker](https://www.tealhq.com/tools/job-tracker) |
| Huntr | Kanban tracker, job clipper, contacts/interviews, resume tailoring/scoring, cover letters, autofill, and application packets | Shows the value of keeping each job's documents, contacts, events, and answers together | [resume tailor](https://huntr.co/product/resume-tailor), [application packets](https://help.huntr.co/en/articles/14367332-application-hub-and-packets) |
| Careerflow | Resume/ATS help, LinkedIn optimization, application tracking, networking CRM, and interview tools | Useful model for a later end-to-end workflow, but too broad for the immediate next phase | [how it works](https://www.careerflow.ai/how-it-works), [features](https://www.careerflow.ai/features) |
| LoopCV | Multi-board search, deduplication/scoring, review-first or automatic applications, tailored CVs, outreach, and analytics | Confirms demand for automation, while reinforcing Jobify's safer initial choice of review-first control | [home](https://www.loopcv.pro/), [auto apply](https://www.loopcv.pro/autoapply/) |
| Sonara | A personalized job queue with manual and automated application modes | A compact example of progressing from recommendations to application execution | [home](https://www.sonara.ai/) |
| HiringCafe | Direct-employer job discovery with unusually deep structured filters, save/hide/applied controls, and public source links | Best discovery/filtering benchmark; Jobify can borrow signal quality without trying to reproduce a global index | [search product](https://hiringcafe.com/), [founder's scaling account](https://blog.hiring.cafe/p/scaling-hiringcafe-from-0-to-1m-users) |

These products overlap heavily. The market gap is not another generic tracker with an
AI chat box; it is a reliable personal system that can show where each fact came from
and why each automated decision occurred.

## Representative local and self-hosted products

| Product | Public positioning | Implication for Jobify | Official references |
|---|---|---|---|
| JobSync | AI-assisted job-search command center with tracking, review/matching, discovery, tasks, and self-hosting | Local ownership plus a tracker already exists; provenance and reconciliation quality must remain a Jobify strength | [product](https://jobsync.ca/), [source](https://github.com/Gsync/jobsync) |
| JobFlow | Self-hosted FastAPI/HTMX/SQLite application with scraping, scoring, resume tailoring, one-click application support, Kanban, and analytics | Architecturally close enough that Jobify should differentiate on correctness, evidence, and durable operations—not framework choice | [product/docs](https://jobflow.patrykgolabek.dev/) |
| sur9e | Open-source, self-hosted job-search agent with scheduled scanning, scoring/evaluation, and application assistance that stops before submission | Strong reference for a privacy-oriented, human-approved automation boundary | [product](https://sur9e.com/) |
| JobSifter | Local desktop job matching, multi-source scanning, scoring, and cover-letter assistance without a cloud account | Confirms demand for local inference and private career data | [product](https://jobsifter.eu/) |

## Capability map

The table is directional and based only on publicly described behavior. "Partial"
means the capability exists in a narrower form, not that the implementation is
inferior.

| Capability | Jobify 5.4 | Market maturity | Roadmap response |
|---|---|---|---|
| Exact authoritative source history | Strong for verified Greenhouse/Lever scopes | Often invisible in public product descriptions | Preserve as the foundation |
| Broad job discovery | Narrow | Mature and highly competitive | Add sources selectively; allow safe link imports before attempting an aggregator |
| Personal matching/ranking | Not productized | Common | Build after the reviewed-autofill phase, with hard gates and evidence-backed explanations |
| Resume tailoring | Transient Markdown preview | Common and mature | Persist job-linked versions, diffs, and exports after matching |
| Application tracker | Basic five-state workflow | Common and mature | Add next actions, follow-ups, contacts, interviews, and funnel views |
| Browser autofill | None | Common in leading products | Build next for Greenhouse/Lever with preview and a mandatory user-controlled Submit click |
| Autonomous auto-apply | None | Available from several products | Defer; risk exceeds current personal-tool value |
| Referrals/networking | Schema scaffold only | Available commercially | Defer until the core private workflow is excellent |
| Local/private operation | Strong default | Available but less common commercially | Keep as a product principle, not the sole differentiator |
| Audited durable automation | Strong | Rarely documented publicly | Expose it clearly in UI and preserve it in every new pipeline |

## Product principles derived from the scan

1. **Truth before intelligence.** Matching and generation must consume retained
   source facts and disclose unknowns; they must never rewrite source observations.
2. **Rules before model judgment.** Explicit dealbreakers such as location,
   authorization, or required work mode are deterministic gates. AI may explain and
   rank the remainder.
3. **Evidence before a number.** A score without supporting requirements, gaps, and
   confidence is not useful enough to drive notifications or applications.
4. **Human approval before external action.** Drafting and form prefill may be useful;
   submission, outreach, and possible duplicate delivery remain explicit actions.
5. **Graceful operation without AI.** Scraping, lifecycle, workflow, and deterministic
   filters must work when no model is configured or a provider is unavailable.
6. **Private by default.** Store career history locally, log no resume/application
   body, and show when a configured cloud provider would receive data. Ollama remains
   the fully local inference option.
7. **Depth before breadth.** Finish one coherent personal workflow before adding many
   ATS adapters, social scraping, or marketplace features.

## Research refresh triggers

Recheck this scan before implementing browser automation, autonomous submission,
LinkedIn integration, paid-provider dependencies, or public/multi-user hosting. Also
refresh it when a cited product materially changes its public feature or privacy
contract.
