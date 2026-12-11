"""Make a trimmed test fixture from a full conference_data.json.

build_affiliation_map.build() reads ONLY the 'affiliation_sources' list, so a
fixture needs nothing else. This extracts just that list, keeping fixtures tiny
(KBs, not MBs) and the test surface honest.

Usage:
    python tests/make_fixture.py ../conferences/cleo2025/builder/conference_data.json
    python tests/make_fixture.py path/to/some_program.json --slug cleo2025

Then freeze its golden snapshot:
    pytest -k <slug> --update-golden
This creates tests/fixtures/<slug>.affiliation_sources.json (here) and
tests/golden/<slug>.expected.txt (on the first --update-golden run).

A conference kept under conferences/private/ gets its fixture in
tests/fixtures/private/ and its golden in tests/golden/private/, both of which
are gitignored.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


def conference_dir(path: Path) -> Path | None:
    """The conference's directory, for a program in its place:
    conferences/<slug>/builder/conference_data.json. None for any other file."""
    path = path.resolve()
    if path.name == "conference_data.json" and path.parent.name == "builder":
        return path.parent.parent
    return None


def slug_from_filename(path: Path) -> str:
    """The conference a program belongs to: the directory it is kept under
    or, for a file kept elsewhere, the part of its name after
    'conference_data_' (else the whole name)."""
    folder = conference_dir(path)
    if folder is not None:
        return folder.name
    stem = path.stem
    m = re.match(r"conference_data_(.+)", stem)
    return (m.group(1) if m else stem)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("data_json", type=Path,
                    help="A full conference_data.json from the processor.")
    ap.add_argument("--slug", default=None,
                    help="Conference id used for fixture/golden filenames. "
                         "Defaults to the name of the conference's "
                         "directory.")
    args = ap.parse_args()

    data = json.loads(args.data_json.read_text(encoding="utf-8"))
    src = data.get("affiliation_sources")
    if src is None:
        src = data  # builder accepts the bare list too
    # affiliation_sources is a single flat list of raw affiliation strings.
    trimmed = sorted({s.strip() for s in src if s and s.strip()})

    slug = args.slug or slug_from_filename(args.data_json)
    # conferences/private/<slug>/builder/conference_data.json -> a private fixture
    folder = conference_dir(args.data_json)
    private = folder is not None and folder.parent.name == "private"
    fixtures_dir = FIXTURES_DIR / "private" if private else FIXTURES_DIR
    fixtures_dir.mkdir(parents=True, exist_ok=True)
    out = fixtures_dir / f"{slug}.affiliation_sources.json"
    out.write_text(json.dumps(trimmed, ensure_ascii=False, indent=1) + "\n",
                   encoding="utf-8")
    print(f"wrote {out}  ({len(trimmed)} strings)")
    print(f"now run:  pytest -k {slug} --update-golden")


if __name__ == "__main__":
    main()
