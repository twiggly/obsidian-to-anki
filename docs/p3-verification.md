# P3 verification

## TSV import

I used the [three-row export fixture](../tests/test_tsv_import.py) with the
Anki 26.09.3 importer on macOS. Each import used a fresh temporary collection
and the Basic note type. I selected Tab and mapped columns 1, 2 and 3 to Front,
Back and Tags. I enabled HTML only for the HTML export.

The original HTML export appeared to import three notes. Checking the actual
card questions exposed two errors. Anki skipped the line beginning with
`#Term` and treated the second line of the back as a new front. It also
interpreted the literal markup in the third title.

Both corrected exports produced three notes and three cards. I checked the
text of the rendered questions and the tags on each imported note.

| Front in both imports | Tags |
| --- | --- |
| `#Term` | `definition`, `topic` |
| `A` followed by a tab and `"B" 東京` | `café` |
| `<em>literal</em> & &lt;` | `definition` |

## Repeat sync

A temporary vault held 2,000 Markdown files in 20 folders. I synced them
twice with the [simulated Anki transport](../tests/test_anki_tracking.py),
local tracking enabled, update mode and TSV export off. On the repeat, all
2,000 notes were unchanged and the transport received no write requests.

The external timer around delivery and the recorded full sync call both
measured 0.0997 seconds to four decimal places. Preflight took 0.0836 seconds
and tracking took 0.0156 seconds. Scan time was reported separately.
These local measurements exclude network latency. The [reporting tests](../tests/test_reporting.py)
use controlled clocks and a note that generates two cards.

## GUI and installed command

- `make check` runs the headless [preview confirmation tests](../tests/test_gui_confirmation.py),
  including stale targets, partial additions and closing during a write.
- `make test-native` also opens real Tk windows. I ran it on macOS with Python
  3.15.3. The native confirmation tests use the preview button, check the
  error shown after the target changes and verify that a 500-line preflight
  error still leaves the TSV-only button accessible.
- `make smoke-install` installs the package in a temporary environment, removes
  the build source, then checks command help and a one-row export.
