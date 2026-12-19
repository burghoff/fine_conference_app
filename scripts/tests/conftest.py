"""Shared fixtures/helpers for the affiliation-map regression tests.

These tests guarantee that adding or tweaking anchors / the fallback shortener
never silently changes a short name the apps already show. The mechanism is
golden-master ("snapshot") testing: every affiliation string of every
conference is kept in one file, tests/golden/affiliations.expected.txt, one
``<raw string><TAB><short name>`` line each, and every run rebuilds the short
names from the file's own left column and compares the result byte-for-byte.

To intentionally accept a change (the diff has been reviewed and is correct),
regenerate the file with the --update-golden flag:

    pytest tests/test_affiliation_map.py --update-golden

This never overwrites the file: it writes the proposed output to
affiliations.expected.new beside it and prints the diff. Promote it by
replacing affiliations.expected.txt with affiliations.expected.new only after
the diff looks right.

Once the diff has been reviewed, --promote-golden overwrites
affiliations.expected.txt directly (no .new step, no diff). It bypasses the
safeguard, so use it only for changes already known to be correct.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

# tests/ lives next to build_affiliation_map.py. Adjust if your layout differs.
TESTS_DIR = Path(__file__).resolve().parent
REPO_DIR = TESTS_DIR.parent
GOLDEN_DIR = TESTS_DIR / "golden"
EXPECTED_NAME = "affiliations.expected.txt"
# The strings of conferences kept out of version control sit in a file of the
# same name in a gitignored `private/` directory, and are tested like the rest.
PRIVATE_DIRNAME = "private"


def pytest_addoption(parser):
    """Add flags so the expected file can be regenerated identically on any
    platform (no shell-specific environment-variable syntax)."""
    parser.addoption(
        "--update-golden",
        action="store_true",
        default=False,
        help="Propose a new affiliations.expected.txt: writes "
             "affiliations.expected.new and prints the diff instead of "
             "overwriting.",
    )
    parser.addoption(
        "--promote-golden",
        action="store_true",
        default=False,
        help="Like --update-golden, but overwrites affiliations.expected.txt "
             "directly (no .new step, no diff). Use only after you've "
             "already reviewed the changes — this skips the safeguard.",
    )


@pytest.fixture(scope="session")
def update_golden(request) -> bool:
    # --promote-golden implies --update-golden (both put the test in write mode);
    # the distinction is handled by the promote_golden fixture below.
    return bool(request.config.getoption("--update-golden")
                or request.config.getoption("--promote-golden"))


@pytest.fixture(scope="session")
def promote_golden(request) -> bool:
    return bool(request.config.getoption("--promote-golden"))


def _load_builder():
    """Import build_affiliation_map.py by path (it's a standalone script, not a
    package), the same way build_conference_app.py loads it at runtime."""
    path = REPO_DIR / "build_affiliation_map.py"
    spec = importlib.util.spec_from_file_location("build_affiliation_map", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


@pytest.fixture(scope="session")
def builder():
    return _load_builder()


def expected_files() -> dict[str, Path]:
    """The expected files to test, by a short name for each: the tracked one
    always (so that losing it fails loudly), the private one when present."""
    files = {"public": GOLDEN_DIR / EXPECTED_NAME}
    private = GOLDEN_DIR / PRIVATE_DIRNAME / EXPECTED_NAME
    if private.exists():
        files[PRIVATE_DIRNAME] = private
    return files


def parse_expected(text: str) -> dict[str, str]:
    """{raw string: short name} from an expected file's text."""
    rows = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        raw, _, short = line.partition("\t")
        rows[raw] = short
    return rows


def write_expected(path: Path, text: str) -> None:
    """Write with '\\n' line ends on every platform, so the file is the same
    bytes wherever it is regenerated."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


# The deterministic, diff-friendly text rendering used by the expected file
# (one 'raw<TAB>short' line per entry, sorted by raw key) lives in the module
# itself as build_affiliation_map.render_text(). Tests call that directly via the
# `builder` fixture, so there is no separate copy to drift out of sync here.
