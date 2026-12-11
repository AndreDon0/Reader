# Suggestions

Improvement proposals for the Reader project, gathered from a review of the codebase (2026-12-11).

How to use: tick the **Toggle** box for proposals you accept (leave it unticked to reject), and write notes, priority, or follow-ups in the **Comment** column.

| Proposal | Toggle | Comment |
|---|---|---|
| **Tests — fix the broken verify command.** `npm run test` always exits with "no test specified" (package.json), yet AGENTS.md lists it as the project's verify command. Point it at a real suite or replace it with `uv run pytest`. | - [ ] | |
| **Tests — add a pytest suite.** There are zero tests. Start with pure logic that is easy to pin down: `utils/pool.py` (PriorityPool), VLESS parsing in `utils/custom_request.py:_outbound`, natural-sort in `utils/cbz.py`, and the site parsers in `sites/` against saved HTML fixtures. | - [x] | Done: `tests/` — live per-site function probes (is_up/new/search/process_book/process_chapter/download_chapter/catalog), quiet-book delete + re-download, registry/updater wiring. Slow catalogs via `-m slow`. PIGMH search xfail (WAF 403). Pure-logic tests still open. |
| **CI — add GitHub Actions.** No `.github/` exists. A small workflow running ruff + pytest + a Tailwind build check on push/PR would catch regressions before deploy. | - [ ] | |
| **Lint — add ruff (and optionally mypy) to pyproject.toml.** No linter config today; it would already flag issues like `update_new.py:56` using bare `logging.info` instead of `logger.info`, and `iter()` shadowing the builtin. | - [ ] | |
| **Config — harden `config.py`.** Env vars are read with bare `os.environ[...]` at import time (opaque KeyError on miss), and DB host/port (127.0.0.1:60209) and `/srv/...` paths are hardcoded. Use a validated settings object with env overrides. | - [ ] | |
| **Ops — health endpoint.** Add `/healthz` to the web app and a liveness signal for the updater, so systemd can restart on failure and a stalled poller is detectable. | - [ ] | |
| **Ops — alerting on failures.** `update_new.py` logs and moves on when a site or the VPN pool fails. Send a notification (Telegram/e-mail/status page) after N consecutive site failures or 0 healthy VPN routes — the pool degrades silently today. | - [ ] | |
| **Resilience — retries and per-site cooldown.** `BaseSite.is_up()` does a single 10s request with no retry. Add backoff retries plus a cooldown after repeated failures so one dead source doesn't burn the 5-minute polling cycle. | - [ ] | |
| **Sources — finish coverage gaps.** UUKAN has no `catalog()` (falls back to the "not implemented" warning in `BaseSite`); decide whether to implement missing `search`/`catalog` methods or surface "source does not support this" in the UI instead of silence. | - [ ] | |
| **Storage — cache eviction policy.** Cached chapters under `/srv/storage/reader/files` accumulate forever. Add age/LRU eviction or a disk quota to the `cache_enabled_books` sweep in `sites/downloads.py`. | - [ ] | |
| **Frontend — progressive chapter loading** (README todo). Render page 1 instantly, prefetch the remaining pages in the background, and show how long each chapter took to load. | - [ ] | |
| **Frontend — refine sticky chapter navs** (README todo). Commit 6e3df95 added sticky navs; the README asks for the mangafire.to behavior: controls stuck to screen, hidden until scroll, tap to jump to book/title list. | - [ ] | |
| **Frontend — investigate invisible novel covers** (README todo). Cover caching landed in 6e3df95, but covers still don't show — trace `cover_path` handling, the cover cache, and the book/card templates. | - [ ] | |
| **Frontend build — add npm scripts for Tailwind.** The build command lives only in README prose; add `css` and `css:watch` scripts to package.json so builds are reproducible and CI-checkable. | - [ ] | |
| **Docs — typo and staleness cleanup.** README: "Writtten", "reviuwed". AGENTS.md: "cahnges", and it still asks to verify `process_novgo.service` commands that no longer appear in the README — confirm the deployed units or drop the note. | - [x] | Done: typos fixed; the note now points at the restored `sites/process` runner. |
| **Deploy — pick one deployment story.** `compose.yaml` exists, but the services actually run under systemd. Document which path is canonical (or retire compose.yaml); per AGENTS.md, confirm before any Docker changes. | - [ ] | |