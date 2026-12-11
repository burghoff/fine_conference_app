"""Tests for what make_app.py remembers between builds: the hashes by which it
tells that a conference's data and its processor are as they were, so that
the processor need not be run again. And for where it keeps a conference's
files, and how it moves one kept in the earlier layout.

Run from scripts/:  pytest tests/test_make_app.py
"""

from __future__ import annotations

import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import make_app          # noqa: E402


def test_processor_hash_follows_its_contents_not_its_line_ends(tmp_path):
    p = tmp_path / "process_program.py"
    p.write_bytes(b"A = 1\nB = 2\n")
    first = make_app._hash_processor(p)
    p.write_bytes(b"A = 1\r\nB = 2\r\n")
    assert make_app._hash_processor(p) == first
    p.write_bytes(b"A = 1\nB = 3\n")
    assert make_app._hash_processor(p) != first


def test_stored_hashes_come_back_as_written(tmp_path):
    data = tmp_path / "data"
    assert make_app._read_stored_hash(data) == (None, None)
    make_app._write_stored_hash(data, "d" * 64, "p" * 64)
    assert make_app._read_stored_hash(data) == ("d" * 64, "p" * 64)
    # The stored file is not part of what it describes.
    before = make_app._hash_data_dir(data)
    make_app._write_stored_hash(data, "e" * 64, "q" * 64)
    assert make_app._hash_data_dir(data) == before


def test_a_file_from_before_the_processor_was_hashed(tmp_path):
    """It holds the data hash alone, so whether the processor has changed is
    not known, and the build runs it."""
    (tmp_path / make_app.DATA_HASH_NAME).write_text("d" * 64 + "\n", encoding="utf-8")
    assert make_app._read_stored_hash(tmp_path) == ("d" * 64, None)
    (tmp_path / make_app.DATA_HASH_NAME).write_text("", encoding="utf-8")
    assert make_app._read_stored_hash(tmp_path) == (None, None)


def _old_layout(folder, slug="x2027"):
    """A conference as it was kept before builder/: everything in its own
    directory, with the conference in the names."""
    d = folder / slug
    (d / "data").mkdir(parents=True)
    (d / "data" / "program.pdf").write_bytes(b"%PDF")
    (d / ".chrome_profile").mkdir()
    (d / ".chrome_profile" / "state").write_text("signed in", encoding="utf-8")
    (d / "__pycache__").mkdir()
    for name, text in ((f"fetch_program_{slug}.py", "F = 1\n"),
                       (f"process_program_{slug}.py", "P = 1\n"),
                       (f"data_requirements_{slug}.txt", "[file: program.pdf]\n"),
                       (f"conference_data_{slug}.json", "{}"),
                       (f"ids_{slug}.json", "{}"),
                       (f"{slug}_app.html", "<html>"),
                       (f"{slug}_app_papers.html", "<html>")):
        (d / name).write_text(text, encoding="utf-8")
    return d


def _names(folder):
    return sorted(p.name for p in folder.iterdir())


def test_a_conference_in_the_earlier_layout_is_moved_into_builder(tmp_path):
    d = _old_layout(tmp_path)
    assert make_app._is_valid_conference(d)
    # The apps and data/ stay; the rest is in builder/, without the slug.
    assert _names(d) == ["builder", "data", "x2027_app.html",
                         "x2027_app_papers.html"]
    assert _names(d / "builder") == [
        ".chrome_profile", "conference_data.json", "data_requirements.txt",
        "fetch_program.py", "ids.json", "process_program.py"]
    assert (d / "data" / "program.pdf").read_bytes() == b"%PDF"
    assert (d / "builder" / "fetch_program.py").read_text(encoding="utf-8") == "F = 1\n"
    assert (d / "builder" / ".chrome_profile" / "state").exists()
    # Nothing is left to move a second time.
    assert make_app._adopt_old_layout(d) == []


def test_what_an_update_left_behind_is_moved_without_overwriting(tmp_path):
    """The scripts were brought up to date, so builder/ has the new ones; the
    older ones, and what was never in the repository, are still beside it."""
    d = _old_layout(tmp_path)
    (d / "builder").mkdir()
    (d / "builder" / "fetch_program.py").write_text("F = 2\n", encoding="utf-8")
    (d / "builder" / "process_program.py").write_text("P = 2\n", encoding="utf-8")
    make_app._adopt_old_layout(d)
    b = d / "builder"
    assert (b / "fetch_program.py").read_text(encoding="utf-8") == "F = 2\n"
    assert (b / "fetch_program_x2027.py.old").read_text(encoding="utf-8") == "F = 1\n"
    assert (b / "process_program_x2027.py.old").exists()
    assert (b / "conference_data.json").exists() and (b / "ids.json").exists()
    assert _names(d) == ["builder", "data", "x2027_app.html",
                         "x2027_app_papers.html"]
    # The older scripts are not taken for the conference's own.
    assert make_app._find_one(b, "fetch", "downloader").name == "fetch_program.py"


def test_a_conference_in_the_current_layout_is_left_alone(tmp_path):
    d = tmp_path / "y2027"
    (d / "builder").mkdir(parents=True)
    (d / "data").mkdir()
    for name in ("fetch_program.py", "process_program.py"):
        (d / "builder" / name).write_text("", encoding="utf-8")
    (d / "notes.txt").write_text("my own", encoding="utf-8")
    (d / "y2027_app.html").write_text("<html>", encoding="utf-8")
    assert make_app._adopt_old_layout(d) == []
    assert make_app._is_valid_conference(d)
    assert _names(d) == ["builder", "data", "notes.txt", "y2027_app.html"]
    # And a directory that is no conference at all.
    other = tmp_path / "other"
    (other / "data").mkdir(parents=True)
    (other / "ids_other.json").write_text("{}", encoding="utf-8")
    assert make_app._adopt_old_layout(other) == []
    assert not make_app._is_valid_conference(other)
    assert _names(other) == ["data", "ids_other.json"]
