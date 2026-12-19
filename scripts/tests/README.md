# Affiliation-map regression tests

These tests protect the short affiliation names the built apps already show
from silent changes when anchors or the fallback shortener get added or tweaked
for a new conference.

## How it works

`build_affiliation_map.build(sources)` is a pure, deterministic function from a
flat list of raw affiliation strings to a `{raw_string -> short_label}` dict.
One file, `tests/golden/affiliations.expected.txt`, holds every affiliation
string of every conference with its short name, one `raw<TAB>short` line each.
Each run shortens the file's left column and asserts the result reproduces the
file byte-for-byte. Any unintended change fails the test with a readable,
line-level diff (e.g. `'Würzburg' -> 'GENERIC_UNI'`).

All the strings are shortened together, as one pool, while an app is built
from its own conference's strings only. A second test keeps the two in step:
every string, shortened on its own, must get the name it has in the file, so a
name never depends on which other strings are there.

That test fails when programs spell one institution differently (an accent, a
hyphen, capitals) and nothing says which spelling to keep. Settle it by adding
the spelling to `_SPELLINGS` in `build_affiliation_map.py`, or by giving the
institution an anchor. Every app then shows that one spelling.

## Layout

```
build_affiliation_map.py          # the module under test (imported by path)
tests/
  conftest.py                     # helpers and the --update-golden flags
  test_affiliation_map.py         # the tests
  add_affiliations.py             # add a conference's strings to the file
  golden/affiliations.expected.txt          # every string and its short name
  golden/private/affiliations.expected.txt  # the same, for conferences kept
                                            # under conferences/private/
                                            # (gitignored)
```

## Running

```
pytest tests/test_affiliation_map.py
```

This must be green before shipping a build.

## Adding a new conference

1. Add its strings from the processor's full JSON:
   ```
   python tests/add_affiliations.py ../conferences/<slug>/builder/conference_data.json
   ```
   Strings the file does not have yet are added with the short names `build()`
   gives them today. Lines already in the file are left as they are.
2. Glance over the added lines (the file's diff) to confirm the names look
   right, and run the test. Those strings are now protected.

Run the same command again whenever the program's strings change. Strings a
program no longer has stay in the file, where they do no harm.

## Intentionally changing short names

A change that is wanted — say a new anchor that correctly shortens a string that
used to fall through — will also fail the test. Ask for a proposal:

```
pytest tests/test_affiliation_map.py --update-golden
```

This never overwrites the file. It writes the proposed output to
`tests/golden/affiliations.expected.new` and prints a unified diff, leaving
`affiliations.expected.txt` untouched. After the diff looks correct, promote it
by replacing `affiliations.expected.txt` with `affiliations.expected.new`.

### Skipping the review step

Once the diff has already been reviewed (or the change is trivially correct),
`--promote-golden` overwrites `affiliations.expected.txt` directly — no `.new`
file, no diff:

```
pytest tests/test_affiliation_map.py --promote-golden
```

This bypasses the safeguard, so use it only when the changes are already known to
be correct. Plain `--update-golden` remains the default for anything you haven't
eyeballed yet, since it keeps the original file intact until you promote.


## Other tests in this directory

`test_item_ids.py` checks `item_ids.py`, which keeps the ids the built app gives
sessions and talks steady from one build of a conference to the next: a
placeholder title announced, a typo fixed, a talk moved, items added or removed.
Its programs are invented, so it needs no fixture or golden file:

```bash
pytest tests/test_item_ids.py
```

`test_title_case.py` checks `title_case.py`, which turns the titles a program
prints in ALL CAPS into Title Case: roman numerals stay capital while words
that merely start like one do not, acronyms get the casing the program's own
text gives them, and an institution's name cannot put an ordinary word in
capitals. It also checks that the builder defines no module-level name twice.
Its titles are invented:

```bash
pytest tests/test_title_case.py
```
