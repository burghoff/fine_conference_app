"""Tests for what make_app_gui.py lists and how it calls make_app.py.

Only the part that works out what to show is tested here: which conferences
there are, when they take place, which of them are over and in what order
they are listed. The window itself is not opened.

Run from scripts/:  pytest tests/test_make_app_gui.py
"""

from __future__ import annotations

import datetime
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import make_app          # noqa: E402
import make_app_gui as gui   # noqa: E402

D = datetime.date
TODAY = D(2026, 12, 9)


def conf(slug, start=None, end=None):
    return gui.Conference(slug=slug, folder=Path(slug), start=start, end=end,
                          year=gui.slug_year(slug))


def test_slug_year():
    assert gui.slug_year("meeting2027") == 2027
    assert gui.slug_year("visit20261103") == 2026
    assert gui.slug_year("ws1999b") == 1999
    assert gui.slug_year("workshop") is None
    assert gui.slug_year("room1234") is None      # not a year


def test_read_program(tmp_path):
    p = tmp_path / "conference_data_x.json"
    p.write_text(
        '{"conference_name": "Example \\"Meeting\\" 2027", "sessions": ['
        '{"start_ts": "2027-01-04T08:00:00", "end_ts": "2027-01-04T09:00:00",'
        ' "talks": [{"start_ts": "2027-01-06T08:00:00",'
        ' "end_ts": "2027-01-08T12:30:00"}]},'
        '{"start_ts": "2027-01-03T18:00:00", "end_ts": "bad"}]}',
        encoding="utf-8")
    assert gui.read_program(p) == (
        'Example "Meeting" 2027', D(2027, 1, 3), D(2027, 1, 8))


def test_read_program_without_times_or_file(tmp_path):
    p = tmp_path / "conference_data_x.json"
    p.write_text('{"conference_name": "", "sessions": []}', encoding="utf-8")
    assert gui.read_program(p) == (None, None, None)
    assert gui.read_program(tmp_path / "missing.json") == (None, None, None)


def test_read_manifest(tmp_path):
    p = tmp_path / "data_requirements_x.txt"
    p.write_text("# conference_dates: 2020-01-01 to 2020-01-02\n"
                 "#   conference_name: <its name>\n"
                 "manual_steps_written: 2026-12-02\n"
                 "conference_name:  Open Optics 2027 \n"
                 "conference_dates: 2027-01-04 to 2027-01-08\n",
                 encoding="utf-8")
    assert gui.read_manifest(p) == ("Open Optics 2027", D(2027, 1, 4), D(2027, 1, 8))
    p.write_bytes(b"conference_name: Visit, Nov 3\r\nconference_dates: 2026-11-03\r\n")
    assert gui.read_manifest(p) == ("Visit, Nov 3", D(2026, 11, 3), D(2026, 11, 3))
    for bad in ("conference_dates: January 4\n", "conference_dates: 2027-13-40\n",
                "conference_dates: 2027-01-08 to 2027-01-04\n",
                "conference_name:\n", "conference_name:   \n", ""):
        p.write_text(bad, encoding="utf-8")
        assert gui.read_manifest(p) == (None, None, None)
    assert gui.read_manifest(tmp_path / "missing.txt") == (None, None, None)


def test_is_past():
    assert gui.is_past(conf("a2026", D(2026, 12, 5), D(2026, 12, 8)), TODAY)
    # Its last day is today: still on.
    assert not gui.is_past(conf("a2026", D(2026, 12, 5), D(2026, 12, 9)), TODAY)
    # No days known: the year in the name decides.
    assert gui.is_past(conf("a2025"), TODAY)
    assert not gui.is_past(conf("a2026"), TODAY)
    assert not gui.is_past(conf("noyear"), TODAY)


def test_listed_order():
    soon = conf("soon2026", D(2026, 12, 12), D(2026, 12, 16))
    later = conf("later2027", D(2027, 1, 30), D(2027, 2, 4))
    undated = conf("undated2027")
    nameless = conf("noyear")
    recent = conf("recent2026", D(2026, 10, 11), D(2026, 10, 16))
    old = conf("old2022", D(2022, 8, 23), D(2022, 8, 28))
    everything = [old, nameless, undated, recent, later, soon]

    assert gui.listed(everything, TODAY, False) == [soon, later, undated, nameless]
    assert gui.listed(everything, TODAY, True) == [
        soon, later, undated, nameless, recent, old]


def test_days_and_moments():
    T = datetime.datetime
    assert gui.day_text(D(2027, 1, 4)) == "Jan 4, 2027"
    assert gui.moment_text(T(2027, 1, 4, 19, 5)) == "Jan 4, 2027, 7:05 PM"
    assert gui.moment_text(T(2027, 1, 4, 0, 30)) == "Jan 4, 2027, 12:30 AM"
    assert gui.moment_text(T(2027, 1, 4, 12, 0)) == "Jan 4, 2027, 12:00 PM"
    c = conf("a2027")
    assert (gui.downloaded_text(c), gui.built_text(c)) == ("Not downloaded", "Not built")
    c.downloaded = c.built = T(2026, 12, 9, 16, 5)
    assert (gui.downloaded_text(c), gui.built_text(c)) == ("Dec 9, 2026", "Dec 9, 2026")


def test_update_tip():
    when = datetime.datetime(2026, 12, 9, 16, 5)
    assert gui.update_tip(when).split("\n") == [
        "Update conference builders", "Last updated Dec 9, 2026, 4:05 PM"]
    assert gui.update_tip(None).split("\n")[1] == "Not updated yet"
    assert gui.update_tip(None, clone=True) == "Update conference builders"


def test_downloaded_at(tmp_path):
    import os
    data = tmp_path / "data"
    assert gui.downloaded_at(data) is None          # no data/ at all
    (data / "pages").mkdir(parents=True)
    stamp = datetime.datetime(2026, 5, 24, 12, 20).timestamp()
    for name, age in (("program.pdf", 3600), ("pages/one.html", 0),
                      (make_app.DATA_HASH_NAME, -86400),
                      (make_app.AFFILIATION_MAP_NAME, -86400)):
        (data / name).write_text("x", encoding="utf-8")
        os.utime(data / name, (stamp - age, stamp - age))
    # The newest of the downloaded files, wherever it is; not the two that
    # a build writes there itself.
    assert gui.downloaded_at(data) == datetime.datetime(2026, 5, 24, 12, 20)


def test_make_args_always_sets_both_flags():
    assert gui.make_args(["a", "b"], False, False) == [
        "a", "b", "--no-force-download", "--no-force-process"]
    assert gui.make_args(["a"], True, True) == [
        "a", "--force-download", "--force-process"]


def test_folder_commands(tmp_path):
    """With the app given, the first command selects it; the last one opens
    the folder alone, and is the only one without it."""
    folder = tmp_path / "demo2026"
    app = folder / "demo2026_app.html"
    for system, opener in (("win32", "explorer"), ("darwin", "open"),
                           ("linux", "xdg-open")):
        alone = gui.folder_commands(folder, None, system)
        assert alone == [[opener, str(folder)]]
        both = gui.folder_commands(folder, app, system)
        assert len(both) == 2 and both[-1] == alone[0]
        assert str(folder) not in both[0]
    assert gui.folder_commands(folder, app, "win32")[0] == [
        "explorer", "/select,", str(app)]
    assert gui.folder_commands(folder, app, "darwin")[0] == [
        "open", "-R", str(app)]
    assert gui.folder_commands(folder, app, "linux")[0][-2] == (
        "array:string:" + app.as_uri())


def test_find_conferences(tmp_path, monkeypatch):
    """What is listed is what `make_app.py all` builds, private ones too."""
    conferences = tmp_path / "conferences"
    for parent, slug, built in ((conferences, "open2027", True),
                                (conferences / "private", "own2026", False),
                                (conferences, "notone", False)):
        d = parent / slug
        d.mkdir(parents=True)
        if slug != "notone":
            (d / f"fetch_program_{slug}.py").write_text("", encoding="utf-8")
            (d / f"process_program_{slug}.py").write_text("", encoding="utf-8")
        if slug == "own2026":
            (d / f"data_requirements_{slug}.txt").write_text(
                "conference_name: Own Workshop 2026\n"
                "conference_dates: 2026-06-16 to 2026-06-17\n", encoding="utf-8")
        if slug == "open2027":
            # A built conference goes by its program, not by its manifest.
            (d / f"data_requirements_{slug}.txt").write_text(
                "conference_name: Something Else\n"
                "conference_dates: 2020-01-01\n", encoding="utf-8")
        if built:
            (d / f"conference_data_{slug}.json").write_text(
                '{"conference_name": "Open 2027", "sessions": [{"start_ts":'
                ' "2027-03-01T09:00:00", "end_ts": "2027-03-02T17:00:00"}]}',
                encoding="utf-8")
            (d / f"{slug}_app.html").write_text("", encoding="utf-8")
    monkeypatch.setattr(make_app, "CONFERENCES_DIR", conferences)

    found = {c.slug: c for c in gui.find_conferences()}
    assert sorted(found) == ["open2027", "own2026"]
    a, b = found["open2027"], found["own2026"]
    assert (a.name, a.start, a.end, a.private) == (
        "Open 2027", D(2027, 3, 1), D(2027, 3, 2), False)
    assert a.built is not None and gui.built_text(a) != "Not built"
    assert a.downloaded is None and b.downloaded is None
    # Not built: its name and days come from its requirements manifest.
    assert (b.name, b.start, b.end, b.year, b.private, b.built) == (
        "Own Workshop 2026", D(2026, 6, 16), D(2026, 6, 17), 2026, True, None)
    assert gui.built_text(b) == "Not built"
