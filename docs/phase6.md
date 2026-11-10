# Phase 6 — Full-Article AI Analysis, First-Run Bootstrap & Benchmark Dashboard

## 1. Project Objective

Extend the existing AI News Desktop application with three improvements:

1. **Full-Article LLM Analysis:** When an LLM API is enabled, allow users to obtain an AI-generated summary of the original article directly in the existing right-side news detail panel.
2. **Automatic Initial News Fetch:** When the application starts with an empty news database, automatically fetch available news without requiring manual interaction.
3. **Benchmark Dashboard:** Add a new sidebar page displaying recent, authentic LLM benchmark results using interactive, visually polished bar charts.

This phase must build incrementally on the existing implementation.

**Do not redesign, duplicate, or reimplement functionality already introduced in previous phases.**

The application must remain usable without an LLM API.

---

## 2. Mandatory Architecture Audit

Before implementing any feature, inspect the current repository and the following documentation:

- `README.md`
- `AGENTS.md`
- `docs/architecture.md`
- `docs/data-contracts.md`
- `docs/feature-registry.md`
- `docs/test-strategy.md`
- `docs/phase5.md`

Review the actual implementation rather than assuming every feature described in previous Phase documents has been completed.

The following existing components must be reused wherever appropriate:

| Existing component | Responsibility |
|---|---|
| `analysis.py` | LLM analysis, structured results, caching and quota checks |
| `llm.py` | Cloud provider integration and API key handling |
| `ingestion.py` | News retrieval, parsing and URL normalization |
| `pipeline.py` | News refresh, notification filtering and scheduling |
| `storage.py` | SQLite persistence, article state and LLM cache |
| `desktop_service.py` | Desktop service, IPC and background operations |
| `desktop/src/App.tsx` | Existing interface, navigation and article detail panel |
| `desktop/src/api.ts` | Frontend/backend communication |
| `desktop/src-tauri/src/main.rs` | Desktop startup and Python service lifecycle |

### Required gap analysis

Before writing code, classify each requested feature as:

- **Existing:** Already implemented and reusable.
- **Partial:** Requires extending an existing component.
- **Missing:** Requires genuinely new functionality.
- **Conflict:** May interfere with existing behavior.

Document which files need modification and explain why.

Do not create parallel implementations of existing functionality.

In particular:

- Do not introduce another news-fetching pipeline.
- Do not implement another LLM provider abstraction.
- Do not create a separate background service or HTTP server.
- Do not replace the existing SQLite database.
- Do not redesign the desktop GUI.
- Do not repeat Phase 5 work on ranking, source quotas, scheduling or Windows integration.

Prefer small, maintainable extensions to existing interfaces.

---

## 3. Feature 1 — Full-Article LLM Analysis

### FR-01: Analyze Original Article Content

The existing LLM implementation analyzes titles and short excerpts.

Extend this functionality so users can request analysis based on the **original article content**.

When LLM mode is enabled (`free` or `byok`), the application should support the following workflow:

1. User selects an article in the existing news list.
2. The existing right-side article detail panel opens.
3. The panel displays the original article information.
4. If a cached full-article summary exists, display it immediately.
5. Otherwise, provide a button labeled **Analyze Full Article / 分析原文**.
6. When clicked, retrieve the original article content and send it to the configured LLM.
7. Display the resulting Chinese summary in the same panel.
8. Cache the result to avoid unnecessary repeated API calls.

The application should not automatically generate new paid summaries simply because a user opens an article.

### FR-02: Full-Text Extraction

Implement a reusable article-content extraction capability.

Requirements:

- Retrieve content from the existing article URL.
- Prefer the main article body over navigation menus, advertisements and unrelated page content.
- Preserve meaningful paragraphs and technical terminology.
- Remove irrelevant HTML elements.
- Support reasonable differences between publisher page structures.
- Respect robots.txt, website terms and access restrictions.
- Apply request timeouts and content-size limits.
- Validate URLs and redirects to prevent unsafe network requests.
- Never bypass paywalls, CAPTCHA or authentication restrictions.

Reuse existing HTTP infrastructure where practical.

Do not introduce browser automation unless a verified source requirement makes it necessary.

If full-text extraction fails, retain the existing excerpt and clearly identify that only excerpt-based information is available.

### FR-03: LLM Summary Generation

Reuse the existing `Analyzer` and LLM provider infrastructure.

The generated summary should prioritize factual accuracy and technical relevance.

Recommended output:

**AI Summary / AI 解读**

A readable Chinese explanation of approximately 2–4 paragraphs covering:

- What was announced or discovered.
- The main technical contributions or product changes.
- Important reported benchmark results or quantitative improvements, when supported.
- Why the development matters.
- Relevant limitations or uncertainties.

Do not generate unsupported numerical claims or imply that the model analyzed sections it never received.

For lengthy articles, use a bounded context strategy. If content must be truncated, record whether analysis covered the full article or only selected portions.

The existing notification-summary prompt must remain compatible. Introduce a separately versioned prompt for full-article analysis if necessary.

### FR-04: Existing Detail Panel Integration

**Do not create another article detail page or replace the current right-side drawer.**

Extend the existing panel to display:

- Article title
- Organization/source
- Publication date
- Original excerpt
- AI-generated full-article summary, when available
- Analysis status and content coverage
- Link to the original article

Provide clear UI states for:

- Not analyzed
- Analyzing
- Analysis complete
- Analysis unavailable
- Analysis failed

When LLM mode is disabled, the panel must continue working normally with the original article content.

The summary should follow the current desktop application's typography, spacing, themes and visual conventions.

### FR-05: Cache and Cost Management

Reuse existing LLM configuration and cost controls.

Do not create duplicate API settings or providers.

Required compatibility:

- `disabled`
- `free`
- `byok`
- API key references
- Request limits
- Token limits
- Monthly budget controls
- Existing usage tracking

Cache full-article analysis using the original article identity, relevant content fingerprint, LLM model and prompt version.

Ensure older short-summary cache entries remain valid.

Do not repeatedly request the same analysis when a valid cached result already exists.

### FR-06: Non-Blocking Execution

Full-article retrieval and LLM inference can take several seconds.

These operations must not freeze the existing desktop interface.

Inspect the current single-worker `DesktopService` implementation and introduce the smallest safe asynchronous execution mechanism.

Preserve serialized SQLite ownership and avoid concurrent database access errors.

While analysis is running, users must still be able to browse articles and navigate the application.

### Acceptance Criteria

- [ ] Users can request full-article analysis from the existing right-side panel.
- [ ] A successful request displays a Chinese summary grounded in the original content.
- [ ] Cached summaries persist across application restarts.
- [ ] Reopening an analyzed article does not trigger another API request.
- [ ] API-disabled mode works normally.
- [ ] Missing content, API failure, quota exhaustion and malformed responses produce safe fallbacks.
- [ ] No duplicate LLM provider or article-fetching architecture is introduced.
- [ ] The desktop interface remains responsive during analysis.

---

## 4. Feature 2 — Automatic News Fetch on Empty Database

### FR-07: Initial Database Detection

When the desktop application starts, check whether the existing persistent news database contains any articles.

Reuse the current `Store` and `DesktopService` implementations.

If the total stored article count is zero:

1. Initialize the existing desktop interface normally.
2. Queue a news refresh using the existing `refresh()` pipeline.
3. Fetch articles from enabled sources.
4. Save the retrieved articles using existing database logic.
5. Update the interface when articles become available.

The user should not need to click Refresh manually.

### FR-08: Startup Behavior

The initial refresh must be non-blocking.

The main application window should appear immediately rather than waiting for network requests.

During the first fetch, display an appropriate loading message, such as:

**Fetching initial news... / 正在获取初始新闻…**

If the database already contains articles, do not trigger an additional startup refresh solely because of this feature.

Normal scheduled refresh behavior should remain unchanged.

### FR-09: Preserve Existing Notification Semantics

The existing system establishes an initial baseline for newly configured sources.

Preserve this behavior.

A first-time database population must not generate a large number of notifications for historical articles.

Also preserve:

- Existing source settings
- Notification limits
- Article deduplication
- Publication timestamps
- Source failure handling
- Database migration compatibility

### FR-10: Prevent Duplicate Refreshes

Avoid launching multiple simultaneous initial-fetch tasks.

A manual refresh, scheduled refresh or repeated UI state request should not cause duplicate work while initial fetching is already running.

If retrieval fails, show the error and retain the existing manual retry functionality.

Do not continuously retry in a tight loop.

### Acceptance Criteria

- [ ] An empty database automatically triggers exactly one initial refresh.
- [ ] News appears without manual interaction when sources are reachable.
- [ ] A populated database does not trigger an unnecessary bootstrap refresh.
- [ ] The application window remains responsive during fetching.
- [ ] Initial fetching does not cause historical notification spam.
- [ ] Failed requests can be retried manually.
- [ ] Restarting the application does not create duplicate records.

---

## 5. Feature 3 — Benchmark Dashboard

### FR-11: New Sidebar Navigation Entry

Add a new entry to the existing left sidebar:

**Benchmarks / 基准评测**

Use the current navigation layout and icon system.

Do not create a second navigation component or redesign the sidebar.

The Benchmark page should visually match the existing application.

Its purpose is to display recent performance evaluations of major AI models using genuine published results.

### FR-12: Supported Benchmarks

The initial implementation should aim to support at least three independently sourced benchmarks.

Candidate benchmarks include:

- GPQA Diamond
- SWE-bench Verified
- LiveCodeBench
- MMLU-Pro
- Other reputable LLM benchmarks with accessible official results

These are candidate names, not confirmation that each provides an accessible and maintained machine-readable leaderboard.

**Before implementation, verify which benchmark sources can actually be retrieved and maintained reliably.**

Prefer primary sources such as:

- Official benchmark leaderboards
- Benchmark maintainers' public datasets
- Official GitHub evaluation repositories
- Published evaluation artifacts with clearly identified methods

Do not treat arbitrary third-party ranking pages as authoritative without checking their methodology.

Where possible, retrieve model scores from independent evaluation sources.

Provider-reported scores may be supported separately but must be labeled as self-reported and must not silently mix with independently evaluated results.

### FR-13: Authentic Benchmark Data

All displayed benchmark values must originate from real, verifiable sources.

Never ask an LLM to invent or estimate benchmark scores.

Do not hardcode sample rankings as if they were current results.

Each benchmark record should preserve:

- Benchmark name
- Dataset or benchmark version
- Metric name and unit
- Model name and version
- Numerical score
- Evaluation configuration, when available
- Evaluation or publication date, when available
- Source URL
- Source organization
- Retrieval timestamp
- Verification type

Missing metadata should remain explicitly unknown.

Do not assign fabricated dates or silently substitute newer model versions.

Data collection and numerical extraction should use deterministic parsing and validation.

LLM assistance is not required for benchmark data retrieval.

### FR-14: Automatic Updates and Caching

When the user opens the Benchmark page:

1. Load the latest locally cached benchmark snapshot, if available.
2. Check whether the snapshot exceeds a configurable freshness interval.
3. Retrieve updated results when necessary.
4. Validate the incoming records.
5. Store the validated snapshot.
6. Refresh the displayed chart.

Use a default freshness interval of approximately 24 hours unless the underlying source requires a different schedule.

Provide a manual **Refresh Benchmarks** action.

Avoid excessive requests to leaderboard services.

If an update fails, retain the last valid snapshot and clearly indicate that the displayed results are cached or outdated.

The interface must never claim that cached historical results are live.

### FR-15: Benchmark Visualization

Present benchmark results using attractive, interactive bar charts.

The preferred default is a **horizontal bar chart**, because model names can be long.

For each selected benchmark:

- Display a suitable number of leading models.
- Sort values using the benchmark's metric direction.
- Use readable labels and appropriate axis limits.
- Show precise values in chart labels or tooltips.
- Provide the benchmark name, metric and unit.
- Display source information and relevant timestamps.
- Allow users to switch between supported benchmarks.
- Provide links to the original evaluation results.

Use a lightweight charting library compatible with the current React frontend.

Do not introduce a large visualization framework if an existing dependency can provide the required functionality.

Charts should maintain the desktop application's design language, including dark-mode compatibility.

### FR-16: Meaningful Score Comparisons

Different benchmarks often use incompatible evaluation methods and numerical scales.

Do not directly compare unrelated metrics on one numerical axis.

For example:

- GPQA Diamond may report accuracy.
- SWE-bench Verified may report percentage of resolved issues.
- LiveCodeBench may report pass@1 or another defined metric.
- Elo-based leaderboards have their own scale.

Display each benchmark using its own suitable chart and metric definition.

Even within the same benchmark, avoid silently combining different test sets, agent scaffolds, evaluation settings or model versions.

A bar chart must represent a clearly defined and comparable evaluation cohort.

### FR-17: Benchmark Page Design

The page should feel like a modern, lightweight analytics dashboard rather than a plain table.

Suggested layout:

**Header**

Title: Model Benchmarks

Subtitle: Recent verified evaluations of leading AI models.

**Toolbar**

- Benchmark selector
- Metric or evaluation-configuration selector, when necessary
- Refresh button
- Last updated timestamp

**Main Chart**

A large horizontal bar chart showing model names and scores.

**Information Area**

- Benchmark description
- Metric explanation
- Source information
- Evaluation date
- Link to the official leaderboard

Use consistent spacing, rounded chart containers, readable typography and restrained accent colors.

Keep the design compatible with the existing sidebar, article pages and application themes.

Provide loading, error and empty states.

### FR-18: Backend Integration

Implement benchmark acquisition as a small, isolated capability within the existing Python backend.

Introduce source adapters only where necessary.

Reuse existing HTTP utilities, SQLite ownership and desktop IPC conventions.

Benchmark data must remain logically separate from news articles.

Do not store benchmark records as fake news items or send ordinary Windows news notifications for score changes.

The frontend should consume normalized benchmark records rather than parsing external websites directly.

### Acceptance Criteria

- [ ] A Benchmarks entry appears in the existing sidebar.
- [ ] The page displays polished, responsive bar charts.
- [ ] Multiple benchmarks are available when verified data sources support them.
- [ ] Every displayed score is traceable to a real source.
- [ ] Model names, scores, metric units and evaluation configurations match the underlying source.
- [ ] Different benchmark metrics are not combined misleadingly.
- [ ] Cached results are available when temporarily offline.
- [ ] Failed updates do not erase the last valid results.
- [ ] API-disabled mode does not prevent benchmark charts from working.
- [ ] No fabricated or hardcoded current benchmark results appear in production.

---

## 6. Compatibility and Non-Duplication Requirements

Phase 6 must preserve all existing functionality.

| Existing feature | Required behavior |
|---|---|
| RSS/Atom and website fetching | Reuse without creating another news pipeline |
| News history and search | Preserve existing records and query behavior |
| Article detail drawer | Extend the existing UI |
| LLM modes and providers | Reuse existing implementation |
| LLM usage limits and caching | Extend rather than replace |
| Windows notifications | Preserve current logic |
| Background scheduling | Reuse current scheduling infrastructure |
| Windows system tray | No unnecessary changes |
| Desktop startup and IPC | Preserve current architecture |
| Phase 5 features | Do not duplicate or silently reimplement |

Only introduce new dependencies, database tables, API methods or abstractions when a concrete requirement cannot be satisfied through the existing implementation.

Database changes must use backward-compatible, idempotent migrations.

Never discard existing news records, cached analyses or user settings.

---

## 7. Implementation Plan

Follow this sequence.

### Step 1 — Repository Audit

Read the existing implementation and identify the minimal changes required.

Produce a gap analysis before development.

Avoid modifications unrelated to the three requested features.

### Step 2 — Initial News Bootstrap

Implement empty-database detection and one non-blocking initial refresh.

Verify that existing startup behavior and notifications are preserved.

### Step 3 — Full-Article AI Analysis

Extend article-content retrieval and the existing LLM analysis pipeline.

Integrate summaries into the current right-side panel.

Preserve cache compatibility, token budgets and failure handling.

### Step 4 — Benchmark Data Sources

Research and validate genuine benchmark data sources before creating the dashboard.

Record the source URLs, metric definitions, data format and expected update mechanism.

If a candidate source does not provide verifiable usable data, exclude it rather than fabricating results.

### Step 5 — Benchmark Dashboard

Implement normalized benchmark storage, backend retrieval and frontend charts.

Maintain compatibility with the current React/Tauri interface.

### Step 6 — Regression Testing

Run the existing test suite and add focused tests for the new functionality.

Verify:

- Python backend compatibility
- Frontend TypeScript compilation
- Existing news ingestion
- LLM disabled/free/BYOK behavior
- Database migration safety
- Benchmark data validation
- Application startup responsiveness
- Existing notification behavior

Perform Windows packaged application verification when possible.

If any tests cannot be executed in the available environment, explicitly document them as unverified.

---

## 8. Documentation and Delivery

After implementation, update the existing project documentation as necessary:

- `README.md`
- `docs/architecture.md`
- `docs/data-contracts.md`
- `docs/feature-registry.md`
- `docs/test-strategy.md`

Do not rewrite historical Phase documents simply to reflect newly added features.

Provide a final implementation report containing:

1. **Gap Analysis:** Which requirements already existed, which were extended and which were newly implemented.
2. **Changed Files:** Every important file changed and the reason.
3. **Benchmark Sources:** Verified upstream sources, metric definitions and update behavior.
4. **Tests:** Executed tests and their results.
5. **Compatibility:** Confirmation that existing features continue to work.
6. **Limitations:** Remaining issues, unavailable sources or manual checks.

## 9. Definition of Done

Phase 6 is complete only when:

- [ ] Users can generate and view grounded full-article LLM summaries in the existing right-side article panel.
- [ ] Repeated analysis requests use caching and respect existing API limits.
- [ ] An empty database triggers automatic initial fetching without freezing the GUI.
- [ ] Initial fetching preserves existing notification and deduplication behavior.
- [ ] The sidebar contains a functional Benchmark page.
- [ ] Benchmark charts display authentic, source-verifiable model scores with accurate metric labels.
- [ ] Benchmark records update through a validated and cached retrieval mechanism.
- [ ] LLM-disabled mode remains fully functional for ordinary news and benchmark charts.
- [ ] No redundant implementations of previously completed functionality have been introduced.
- [ ] Regression tests pass, with any unverified integration checks documented.

**Implementation principle: Extend what exists, implement only what is missing, and keep all displayed AI analyses and benchmark results traceable to their original sources.**