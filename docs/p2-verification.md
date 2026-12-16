# P2 verification

These are local measurements on macOS with Python 3.15.3. The baseline includes
the earlier P1 changes. The final run includes the P3 and audit review changes.
The timing probes used temporary files and an in-memory
Anki transport. They exclude live Anki and network latency.

## Request size and retained data

The [batch tests](../tests/test_anki_batches.py) exercise both the item and byte
limits. The measurements used `word0` through `word9999`, one `definition` tag
and 512 ASCII `x` characters per back. The transport recorded the encoded length
of each parameter object and cleared its call history. Peak values come from
`tracemalloc` started after generating inputs.

| Workload | Before | After |
| --- | ---: | ---: |
| One-card preview against 10,000 notes, peak bytes | 10,463,677 | 824,607 |
| Preview `notesInfo` calls | 40 × 250 IDs | 40 × 250 IDs |
| Preview `cardsInfo` calls | 40 × 250 IDs | 1 × 1 ID |
| 10,000 additions, calls per action for `canAddNotes` and `addNotes` | 1 × 10,000 | 40 × 250 |
| Largest parameter object for either action, bytes | 6,658,901 | 166,511 |
| Addition pass including the fake collection, peak bytes | 24,346,040 | 17,302,944 |

The preview retained one matching front. The largest complete request was
166,562 bytes including the JSON envelope. Building write payloads one batch
at a time reduced peak memory for creating the full fake collection by 29%.
The addition measurement used the sync engine without local record persistence.

## Scaling and output checks

These are median milliseconds over five trials. Confirmation used two cards per
note and every ID selected. SHA-256 digests of the confirmation text matched the
baseline at both sizes. The dense line repeated a backtick-delimited `x` and a
space for each span.

| Operation | Items | Before, ms | After, ms |
| --- | ---: | ---: | ---: |
| Deletion confirmation | 5,000 | 95.61 | 2.15 |
| Deletion confirmation | 10,000 | 365.56 | 4.15 |
| Body cleanup | 1,000 / 2,000 / 4,000 | 7.99 / 22.63 / 92.72 | 2.20 / 4.55 / 9.34 |
| Inline HTML | 1,000 / 2,000 / 4,000 | 6.27 / 26.71 / 92.98 | 0.75 / 1.50 / 2.98 |

For 2,000 short notes in 20 folders with a noun label, definition, list item
and tag, median Find Tags time over three trials fell from 54.59 to 47.79 ms.
HTML scanning fell from 103.80 to 86.71 ms. A separate end-to-end check
exported 2,000 cards. After seeding, a repeat sync reported 2,000 unchanged
notes and made zero writes. Missing-note review found zero eligible deletions.

## Configured-front behavior

The [recorded-response regression](../tests/test_sync_safety.py) uses the
installed AnkiConnect legacy dispatcher and an isolated Anki 26.9.3 collection
as its source. With Back first, the four creation checks returned true for a
changed Back on an existing Front, false for an empty Back, false for a Back
already used in another deck and true for a fresh note. The planner resolves
the exact Front match independently of those answers.

In the same isolated setup, a field search for `Case` also found `case`, and
`a_b` also found `axb`. The app therefore pages through the deck and note type
candidates and uses exact local front comparisons. Repeating the bundled note
type install and preset application produced no further writes.
