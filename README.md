# ImportReview — local research prototype

A preview-first, reversible CSV-to-SQLite workflow for operators repeatedly importing task records. The first version intentionally uses one owned database and a fixed schema, not an arbitrary production database or a general spreadsheet repair engine.

## Run (Python 3.10+, no third-party packages)

From this folder:

```sh
python -m unittest discover -s tests -v
python demo.py
python evaluate.py
python importreview.py --db review.db init
python importreview.py --db review.db preview examples/tasks.csv
```

The preview prints source line ranges, raw cell strings, validation outcomes, the before/after business values, a stable batch ID and an approval hash. Inspect these before applying the accepted subset. Quarantined rows are not written. Substitute the two hashes shown in your preview:

```sh
python importreview.py --db review.db apply BATCH_ID --approve APPROVAL_HASH
python importreview.py --db review.db records
python importreview.py --db review.db show BATCH_ID
python importreview.py --db review.db conflicts BATCH_ID
python importreview.py --db review.db undo BATCH_ID
```

The standalone demo creates and removes its own three disposable databases; it starts with one existing record so it exercises both update and insert. The CLI `init` creates an empty database instead, and refuses to overwrite an existing file. `examples/demo-results.json` is output captured from the real local demo, not a fabricated example.

## Data contract

- UTF-8 (optional BOM), comma-delimited CSV with exactly `id,title,due_date,priority` headers. Maximum 1 MiB and 5,000 logical rows. IDs are strings of 1–32 ASCII digits; leading zeros remain significant. No whitespace normalization is silently applied.
- Nonblank title up to 200 characters; quoted commas/newlines supported. Priority is exactly blank, `low`, `medium`, or `high`. Blank is stored as the empty string, not changed to NULL or a guessed default.
- ISO dates are accepted if valid. For `DD/MM/YYYY` or `MM/DD/YYYY`, the default `auto` only accepts an unambiguous calendar date. If both interpretations are different and valid, quarantine the row. An explicit `--date-order mdy` or `--date-order dmy` produces a different reviewable batch. It applies to all slash dates in that file, not just one ambiguous row.
- All occurrences of a duplicate ID are quarantined, even when another occurrence also has invalid fields. Wrong field counts are quarantined with line provenance; malformed CSV syntax, invalid encoding, wrong headers and oversize input fail the file without storing a batch. Correct malformed input before trying again.

## Safety and audit decisions

The original file bytes and preview are stored in SQLite. The batch ID is SHA-256 of a versioned schema contract, date order and exact bytes; the approval hash includes the stored plan. It is an acknowledgement of reviewed content, not authentication or a digital signature. Repeating an applied batch is a no-op; an undone batch cannot be reapplied. A stale preview is not refreshed automatically: conflict-resolution and explicitly versioned re-preview of the same bytes remain future work.

Every affected ID has a revision counter, including deleted records, maintained by SQLite triggers. Apply reserves the write transaction before comparing all current records to the preview. Undo compares all changed records to the stored post-apply versions before reverting any of them. This detects ordinary edits, even edit/revert or delete/reinsert, with no partial undo on conflict. Rows that were unchanged by apply are not touched by undo. Unrelated row edits do not block a batch. A failed database operation rolls back business and audit writes together. State timestamps, accepted/quarantined rows and before/after snapshots remain available after undo. Failed operations return an error but are not a durable attempt log yet.

Use only trusted, local ImportReview-owned database files with the original schema and triggers. This is not a defense against a privileged user altering audit tables, deleting triggers, or swapping files. Raw source data and prior business values remain sensitive even after undo; use synthetic data for demonstrations. No encryption, authentication, retention controls, generic database mapping, external service or real customer data are implemented. Exit 1 means a validation/operation failure; preview with quarantined rows is a successful review operation, not approval of those rows.

## Problem brief — 2026-12-15

Target user: an administrator migrating recurring task exports to a local record store. Existing workaround: inspect CSVs manually, update records by ID, keep the old CSV and replay it if a mistake occurs. [Salesforce mass-update documentation](https://help.salesforce.com/s/articleView?id=performing_mass_updates.htm&language=en_US&type=0) describes this type of backup/replay workflow. We model that narrow baseline in SQLite; we did not test Salesforce itself. Its [output-file documentation](https://developer.salesforce.com/docs/platform/data-loader-impl/guide/reviewing-output-files.html) also supports the need for record-level success/error evidence.

[Van den Burg, Nazabal and Sutton (2019)](https://www.turing.ac.uk/news/publications/wrangling-messy-csv-files-detecting-row-and-type-patterns) studied dialect detection using real-world CSV files, demonstrating format inconsistency as a practical problem. Their historical benchmark is not evidence that this prototype is a better parser. [CleverCSV](https://clevercsv.readthedocs.io/en/latest/) already handles dialect detection and standardization. ImportReview's narrower hypothesis is a reviewable, conflict-aware transactional apply/undo workflow, not a competing delimiter detector. [SQLite's transaction documentation](https://www.sqlite.org/lang_transaction.html) explains the write reservation used to make the conflict check and mutation atomic.

Only authored synthetic data is used. First acceptance criteria: preserve `00123` and blank priority, reject both duplicate IDs, quarantine ambiguous dates, make approved repeat apply perform zero writes, reject stale previews and conflicting undo atomically, and restore prior values/remove inserted rows on clean undo. The baseline replay should demonstrate whether old-value replay alone overwrites an intervening edit or leaves an inserted row behind. The next evaluation should measure correction time and false/missed conflicts using a consenting operator's redacted recurring export. No pilot, local demand, superiority over other tools or hiring outcome has been established.

## Verification and next steps

On 2026-12-15, Python 3.13.5 / SQLite 3.46.1: 20 core tests passed (including actual on-disk transactions and two connections), Python compilation passed, and the three-mode demo passed its assertions. No remote CI run or public repository is claimed; a two-version CI workflow is prepared but unexecuted. Next: fresh-environment CI, explicit re-preview/conflict resolution, and a pilot-friendly review/export interface. At that checkpoint the prototype was kept as a standalone archive.

### December 16 verification and conflict inspection

`conflicts BATCH_ID` reads a consistent SQLite snapshot without modifying records or the receipt. It reports all currently conflicting IDs, original source line ranges, changed fields and expected/current revisions and values. It distinguishes creation, deletion, value changes and revision-only conflicts. A clean report is not permission to mutate: apply/undo independently repeat the conflict checks inside their write transaction. Reports contain business values and should remain local. No automatic conflict override or refresh of identical source bytes is implemented.

Local Python 3.13.5 / SQLite 3.46.1: all 26 tests passed, including six new regressions. Compilation, original demo, conflict-inspection CLI smoke and `evaluate.py` passed. The latter creates six disposable databases; its actual output is in `examples/evaluation-results.json`. In both duplicate-row orders, both conflicting rows are quarantined, the existing duplicate key remains untouched and two independent rows are written. [Airtable's documentation](https://support.airtable.com/articles/3067164948-csv-import-extension) specifies using the first matching incoming row; [Grist's documentation](https://support.getgrist.com/imports/) specifies the last. Those are documented comparator policies, not products tested here.

The guarded undo and the careful scripted manual comparator use the same pre/post snapshots and revision evidence. Both restore the original business records when no conflict exists and both refuse the entire undo when an independent edit exists. The manual comparator only restores business values, not batch audit state; ImportReview also records the undo in its receipt. No timing or human usability advantage is established. Safe refusal is not successful recovery. The earlier naive old-value replay remains a separate weaker baseline.

The evening publication run created the public repository and revalidated the saved source on Python 3.12.16 / SQLite 3.55.0: 26 tests, compilation, demo and evaluation passed; both generated JSON outputs matched the saved results. GitHub Actions verification is tracked on the initial import PR. Next: versioned re-preview with a retained approval history and an exportable review interface.

## Versioned review and offline receipt export — December 17

If an accepted record changes after preview, inspect the conflict, then explicitly create a new review of the exact same source bytes and date policy:

```sh
python importreview.py --db review.db conflicts BATCH_ID
python importreview.py --db review.db repreview BATCH_ID
python importreview.py --db review.db export NEW_BATCH_ID > receipt.json
python importreview.py --db review.db export NEW_BATCH_ID --format html > receipt.html
python importreview.py --db review.db apply NEW_BATCH_ID --approve NEW_APPROVAL_HASH
````

The old receipt and its hash survive unchanged for audit; the old plan cannot be applied, and its hash cannot approve the child plan. Repeating re-preview on a parent returns its existing child; if that child becomes stale, re-preview the child explicitly. An unchanged or already-applied plan cannot be refreshed. A changed date policy or source file remains a separate initial batch. `show` returns the original stored receipt; `export` shows the effective state and complete parent-child history, including source SHA-256, before/proposed values, outcomes, timestamps, and applied revisions. Repeated export of unchanged state yields identical output. Open the escaped, offline HTML file in a browser to review it; it is read-only and is not a hosted web app. JSON and HTML contain private business data; never publish real receipts. No automatic conflict override is provided. The additive migration occurs transactionally on first re-preview and includes a database trigger preventing older CLI code from committing a superseded plan. Keep a local backup before upgrading; do not remove the migration tables or triggers. History retains source copies; use a trusted local database and account for retention/storage.

### Container and smoke test

```sh
python scripts/container_smoke.py
docker build -t importreview:local .
docker run --rm -i --read-only --network none --cap-drop ALL \
  --security-opt no-new-privileges \
  --tmpfs /tmp:rw,nosuid,nodev,uid=10001,gid=10001,mode=0700 \
  --entrypoint python importreview:local - --container < scripts/container_smoke.py
````

The CLI runtime uses UID/GID 10001. For persistent use mount an operator-owned writable directory at /data with permissions for UID 10001, and pass `--db /data/review.db init` or other CLI actions. Mount only intended data; offline mode needs no network. Back up the database using SQLite's backup API (or copy the closed database with no concurrent connections); restore to a separate path and validate it before using it. The multi-stage image has no third-party Python packages; its base tag is mutable, so a rebuild is not guaranteed byte-identical. CI tests both Python versions and builds, runs and critically scans the image; a critical-only scan is not an all-vulnerability assurance. No GHCR publication or public hosting is claimed.

December 17 local validation: Python 3.13.5, 32 unittest cases (six new history regressions), CLI lifecycle smoke, unchanged demo/evaluation outputs, compilation and workflow YAML parsing passed. Container execution and remote CI were not yet observed at this commit. December 16 baseline main CI: https://github.com/Mahad-afk/ImportReview/actions/runs/49883526068.
