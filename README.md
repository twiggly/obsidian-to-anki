# Obsidian to Anki

Convert Obsidian notes matching one or more selected tags into an Anki-importable TSV file or sync them directly to Anki.

The project supports:

- a command-line workflow
- a desktop Tkinter UI
- optional direct sync to Anki through [AnkiConnect](https://github.com/FooSoft/anki-connect)
- duplicate handling for same-front notes
- both TSV export and direct Anki sync in the same run
- local sync records and confirmation-based review of missing source notes

## Install

This project requires Python 3.15 or newer and only uses the Python standard library
at runtime. The desktop UI also requires Tkinter support in your Python installation.

```bash
python3.15 -m pip install .
```

That installs a console script named `obsidian-to-anki`.

## Usage

### GUI

Open the desktop UI:

```bash
obsidian-to-anki
```

or:

```bash
python3.15 main.py
```

or, using the package entrypoint directly:

```bash
python3.15 -m obsidian_to_anki
```

The GUI flow is:

1. choose a vault
2. optionally turn on TSV export and choose an output file
3. select one or more tags to match
4. optionally limit the scan to specific folders
5. preview the first matching cards before exporting or syncing, unless duplicate handling is set to `error` and duplicates must be resolved first

When direct Anki sync is enabled in the GUI:

- the connection indicator checks AnkiConnect automatically
- the deck and note type dropdowns populate from AnkiConnect
- existing notes can be skipped or updated
- `Review Missing Notes...` reviews tracked notes separately; ordinary sync never deletes notes
- `Install 'Term & Definition' Note Type` installs or updates the bundled `Term & Definition (Obsidian)` note type with forward and reverse cards
- `Apply Recommended Deck Settings` creates or updates a dedicated deck preset for the selected deck
- preview warns if Anki is unavailable or the recommended note type is not selected, but still opens so you can inspect cards
- the last-used GUI settings are restored the next time you open the app
- the status area keeps a compact summary by default, with expandable details

Current GUI defaults:

- `Output TSV` starts turned off
- `Flatten note links` starts turned off
- note bodies that clean down to empty content are skipped automatically

### CLI

Export notes from a vault into a TSV file:

```bash
obsidian-to-anki --vault /path/to/vault --output /path/to/obsidian-to-anki.tsv
```

Useful options:

- `--tag`: match a tag other than `definition`
- `--html`: render the card back as simple HTML
- `--italicize-quoted-text`: italicize quoted text when `--html` is enabled
- `--preserve-note-links`: keep Obsidian and Markdown note-link syntax instead of flattening links to plain text
- note bodies that clean down to empty content are skipped automatically
- `--include-folder`: repeat to include one or more folders inside the vault
- `--duplicate-handling`: choose how to handle duplicate card fronts: `skip`, `suffix`, or `error`
- `--anki`: sync matching notes directly to Anki via AnkiConnect
- `--anki-deck`: choose the Anki deck for direct sync
- `--anki-note-type`: choose the Anki note type for direct sync
- `--anki-existing-notes`: choose whether existing Anki notes are `skip`ped or `update`d

Example:

```bash
obsidian-to-anki \
  --vault /path/to/vault \
  --output /path/to/obsidian-to-anki.tsv \
  --html \
  --duplicate-handling suffix \
  --italicize-quoted-text \
  --include-folder Lexicon \
  --include-folder Study
```

Direct sync without writing a TSV file:

```bash
obsidian-to-anki \
  --vault /path/to/vault \
  --anki \
  --anki-deck Lexicon \
  --anki-note-type Basic
```

You can also combine both destinations in one run by providing `--output` and `--anki` together.

When a run has duplicate-front resolutions or skipped/updated Anki notes, the app prints those details in the GUI status log or directly in the CLI output after the summary.

## Duplicate Handling

When multiple matching notes would produce the same card front, you can choose a strategy:

- `skip`: keep only the first matching note for each front
- `suffix`: keep all cards and append a folder-based suffix to duplicate fronts
- `error`: stop immediately if duplicate fronts are found

Examples with `suffix`:

- `Term` becomes `Term (Lexicon)`
- `Term` becomes `Term (Study)`

## Anki Sync

Direct sync uses [AnkiConnect](https://github.com/FooSoft/anki-connect). In both the CLI and GUI you can:

- pick a deck and note type
- choose how existing notes are handled:
  - `skip`: leave existing Anki notes unchanged
  - `update`: update matching Anki notes instead of skipping them

In the GUI, deck and note type choices are loaded from AnkiConnect and the app auto-selects front and back fields from the available field list. In the CLI, you can still specify the front and back fields explicitly.

Matching existing notes are identified by the selected note type and the configured front field value.

### Local Tracking and Missing Notes

Direct sync from either the GUI or CLI automatically records notes **created by
this app** in `~/.obsidian-to-anki-sync.json`. Updating or skipping an existing
Anki note does not automatically adopt it. TSV export and preview do not create
tracking records.

Records associate an Anki note ID with its vault, source path, note type, fields,
and verified Anki content. They are scoped to the connection URL, active Anki
profile, and collection-media location. They do not modify your Obsidian files
or add fields or tags to Anki. Back up this JSON file if you want to preserve the
bindings; `Reset Settings` does not remove it. Losing the file leaves existing
Anki notes unmanaged, not eligible for deletion.

To include an existing collection:

1. Open Anki, select the vault, deck, and note type, and enable direct sync.
2. Choose `Review Missing Notes...`, then `Link Existing Notes...`.
3. Use the same tags, folders, and formatting as your normal sync. Only unique,
   exact rendered front/back matches are offered; already tracked, differing,
   and ambiguous notes are excluded.
4. Select the mappings you want to keep and confirm. Linking only saves local
   bindings; it does not change Anki or Obsidian.

Link while the source files still exist. The app cannot safely reconstruct a
deleted file's ownership from an untracked Anki front alone.

Missing-note review checks source paths throughout the selected vault, without
the export tag/folder filters. Removing a tag, changing filters, or emptying a
note does not make it missing. Hidden folders such as `.trash` remain excluded.
Access errors stop review; existing unsupported or unreadable sources are never
treated as proof of deletion.

The review lists missing sources and protected notes for the selected deck and
note type, with their source paths, note IDs, content, and total card counts.
Notes changed in Anki since their last confirmed record and conflicting source
bindings are protected. Nothing is selected initially. Unselected notes stay
tracked and appear again later.

On opening or refreshing the review, the existing vault inventory is also used
to suggest files with the exact same filename (including case and extension).
`Source file not found` means there are no matching filenames elsewhere;
`Possible moved source (1 match)` or `Possible moved sources (N matches)` means
there are possible locations to check. Candidate paths appear in the details.
These are **filename hints, not proof of a move**: contents are not compared and
renamed files will not match. Protection messages still take priority for notes
with changed Anki content or conflicting bindings. No extra search runs during
ordinary sync, and no binding is changed automatically.

For one selected note with one suggested path, `Update Source...` opens the
old/new-path confirmation directly. Use `Choose Another...` in that confirmation
to choose a different suggestion or `Browse Manually...` for a renamed file.
With zero or multiple suggestions, `Locate Source...` opens the chooser first,
with nothing selected. Every route requires explicit confirmation; Cancel is
the default.

Select several notes to use `Update Sources...`. Every selected note must still
exist in Anki and have exactly one suggested path, with a different destination
for each note. Mixed or conflicting selections are disabled, with the blocking
notes explained in the details panel; no qualifying subset is updated silently.
The scrollable confirmation lists every word, note ID, and old/new path.
To change one destination, cancel and locate that note separately.

Updates validate every destination as a readable UTF-8 Markdown file inside the
vault, recheck the review, and save all selected bindings together or none.
Refresh the review to update suggestions. Filename matches remain suggestions,
not proof of a move, even when only one match exists. Updating a source changes
only its local binding and clears its binding-conflict flag; it preserves Anki
content, review history, and protection for notes changed in Anki. **Normal
sync still matches front text, not tracked IDs.** If the word was renamed, adjust
its Anki front manually to match before syncing again. Moving the entire vault
or changing the collection location does not automatically transfer old bindings.

`Delete Selected...` opens a scrollable confirmation listing every selected note
and its affected cards. Cancel is the default. When selected notes have possible
source matches, the confirmation lists their paths and requires an unchecked
acknowledgement that you reviewed those files and still want to delete the notes.
If every recorded source path in scope is missing, files may have moved or cloud
storage may be unavailable; check the vault and type `DELETE` to proceed.
Both requirements apply when both conditions are present.
Deletion removes **all cards belonging to each selected Anki note**, including
reverse cards and cards in other decks. This app cannot undo deletion; keep an
Anki backup. There is no automatic cleanup or CLI deletion command.

Before deleting, the app rechecks sources and candidate paths, the collection, local records, note
contents, and card/deck membership. Changed reviews must be refreshed and
confirmed again. Do not switch Anki profiles during an operation: filesystem
and Anki checks are not one atomic transaction. Uncertain requests are never
automatically retried; only verified deletions are removed from the local record.

Tracking warnings appear in the GUI status/details and CLI output. Successful
Anki writes may still have occurred when recording them fails. Corrupt or
unsupported records are not overwritten, and cleanup is unavailable until they
are resolved. Concurrent sync, linking, source updates, and deletion operations are blocked by
`~/.obsidian-to-anki-sync.json.lock`. If a process crashes, close all app and CLI
instances before removing that lock file, then reopen the review.

## Note Format

The typical note style for this project is:

- the filename becomes the card front
- the note body becomes the card back
- a trailing `#definition` tag includes the note in export

Example note file: `confab.md`

```text
noun
an informal private conversation or discussion
- a meeting or conference of members of a particular group

verb
engage in informal private conversation

#definition
```

This exports roughly as:

- Front: `confab`
- Back: the note body without the trailing tag
- Tags: `definition`

The exporter also supports:

- frontmatter tags
- HTML comments being ignored for tag detection
- markdown link fragments like `[link](#heading)` not counting as tags
- Obsidian wikilink heading fragments like `[[#heading|label]]` not counting as tags
- markdown and Obsidian note links being flattened to readable text by default in the CLI, with a GUI toggle to turn link flattening on when you want it
- note bodies that clean down to empty content being skipped automatically
- UTF-8 BOM-prefixed notes
- dot-prefixed vault folders and files like `.obsidian/`, `.trash/`, and `.Hidden.md` being ignored during scans

### Scan Errors

Both card previews and Find Tags stop if a folder or Markdown file within the scan
scope cannot be read, or if a note is not valid UTF-8 text. The error identifies
the affected path and reason; an inaccessible vault is not reported as empty.
Check access permissions for denied reads, or save incorrectly encoded notes as
UTF-8, then retry.

Failed scans do not return partial results or start TSV export or Anki sync.
The CLI reports the error and exits with status `1`; the GUI displays it in the
status area, details log, and an error dialog. Hidden entries and folders outside
the selected folder filters are excluded before reading. A readable vault with
no matching notes still completes normally.

## HTML Rendering

When `--html` is enabled, the exporter converts simple note formatting into lightweight HTML suitable for Anki.

Dictionary-style part-of-speech headings such as these are recognized:

- `noun`
- `noun (ARCHAIC)`
- `verb`
- `combining form`
- `proper noun`
- `mass noun`
- `auxiliary verb`

These render into HTML sections with the following classes:

- `.dictionary-entry`
- `.pos`
- `.gloss`

That means you can style Anki cards with CSS like:

```css
.back .dictionary-entry {
  margin: 0 0 0.9em 0;
  padding-left: 0.8em;
  border-left: 3px solid #b8b1a6;
}

.back .pos {
  font-size: 0.68em;
  font-weight: 700;
  letter-spacing: 0.08em;
  text-transform: uppercase;
}

.back .gloss {
  margin: 0 0 0.28em 0;
}
```

## Project Layout

The app code now lives in the `obsidian_to_anki/` package, with:

- `obsidian_to_anki/__main__.py` for `python3.15 -m obsidian_to_anki`
- a small top-level `main.py` compatibility wrapper for `python3.15 main.py`

Key modules inside `obsidian_to_anki/`:

- `cli.py`: command-line argument parsing and entrypoint
- `anki/`: direct AnkiConnect client, catalog, existing-note lookup, and sync engine
- `anki_sync.py`: compatibility facade for the `anki/` subpackage
- `delivery.py`: shared export and sync orchestration
- `sync_record.py`: validated, atomic local tracking records and operation locking
- `missing_notes.py`: read-only review, explicit linking, and confirmed deletion
- `scanner.py`: compatibility facade for note scanning helpers
- `scan_filters.py`: vault path and folder filtering logic
- `note_parser.py`: frontmatter and tag extraction
- `scanner_engine.py`: card scanning and duplicate-front summaries
- `rendering.py`: compatibility facade for rendering helpers
- `body_cleanup.py`: note-body cleanup before export
- `html_render.py`: HTML rendering and dictionary-entry formatting
- `preview_render.py`: preview text conversion and preview widget population
- `gui/`: GUI controller, view, widget, task, and settings modules
- `gui_*.py`: compatibility facades for the `gui/` subpackage
- `reporting.py`: shared completion messages, timings, and post-run duplicate and sync reporting

The test suite now lives in the `tests/` package.

## Tests

Run the full test suite with:

```bash
make test
```

or:

```bash
python3.15 -m unittest discover -s tests -v
```

The ordinary suite does not open windows or contact Anki. On a desktop with
Tkinter, you can also run the opt-in native missing-note review smoke test:

```bash
OBSIDIAN_TK_SMOKE=1 python3.15 -m unittest tests.test_gui_missing_notes.MissingNotesTkSmokeTests -v
```

It uses temporary settings/records and mocked Anki responses, including for the
typed deletion confirmation. No real Anki notes are changed.

## Development Checks

Install the optional development tools in a virtual environment, using Python 3.15
or newer:

```bash
python3.15 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
```

Run all checks before submitting changes:

```bash
make check
```

This runs Ruff lint checks, verifies formatting, and runs the unit tests. Ruff targets
Python 3.15 and formats to a 100-character line length. Use `make lint` or
`make format-check` for individual checks, and `make format` to apply formatting.
The app and `make test` do not require Ruff.

The development dependency pins Ruff to `0.17.1` so local and GitHub installations
use the same version. Rerun the development install command above to align an
existing environment with the pin. To update Ruff, change the pin in
`pyproject.toml`, reinstall the development dependencies, and run `make check`
before committing the update.

All Python-based Make targets prefer an executable `.venv/bin/python` when present
and otherwise use `python3.15` from your PATH. You do not need to activate the virtual
environment. An explicit `PYTHON` environment variable or command-line assignment
overrides this selection, for example `make test PYTHON=python3.15`. Make does not
install development tools automatically.

### Automatic GitHub Checks

The Checks workflow runs on pull requests targeting `main`, pushes to `main`, and
manual runs from GitHub Actions. It runs a single `make check` job on macOS with
Python 3.15, matching the project's main development setup. The job installs the
optional development dependencies and explicitly uses the selected Python version.

After installation, the job runs `obsidian-to-anki --help` from the runner's
temporary directory, outside the checkout. This checks that the installed command
and its imports work without relying on the source directory; it does not open
the GUI or contact Anki.

These checks run the existing test suite without opening GUI windows or contacting
a live Anki instance. They do not replace a manual GUI smoke test. Superseded
workflow runs are cancelled automatically.

The GitHub repository separately protects `main` by requiring
`Checks (macOS, Python 3.15)` from GitHub Actions before merging, including for
administrators. No approving reviewer is required. This is a repository setting,
not something enabled by cloning the code. If the CI job is renamed, update the
required check in the branch protection settings too.

## Branch and PR Workflow

For a lightweight GitHub workflow from this repo:

```bash
make sync-main
make branch NAME=improve-sync-copy
```

Make your changes, run the checks, and review and commit the files you intend to
include before opening a draft PR:

```bash
make check
git diff
git status --short
git add <changed-files>
git diff --cached
git commit -m "Describe the change"
make pr
```

What these do:

- `make sync-main`: switch to `main` and fast-forward from `origin/main`
- `make branch NAME=...`: create and switch to `codex/...`; refuses to run unless
  you are on `main`, so a new feature does not accidentally include another feature
- `make pr`: run lint, formatting checks, and tests, then push the current branch
  and create a draft PR targeting `main` with an automatic title and the shared
  checklist, or show the existing open PR's link. Repeated runs preserve its title,
  description, checklist, and draft/ready status. Only open PRs from the same
  repository and branch targeting `main` are reused. A clean working tree,
  including no untracked files, is required so the checked code matches the commit
  being pushed. Uncommitted changes, a failed Git status check, a missing checklist
  template, a failed code check, or a failed PR lookup prevent both the push and
  PR creation
- `make finish BRANCH=codex/...`: fetch and prune remote references, fast-forward
  local `main`, and delete only the named local branch after verifying all of its
  commits are in `origin/main`. It refuses uncommitted changes, deletion of `main`,
  unmerged branches, and local `main` commits absent from `origin/main`. It never
  force-deletes branches or discards changes

`git add <changed-files>` means the specific files you want in the commit. Commit
or stash unfinished changes before using `make pr`; ignored files such as `.venv`
do not block it. These helpers never commit, stash, or discard changes for you.

Install the optional development tools before using `make pr`. It still requires
GitHub CLI (`gh`) and a feature branch rather than `main`.

After committing more changes on a branch with an open PR, run `make pr` again to
check and push them without creating another PR. A failed GitHub lookup stops the
command rather than being mistaken for "no open PR".

Before marking a draft ready, fill in its summary and verification checklist.
Record relevant manual GUI checks, or mark them not applicable for changes that
do not affect the GUI. The template is `.github/pull_request_template.md`;
GitHub also uses it for browser-created PRs once it is on the default branch.

Automatic deletion of merged branches is enabled in the GitHub repository
settings. It removes merged branches on GitHub, not local branches. After a merge,
finish local cleanup from the merged branch or `main`:

```bash
make finish BRANCH=codex/your-merged-branch
```

This only needs Git, not GitHub CLI or the development dependencies. If fetching,
switching to `main`, or updating `main` fails, the branch is not deleted. A branch
checked out in another worktree is not deleted either. Squash or rebase merges
may leave different commits on the original branch; cleanup deliberately refuses
these when it cannot confirm ancestry. Inspect them manually instead of forcing
deletion. The helper does not merge PRs or delete any remote branches.

If you just want to see the available helper commands:

```bash
make help
```
