"""Tests for what make_app.py remembers between builds: the hashes by which it
tells that a conference's data and its processor are as they were, so that
the processor need not be run again.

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
    p = tmp_path / "process_program_x.py"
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
