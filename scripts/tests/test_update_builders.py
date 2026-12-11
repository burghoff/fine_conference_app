"""Tests for update_builders.py: what an update adds, replaces and leaves.

GitHub is stood in for by FakeHub, so nothing here uses the network.

Run from scripts/:  pytest tests/test_update_builders.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import update_builders as up   # noqa: E402


class FakeHub:
    """A repository: `files` is what the branch holds now, `history` the
    contents it held before."""

    def __init__(self, files: dict, history=()):
        self.files = dict(files)
        self.known = {up.blob_sha(d) for d in list(files.values()) + list(history)}
        self.lookups = 0
        self.allowed = 1000         # how many has_blob questions it answers
        self.downloads = []

    def tree(self):
        return {path: up.blob_sha(data) for path, data in self.files.items()}

    def has_blob(self, sha):
        if self.lookups >= self.allowed:
            raise up.TooManyRequests("no more for now")
        self.lookups += 1
        return sha in self.known

    def file(self, path):
        self.downloads.append(path)
        return self.files[path]


def put(root: Path, path: str, data: bytes):
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_bytes(data)


def test_blob_sha_is_gits():
    # `git hash-object` of an empty file, and of "hello\n".
    assert up.blob_sha(b"") == "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"
    assert up.blob_sha(b"hello\n") == "ce013625030ba8dba906f756967f9e9ca394464a"


def test_wanted():
    assert up.wanted("scripts/make_app.py")
    assert up.wanted("scripts/update_builders.py")
    assert up.wanted("scripts/build_conference_app.py")
    assert up.wanted("conferences/x2027/builder/fetch_program.py")
    assert up.wanted("conferences/x2027/builder/data_requirements.txt")
    assert not up.wanted("README.md")
    assert not up.wanted("scripts/tests/test_item_ids.py")
    assert not up.wanted("scripts/docs/VENUE_MAPS.md")
    assert not up.wanted("conferences/x2027/x2027_app.html")
    assert not up.wanted("make_app.py")         # nothing at the top is
    for outside in ("conferences/../../x.py", "conferences//x.py",
                    "conferences/./x.py", "conferences\\x.py", "C:/x.py"):
        assert not up.wanted(outside)


def test_update_adds_replaces_and_keeps(tmp_path):
    old, new = b"print(1)\n", b"print(2)\n"
    hub = FakeHub({
        "scripts/make_app.py": new,                                 # older copy here
        "scripts/item_ids.py": b"same\nlines\n",            # same, CRLF here
        "conferences/a2027/builder/process_program.py": new,  # edited here
        "conferences/b2027/builder/fetch_program.py": b"b\n",   # not here yet
        "conferences/a2027/a2027_app.html": b"<html>",      # not a builder
        "README.md": b"readme\n",                           # nor this
    }, history=[old])
    put(tmp_path, "scripts/make_app.py", old)
    put(tmp_path, "scripts/item_ids.py", b"same\r\nlines\r\n")
    put(tmp_path, "conferences/a2027/builder/process_program.py", b"my own\n")
    put(tmp_path, "conferences/a2027/data/program.pdf", b"%PDF")
    put(tmp_path, "conferences/private/c2027/builder/fetch_program.py", b"c\n")

    plan = up.check(tmp_path, hub)
    assert plan.new == ["conferences/b2027/builder/fetch_program.py"]
    assert plan.changed == ["scripts/make_app.py"]
    assert plan.kept == ["conferences/a2027/builder/process_program.py"]
    assert plan.same == 1
    assert hub.downloads == []          # looking changes and fetches nothing
    assert (tmp_path / "scripts/make_app.py").read_bytes() == old

    said = []
    up.apply(plan, tmp_path, hub, say=said.append)
    assert sorted(hub.downloads) == sorted(plan.todo)
    assert (tmp_path / "scripts/make_app.py").read_bytes() == new
    assert (tmp_path / "conferences/b2027/builder/fetch_program.py").read_bytes() == b"b\n"
    # What was changed here, and what is no builder, is as it was.
    assert (tmp_path / "conferences/a2027/builder/process_program.py").read_bytes() == b"my own\n"
    assert (tmp_path / "scripts/item_ids.py").read_bytes() == b"same\r\nlines\r\n"
    assert (tmp_path / "conferences/a2027/data/program.pdf").read_bytes() == b"%PDF"
    assert (tmp_path / "conferences/private/c2027/builder/fetch_program.py").exists()
    assert not (tmp_path / "README.md").exists()
    assert not (tmp_path / "conferences/a2027/a2027_app.html").exists()
    assert not list(tmp_path.rglob("*.new"))

    # A second look finds nothing left to do.
    again = up.check(tmp_path, hub)
    assert (again.new, again.changed) == ([], [])
    assert again.kept == ["conferences/a2027/builder/process_program.py"]


def test_older_copy_with_crlf_is_still_untouched(tmp_path):
    hub = FakeHub({"scripts/make_app.py": b"new\n"}, history=[b"old\nfile\n"])
    put(tmp_path, "scripts/make_app.py", b"old\r\nfile\r\n")
    assert up.check(tmp_path, hub).changed == ["scripts/make_app.py"]


def test_no_more_lookups_than_allowed(tmp_path, monkeypatch):
    monkeypatch.setattr(up, "MAX_LOOKUPS", 2)
    files = {f"conferences/c{i}/builder/fetch_program.py": b"new\n" for i in range(5)}
    hub = FakeHub(files, history=[b"old\n"])
    for path in files:
        put(tmp_path, path, b"old\n")
    plan = up.check(tmp_path, hub)
    assert hub.lookups == 2
    assert len(plan.changed) == 2 and len(plan.unasked) == 3
    assert plan.kept == []


def test_changed_here_is_asked_about_once(tmp_path):
    hub = FakeHub({"scripts/make_app.py": b"new\n", "scripts/item_ids.py": b"ids\n"})
    put(tmp_path, "scripts/make_app.py", b"mine\r\n")
    put(tmp_path, "scripts/item_ids.py", b"mine too\n")
    assert sorted(up.check(tmp_path, hub).kept) == ["scripts/item_ids.py", "scripts/make_app.py"]
    assert hub.lookups == 2
    assert sorted(up.check(tmp_path, hub).kept) == ["scripts/item_ids.py", "scripts/make_app.py"]
    assert hub.lookups == 2             # remembered, not asked again
    # Edited again, it is a new question; put right, it is none at all, and
    # the cache forgets what no longer applies.
    put(tmp_path, "scripts/make_app.py", b"mine, edited\n")
    put(tmp_path, "scripts/item_ids.py", b"ids\n")
    plan = up.check(tmp_path, hub)
    assert (plan.kept, plan.same, hub.lookups) == (["scripts/make_app.py"], 1, 3)
    cached = up._cache_path(tmp_path).read_text().split()
    assert up.blob_sha(b"mine, edited\n") in cached
    assert up.blob_sha(b"mine too\n") not in cached
    put(tmp_path, "scripts/make_app.py", b"new\n")
    up.check(tmp_path, hub)
    assert up._read_cache(tmp_path)[0] == set()


def test_when_it_was_last_updated_is_remembered(tmp_path):
    hub = FakeHub({"scripts/make_app.py": b"new\n", "scripts/item_ids.py": b"ids\n"},
                  history=[b"old\n"])
    put(tmp_path, "scripts/make_app.py", b"old\n")
    put(tmp_path, "scripts/item_ids.py", b"mine\n")
    assert up.last_updated(tmp_path) is None
    # Finding something to update is not yet an update ...
    plan = up.check(tmp_path, hub)
    assert plan.changed == ["scripts/make_app.py"] and up.last_updated(tmp_path) is None
    # ... carrying it out is, and what was changed here is still remembered.
    up.apply(plan, tmp_path, hub)
    first = up.last_updated(tmp_path)
    assert first is not None
    assert up._read_cache(tmp_path)[0] == {up.blob_sha(b"mine\n")}
    # So is a check that finds nothing to update.
    up._cache_path(tmp_path).write_text(
        "updated 2020-01-02T03:04:05\n" + up.blob_sha(b"mine\n") + "\n")
    assert up.last_updated(tmp_path).year == 2020
    assert up.check(tmp_path, hub).todo == [] and hub.lookups == 2
    assert up.last_updated(tmp_path) >= first
    # A file that says nothing readable about it is no date.
    up._cache_path(tmp_path).write_text("updated sometime\n")
    assert up.last_updated(tmp_path) is None


def test_github_refusing_keeps_the_rest_for_later(tmp_path):
    files = {f"conferences/c{i}/builder/fetch_program.py": b"new\n" for i in range(4)}
    files["conferences/d/builder/fetch_program.py"] = b"d\n"
    hub = FakeHub(files, history=[b"old\n"])
    hub.allowed = 1
    for path in list(files)[:4]:
        put(tmp_path, path, b"old\n")
    plan = up.check(tmp_path, hub)
    assert len(plan.changed) == 1 and len(plan.unasked) == 3
    assert plan.new == ["conferences/d/builder/fetch_program.py"]
    lines = []
    up.report(plan, lines.append)
    assert any("could not be asked about 3 file(s)" in line for line in lines)


def test_nothing_is_written_if_a_download_is_wrong(tmp_path):
    hub = FakeHub({"scripts/make_app.py": b"new\n",
                   "scripts/item_ids.py": b"ids\n"}, history=[b"old\n"])
    put(tmp_path, "scripts/make_app.py", b"old\n")
    plan = up.check(tmp_path, hub)
    assert plan.todo == ["scripts/item_ids.py", "scripts/make_app.py"]
    hub.files["scripts/make_app.py"] = b"newer still\n"     # the branch moved on
    with pytest.raises(up.UpdateError):
        up.apply(plan, tmp_path, hub)
    assert (tmp_path / "scripts/make_app.py").read_bytes() == b"old\n"
    assert not (tmp_path / "scripts/item_ids.py").exists()


def test_a_git_clone_is_left_to_git(tmp_path):
    (tmp_path / ".git").mkdir()
    with pytest.raises(up.UpdateError, match="git pull"):
        up.check(tmp_path, FakeHub({"scripts/make_app.py": b"x\n"}))


def test_report(tmp_path):
    lines = []
    up.report(up.Plan(new=["a"], changed=["b"], kept=["c"]), lines.append)
    assert lines == ["new: a", "updated on GitHub: b",
                     "changed here, kept as it is: c"]
    lines.clear()
    up.report(up.Plan(same=3), lines.append)
    assert lines == ["Everything is up to date."]
