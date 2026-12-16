# Audit verification

The numbers follow `CODEBASE_AUDIT.md`. Run `make check` for the headless
suite, `make test-native` on a desktop for the full suite and
`make smoke-install` for the installed command. The tests use temporary
vaults and simulated Anki responses. The [scaling and collection checks](p2-verification.md)
and [import and timing checks](p3-verification.md) describe separate local runs.

## P1 · Protect notes and files

| Finding | Verified behavior | Regression tests |
| --- | --- | --- |
| 01 | Confirmation rechecks the collection, sources, options and target state under the lock. Drift stops every write. | [Preview safety](../tests/test_sync_safety.py), [tracking](../tests/test_anki_tracking.py) |
| 02 | Updates require a unique exact match in the selected deck. Conflicts identify the note IDs and sources and block field and tag writes. | [Matching](../tests/test_anki_existing_notes.py), [bindings](../tests/test_sync_safety.py) |
| 03 | Unsafe TSV paths stop both deliveries. Aliases, filtered notes and reserved app paths are protected. Prior exports can be replaced. | [Destinations](../tests/test_delivery_safety.py) |
| 04 | Suffixes reserve fronts across the scan. Preview, TSV, sync and reports agree. Repeated update targets are blocked. | [Scanner](../tests/test_scanner.py), [planner](../tests/test_anki_sync_engine.py) |
| 05 | Unchanged notes, tag additions and field updates have separate outcomes. Unrelated field edits retain deletion protection. | [Fingerprints](../tests/test_sync_safety.py), [review](../tests/test_missing_notes.py) |
| 06 | Front and back use different fields. A one-field model or an invalid saved mapping prevents sync. | [Field choices](../tests/test_gui_helpers.py), [settings](../tests/test_gui_state.py), [delivery](../tests/test_delivery_safety.py) |
| 07 | Standalone labels survive rendering. Empty rendered backs cannot reach delivery. | [Rendering](../tests/test_rendering.py), [scanner](../tests/test_scanner.py) |
| 08 | Closing waits for writes and locked reads to finish. Stale callbacks cannot update closed windows. | [Shutdown](../tests/test_gui_shutdown.py), [refresh](../tests/test_gui_refresh.py) |

## P2 · Report failures and bound the work

| Finding | Verified behavior | Regression tests |
| --- | --- | --- |
| 09 | Partial batches retain confirmed receipts. Uncertain updates are checked by reading Anki before reporting outcomes. | [Actions 250 and 251, split notes and timeouts](../tests/test_sync_progress.py) |
| 10 | Incomplete syncs report committed TSV rows and fail in the CLI. Failed preflight offers TSV-only delivery. | [Delivery](../tests/test_delivery.py), [CLI](../tests/test_cli.py), [confirmation](../tests/test_gui_confirmation.py) |
| 11 | Wrong IDs, mismatched card owners, malformed replies and per-action errors fail safely. Uncertain writes are never replayed. | [Client](../tests/test_anki_connect_client.py), [CLI](../tests/test_anki_transport_cli.py), [ownership](../tests/test_sync_safety.py) |
| 12 | Exact configured fronts determine matches even with Back first. Declined additions are distinct from intentional skips. | [Recorded responses](../tests/test_sync_safety.py) |
| 13 | Scans exclude links and nonregular files before reading and surface access errors. | [File selection](../tests/test_scan_consistency.py) |
| 14 | Discovery, export and linking agree on folder filters and Unicode tags. Parsing preserves body text, comments in code and fence boundaries. | [Filters and parsing](../tests/test_scan_consistency.py) |
| 15 | Configuration confirmation shows actual changes. Execution rechecks them, skips identical writes and reports partial progress. | [Confirmation](../tests/test_gui_configuration.py), [models](../tests/test_anki_note_types.py), [presets](../tests/test_anki_deck_settings.py) |
| 16 | Candidate pages retain relevant matches. Count and encoded-byte limits bound writes. Blocked duplicate scans skip preflight. | [Batch boundaries and 10,000 notes](../tests/test_anki_batches.py) |
| 17 | Bulk review preserves selection order, counts and confirmation rules with set membership and batched logging. | [Review UI](../tests/test_gui_missing_notes.py), [deletion](../tests/test_missing_notes.py) |
| 18 | Each masking layer restores tokens once, preserving nested code, links, quotes and literal placeholder text. | [Restoration](../tests/test_scan_consistency.py) |

## P3 · Maintenance and diagnostics

| Finding | Verified behavior | Regression tests |
| --- | --- | --- |
| 19 | Settings save atomically. Damaged bytes survive until replacement is approved. Reset leaves sync records intact. | [Settings](../tests/test_gui_settings.py) |
| 20 | Plain and HTML exports preserve hash-prefixed titles, tabs, quotes, multiline backs, Unicode and literal markup on import. | [Golden exports](../tests/test_tsv_import.py), [disposable imports](p3-verification.md) |
| 21 | Timings distinguish scanning, preflight, writes, tracking and delivery. Counts distinguish notes from generated cards. | [Reporting](../tests/test_reporting.py) |
| 22 | Preview and execution share immutable decisions. Revalidation precedes reuse. Public entry points and injected transports still work. | [Planner](../tests/test_anki_sync_engine.py), [public sync](../tests/test_anki_sync.py), [compatibility](../tests/test_compatibility.py) |
| 23 | Review status controls eligibility and visibility independently of labels. Shared form validation leaves deletion inventory unfiltered. | [Review](../tests/test_missing_notes.py), [visibility](../tests/test_gui_missing_notes.py), [form](../tests/test_gui_logic.py) |
| 24 | Actual confirmation paths cover stale previews, partial writes, errors and closing during delivery. Desktop and isolated install checks are available. | [Confirmation](../tests/test_gui_confirmation.py), [native job](../.github/workflows/native-tk.yml), [install check](../scripts/smoke_install.py) |
