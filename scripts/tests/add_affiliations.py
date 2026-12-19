"""Add a conference's affiliation strings to the regression test's file.

tests/golden/affiliations.expected.txt holds every affiliation string of every
conference with its short name, one ``<raw string><TAB><short name>`` line
each. This adds the strings of one more program that the file does not have
yet, each with the short name build_affiliation_map.build() gives it today.
Lines already in the file are left exactly as they are.

Usage:
    python tests/add_affiliations.py ../conferences/<slug>/builder/conference_data.json

Then read the added lines (the file's diff) to see that the names look right,
and run the test:
    pytest tests/test_affiliation_map.py

A conference kept under conferences/private/ is added to
tests/golden/private/affiliations.expected.txt instead, which is gitignored.
Run it again whenever the program's strings change; strings a program no
longer has stay in the file, where they do no harm.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
GOLDEN_DIR = TESTS_DIR / "golden"
EXPECTED_NAME = "affiliations.expected.txt"


def is_private(path: Path) -> bool:
    """True for a program in its place under conferences/private/:
    conferences/private/<slug>/builder/conference_data.json."""
    path = path.resolve()
    return (path.name == "conference_data.json"
            and path.parent.name == "builder"
            and path.parent.parent.parent.name == "private")


def load_builder():
    """Import build_affiliation_map.py by path, as the tests do."""
    spec = importlib.util.spec_from_file_location(
        "build_affiliation_map", TESTS_DIR.parent / "build_affiliation_map.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def parse(text: str) -> dict[str, str]:
    rows = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        raw, _, short = line.partition("\t")
        rows[raw] = short
    return rows


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("data_json", type=Path,
                    help="A full conference_data.json from the processor.")
    ap.add_argument("--private", action="store_true",
                    help="Add to the gitignored private file. Implied for a "
                         "program under conferences/private/.")
    args = ap.parse_args()

    data = json.loads(args.data_json.read_text(encoding="utf-8"))
    src = data.get("affiliation_sources") if isinstance(data, dict) else data
    if src is None:
        raise SystemExit(f"{args.data_json} has no 'affiliation_sources' list")

    private = args.private or is_private(args.data_json)
    out = (GOLDEN_DIR / "private" if private else GOLDEN_DIR) / EXPECTED_NAME
    have = parse(out.read_text(encoding="utf-8")) if out.exists() else {}

    builder = load_builder()
    with contextlib.redirect_stdout(io.StringIO()):
        built = parse(builder.render_text(
            builder.build(list(have) + list(src))))

    added = {raw: short for raw, short in built.items() if raw not in have}
    if not added:
        print(f"nothing to add: {out.name} already has all of this "
              f"program's strings")
        return
    merged = {**added, **have}          # lines already there stay as they are
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write("".join(f"{raw}\t{merged[raw]}\n" for raw in sorted(merged)))
    print(f"added {len(added)} string(s) to {out}  ({len(merged)} in all)")

    moved = sum(1 for raw in have if built[raw] != have[raw])
    if moved:
        print(f"note: with these strings in, {moved} name(s) already in the "
              f"file would come out differently (one institution, spelled "
              f"another way here). The test names them; settle each "
              f"spelling in _SPELLINGS (build_affiliation_map.py).")
    print("now read the added lines, then run:  "
          "pytest tests/test_affiliation_map.py")


if __name__ == "__main__":
    main()
