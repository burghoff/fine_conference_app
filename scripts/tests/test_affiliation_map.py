"""Regression tests for build_affiliation_map.build().

PRIMARY GUARANTEE (test_map_unchanged): build() must reproduce
tests/golden/affiliations.expected.txt exactly. That file holds every
affiliation string of every conference with its short name, and doubles as the
test's input: the strings are its left column. This is what stops an anchor
edit made for one conference from silently changing the names another shows.

All the strings are shortened together, as one pool. Where conferences spell
one institution differently (an accent, a hyphen, capitals), build() keeps a
single spelling for the whole pool, so for those few the file can differ from
what a conference's own app shows — an app is built from its own strings only.

The other tests are cheap structural guards that catch whole-pipeline breakage
(an exception, an empty map, a non-string value) before you even look at a diff.
"""

from __future__ import annotations

import contextlib
import difflib
import io

import pytest

from conftest import expected_files, parse_expected, write_expected

FILES = expected_files()
POOLS = sorted(FILES)


def _build_quiet(builder, sources: list) -> dict[str, str]:
    """Run build() with its chatty stdout suppressed.

    build() is pure — it returns the mapping and writes no file — so this
    just silences the [affil] progress logging for clean test output. The text
    rendering used below comes from builder.render_text(), the same pure
    function the CLI uses.
    """
    with contextlib.redirect_stdout(io.StringIO()):
        return builder.build(sources)


def _sources(pool: str) -> list[str]:
    """The strings to shorten: the left column of the pool's expected file."""
    path = FILES[pool]
    assert path.exists(), (
        f"Missing {path.name} in {path.parent}. Add a conference's strings "
        f"with tests/add_affiliations.py to start it."
    )
    return list(parse_expected(path.read_text(encoding="utf-8")))


@pytest.mark.parametrize("pool", POOLS)
def test_map_unchanged(builder, pool, update_golden, promote_golden):
    """Byte-for-byte: the short names today == the expected file."""
    path = FILES[pool]
    actual = builder.render_text(_build_quiet(builder, _sources(pool)))
    expected = path.read_text(encoding="utf-8")

    if update_golden:
        if actual == expected:
            pytest.skip(f"{path.name} ({pool}) already current")
        if promote_golden:
            # --promote-golden: caller has already reviewed and wants the change
            # applied. Overwrite the file directly, no .new file, no diff.
            write_expected(path, actual)
            pytest.skip(f"promoted {path.name} ({pool})")
        # Plain --update-golden: never overwrite automatically — that would
        # defeat the safeguard. Write the new output to a sibling .new file
        # and print the diff. Promote by hand (replace .expected.txt with
        # .expected.new), or rerun with --promote-golden.
        new_path = path.with_suffix(".new")
        write_expected(new_path, actual)
        diff = "".join(difflib.unified_diff(
            expected.splitlines(keepends=True),
            actual.splitlines(keepends=True),
            fromfile=f"{path.name} (current)",
            tofile=f"{new_path.name} (proposed)",
            n=0,
        ))
        pytest.skip(
            f"{path.name} ({pool}) WOULD CHANGE — not overwritten.\n"
            f"Proposed output written to {new_path.name}. Diff:\n{diff}\n"
            f"If correct, replace {path.name} with {new_path.name} "
            f"(or rerun with --promote-golden to overwrite directly)."
        )

    if actual != expected:
        # A compact, line-level diff naming exactly which affiliations changed
        # short name — so a failure tells you the damage at a glance instead
        # of dumping thousands of lines.
        _assert_with_diff(path.name, expected, actual)


def _assert_with_diff(name: str, expected: str, actual: str):
    exp = parse_expected(expected)
    act = parse_expected(actual)

    changed = sorted(k for k in exp.keys() & act.keys() if exp[k] != act[k])
    removed = sorted(exp.keys() - act.keys())
    added = sorted(act.keys() - exp.keys())

    msgs = [f"Short names changed vs {name}:"]
    for k in changed[:40]:
        msgs.append(f"  CHANGED short name: {k!r}: {exp[k]!r} -> {act[k]!r}")
    for k in removed[:20]:
        msgs.append(f"  REMOVED raw key: {k!r} (was -> {exp[k]!r})")
    for k in added[:20]:
        msgs.append(f"  ADDED raw key:   {k!r} (-> {act[k]!r})")
    extra = (max(0, len(changed) - 40) + max(0, len(removed) - 20)
             + max(0, len(added) - 20))
    if extra:
        msgs.append(f"  …and {extra} more difference(s).")
    if not (changed or removed or added):
        msgs.append("  (the same names, written differently: line order or "
                    "line ends)")
    msgs.append(
        "If these changes are intentional and correct, regenerate the file\n"
        "with:\n"
        "    pytest tests/test_affiliation_map.py --update-golden\n"
        f"then review the printed diff and replace {name} with the .new file."
    )
    pytest.fail("\n".join(msgs), pytrace=False)


# ---- cheap structural guards (catch total breakage, not subtle regressions) --

@pytest.mark.parametrize("pool", POOLS)
def test_build_runs_and_is_wellformed(builder, pool):
    mapping = _build_quiet(builder, _sources(pool))
    assert isinstance(mapping, dict) and mapping, "build() returned empty/non-dict"
    assert all(isinstance(k, str) and isinstance(v, str)
               for k, v in mapping.items()), "non-string key or value in map"
    assert all(v.strip() for v in mapping.values()), "empty short label produced"


@pytest.mark.parametrize("pool", POOLS)
def test_build_is_deterministic(builder, pool):
    sources = _sources(pool)
    assert _build_quiet(builder, sources) == _build_quiet(builder, sources)
