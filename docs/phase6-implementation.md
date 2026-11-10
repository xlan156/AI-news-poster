# Phase 6 implementation

Baseline: `2f2570b` (`codex/phase5`). The worktree initially contained the user-supplied `docs/phase6.md`. The local `.git` directory is read-only, so creating `codex/phase6` was blocked.

## Audit and implementation plan

| Area | Existing and partial | Missing or conflicting | Planned changes |
| --- | --- | --- | --- |
| Startup | Tauri launches the sidecar without waiting. `Store.count()` and `pipeline.refresh()` already handle collection, deduplication and source baselines. | Empty stores wait for manual or scheduled refresh. Synchronous network work blocks subsequent IPC. | Queue a one-shot initial refresh in `desktop_service.py`, use the existing pipeline, and show progress/retry in `App.tsx`. A single worker serializes news and LLM jobs while the service thread retains SQLite ownership. |
| Full-article analysis | `Analyzer`, providers, cache, quota checks and the news drawer exist. The current prompt sees only excerpts. | Safe retrieval, body extraction, a full-text prompt and detail-specific status are missing. A full-text response cannot replace the notification cache. | Extend `ingestion.py`, `analysis.py`, existing `llm_cache`, the drawer and the JSON-line API. Keep distinct prompt/cache namespaces and reuse usage limits. |
| Benchmarks | Sidebar, HTTP client and SQLite are available. | No verified adapters, snapshot contract or charts. Different evaluation cohorts cannot be combined. | Add deterministic source adapters, a separate SQLite snapshot table, short IPC commands and a responsive chart in the existing workspace. |

The new IPC operations are asynchronous start/status calls so Tauri can retain its existing sequential request/response protocol. The benchmark table is additive and the full-article cache reuses the existing table with namespaced keys.

## Benchmark sources

| Benchmark | Upstream data | Metric and cohort |
| --- | --- | --- |
| SWE-bench Verified | [Official leaderboard](https://www.swebench.com/), [JSON used by the site](https://github.com/SWE-bench/swe-bench.github.io/blob/master/data/leaderboards.json) | Percent of 500 issues resolved. Runs are grouped by mini-SWE-agent release, published limits when present, and whether the maintainers explicitly checked the run. |
| LiveCodeBench | [Official code generation leaderboard](https://livecodebench.github.io/leaderboard.html), [published per-question JSON](https://livecodebench.github.io/performances_generation.json) | Mean Pass@1 over the official default date window. The chart groups identical question sets and the same contamination classification. |
| Aider Polyglot | [Official rendered leaderboard](https://aider.chat/docs/leaderboards/), [source results](https://github.com/Aider-AI/aider/blob/main/aider/website/_data/polyglot_leaderboard.yml) | Percent correct after at most two attempts over 225 exercises. Grouped by edit format. Reported harness versions and reasoning settings appear in model details. |

Adapters use source-defined fields and reject responses that cannot produce a valid comparable cohort. Each source refreshes independently. A failed automatic attempt cools down for five minutes and keeps the last valid snapshot. The chart uses the existing React and CSS stack with accessible buttons for each bar, so Phase 6 adds no charting dependency.

## Verification

- Python 3.11 on Windows. `python -m pytest -q --basetemp .pytest-tmp/phase6-final -p no:cacheprovider` passed 62 tests and 15 subtests. This includes the existing ingestion, notification, migration and IPC regressions. New tests cover startup deduplication, baseline suppression, restart, original-body extraction and restrictions, cached Free/BYOK analysis, daily and monthly limits, malformed output, and benchmark parsing and persistence.
- TypeScript `tsc -b` and Vite production build passed. PyInstaller built a fresh service EXE, and Tauri built a release EXE with `--no-bundle -- --locked` in a separate target directory. The first build in the default target encountered a Windows file lock.
- The packaged service answered its first `get_state` in about 0.73 s with an empty database and the initial refresh in progress. The process accepted a simultaneous news query and coalesced manual refresh. Windows blocked access to the local test RSS socket, so the package exercised the failure response. The automated suite exercised successful bootstrap and silent insertion.
- A Windows release build with a temporary app identifier and data directory displayed two test articles from SQLite. The existing drawer displayed a cached Chinese summary and its partial-coverage marker. An article with a blocked URL showed the original excerpt and unavailable status. The benchmark page exposed all three options, displayed a preloaded Aider snapshot, and updated the model details when a bar was selected. A cold start trace recorded the main window becoming visible at about 0.67 s and the first state response at about 1.36 s in this run.
- The sandbox could not resolve the external data hosts. The source schemas and public leaderboards were inspected, and adapters were tested with simulated responses. A live provider request, a successful packaged network fetch, and NSIS installation or upgrade remain unverified.
