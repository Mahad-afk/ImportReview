# Progress

## 2026-12-16 — initial prototype publication
- Imported the saved December 16 CLI source, tests, synthetic examples, problem brief and two-version CI workflow on `feature/importreview-prototype`.
- Acceptance: preserve text IDs and blank priority; quarantine ambiguous dates and all duplicate occurrences; repeat apply writes zero rows; atomic undo restores clean batches and refuses intervening edits.
- Revalidated locally with Python 3.12.16 / SQLite 3.55.0: 26 unittest cases, compilation, demo and evaluation; both captured JSON results matched. Remote CI is not yet verified at this commit.
- Prototype only: no real user pilot, hosted service, general schema mapping or automatic conflict resolution.
- Next: verify CI and merge the initial import PR, then implement versioned re-preview and review export.

## 2026-12-17 — versioned review and export
- Resumed feature/versioned-review from verified main 2b6f7e1; baseline CI https://github.com/Mahad-afk/ImportReview/actions/runs/49980271751 passed but contained no new implementation.
- Added atomic re-preview with retained receipts and new approval, a database-level supersession guard, deterministic JSON and escaped offline HTML receipt export, plus six regressions.
- Acceptance: old receipt unchanged; old plan and approval refused; repeat refresh idempotent; guarded undo restores the independently edited pre-refresh values; export stable and read-only.
- Local Python 3.13.5: 32 tests, CLI smoke, compilation, identical demo/evaluation results and parsed workflow YAML passed. Docker unavailable locally. Added non-root offline container smoke and critical CVE CI gate; remote results pending.
- Next: verify exact PR and main CI, record release evidence. No live deployment, pilot, tagged release or image publication claimed.
