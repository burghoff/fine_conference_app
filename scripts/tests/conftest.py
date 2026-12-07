"""Shared fixtures/helpers for the affiliation-map regression tests.

These tests guarantee that adding or tweaking anchors / the fallback shortener
for a new conference never silently changes the canonical affiliation map of an
already-shipped conference. The mechanism is golden-master ("snapshot") testing:
each known conference's full build() output is frozen on disk under
tests/golden/, and every run is compared byte-for-byte against it.

To intentionally accept a change (the diff has been reviewed and is correct),
regenerate the snapshots with the --update-golden flag:

    pytest tests/test_affiliation_map.py --update-golden

For a conference that has no golden yet, this writes one directly. For a
conference whose golden already exists, it never overwrites the file: it writes
the proposed output to <slug>.expected.new and prints the diff. Promote it by
replacing <slug>.expected.txt with <slug>.expected.new only after the diff looks
right.

Once the diffs have been reviewed, --promote-golden overwrites the
<slug>.expected.txt files directly (no .new step, no diff) — handy when several
conferences changed at once. It bypasses the safeguard, so use it only for
changes already known to be correct.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

# tests/ lives next to build_affiliation_map.py. Adjust if your layout differs.
TESTS_DIR = Path(__file__).resolve().parent
REPO_DIR = TESTS_DIR.parent
GOLDEN_DIR = TESTS_DIR / "golden"
FIXTURES_DIR = TESTS_DIR / "fixtures"
# Fixtures and goldens of conferences kept out of version control sit in a
# gitignored `private/` directory inside each of the two, and are found and
# tested like the rest.
PRIVATE_DIRNAME = "private"


def pytest_addoption(parser):
    """Add flags so snapshots can be regenerated identically on any platform
    (no shell-specific environment-variable syntax)."""
    parser.addoption(
        "--update-golden",
        action="store_true",
        default=False,
        help="Regenerate golden snapshots. Writes a new golden directly when "
             "none exists; for an existing golden, writes <slug>.expected.new "
             "and prints the diff instead of overwriting.",
    )
    parser.addoption(
        "--promote-golden",
        action="store_true",
        default=False,
        help="Like --update-golden, but overwrites existing <slug>.expected.txt "
             "files directly (no .new step, no diff). Use only after you've "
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


def discover_fixtures() -> list[str]:
    """Every conference we have a fixture for == every conference we must not
    regress. Returns the conference 'slug' (filename stem) for each fixture."""
    return sorted(p.stem.replace(".affiliation_sources", "")
                  for parent in (FIXTURES_DIR, FIXTURES_DIR / PRIVATE_DIRNAME)
                  for p in parent.glob("*.affiliation_sources.json"))


def fixture_path(slug: str) -> Path:
    """Where a conference's fixture is: fixtures/, or fixtures/private/."""
    name = f"{slug}.affiliation_sources.json"
    private = FIXTURES_DIR / PRIVATE_DIRNAME / name
    return private if private.exists() else FIXTURES_DIR / name


def golden_path(slug: str) -> Path:
    """Where a conference's golden snapshot belongs: beside the others, or in
    golden/private/ when its fixture is a private one."""
    parent = GOLDEN_DIR
    if fixture_path(slug).parent.name == PRIVATE_DIRNAME:
        parent = GOLDEN_DIR / PRIVATE_DIRNAME
    return parent / f"{slug}.expected.txt"


def load_affiliation_sources(slug: str) -> list:
    """Load the trimmed affiliation_sources list for one conference. build()
    accepts either the whole JSON or just this list, so the fixture only needs
    to carry this list — not the multi-MB full conference_data.json."""
    return json.loads(fixture_path(slug).read_text(encoding="utf-8"))


# The deterministic, diff-friendly text rendering used by the golden snapshots
# (one 'raw<TAB>short' line per entry, sorted by raw key) lives in the module
# itself as build_affiliation_map.render_text(). Tests call that directly via the
# `builder` fixture, so there is no separate copy to drift out of sync here.
