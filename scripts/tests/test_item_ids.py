"""Tests for item_ids.assign(): the ids the built app gives sessions and talks
must follow each item through a program update.

Every program here is invented. An item carries a private label `k`, used only
by these tests to say which item is which across two versions of a program.
"""
import copy
import importlib.util
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def item_ids():
    spec = importlib.util.spec_from_file_location(
        "item_ids", SCRIPTS_DIR / "item_ids.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def S(k, title, at="09:00", room="Room 1", presider="", talks=()):
    return {"k": k, "title": title, "start_ts": f"2030-01-01T{at}",
            "end_ts": f"2030-01-01T{at[:2]}:59", "location": room,
            "presider": presider, "talks": list(talks)}


def T(k, title, speaker="", at="09:00"):
    return {"k": k, "title": title, "speaker": speaker,
            "start_ts": f"2030-01-01T{at}", "end_ts": f"2030-01-01T{at[:3]}59"}


def build(item_ids, program, ids_file):
    """Run one build of `program` (a list of sessions); {label: id}."""
    sessions, talks, parent = [], [], []
    for s in copy.deepcopy(program):
        for t in s.pop("talks"):
            talks.append(t)
            parent.append(len(sessions))
        sessions.append(s)
    s_ids, t_ids, _ = item_ids.assign(
        sessions, talks, parent, list(range(len(sessions))),
        list(range(len(talks))), ids_file)
    found = {s["k"]: i for s, i in zip(sessions, s_ids)}
    found.update({t["k"]: i for t, i in zip(talks, t_ids)})
    assert len(set(found.values())) == len(found), "two items share an id"
    return found


BASE = [
    S("s1", "Gadget Optics I", "09:00", "Room 1", "Pat Example", [
        T("a", "Broadband gadgets on a chip", "Ana Sample", "09:00"),
        T("b", "TBA", "Bo Specimen", "09:15"),
        T("c", "TBA", "", "09:30"),
        T("d", "To be announced", "", "09:45"),
    ]),
    S("s2", "Gadget Optics II", "09:00", "Room 2", "", [
        T("e", "Low-noise widget combs", "Cy Instance", "09:00"),
        T("f", "TBA", "Bo Specimen", "09:15"),
        T("g", "Coffee Break", "", "09:30"),
    ]),
    S("s3", "Coffee Break", "10:00", "Foyer"),
    S("s4", "Coffee Break", "15:00", "Foyer"),
    S("s5", "Posters", "16:00", "Hall", "", [
        T("p1", "TBA", "", "16:00"),
        T("p2", "TBA", "", "16:00"),
        T("p3", "Tunable doodads", "Di Token", "16:00"),
    ]),
]


def edited(change):
    program = copy.deepcopy(BASE)
    by_k = {s["k"]: s for s in program}
    by_k.update({t["k"]: t for s in program for t in s["talks"]})
    change(program, by_k)
    return program


@pytest.fixture
def ids_file(tmp_path):
    return tmp_path / "ids_demo.json"


def test_first_build_derives_ids_from_the_items(item_ids, tmp_path):
    with_file = build(item_ids, BASE, tmp_path / "ids.json")
    without = build(item_ids, BASE, None)
    assert with_file == without
    assert all(v[0] in "ST" and len(v) == 9 for v in with_file.values())


def test_rebuild_changes_nothing(item_ids, ids_file):
    first = build(item_ids, BASE, ids_file)
    assert build(item_ids, BASE, ids_file) == first
    assert build(item_ids, BASE, ids_file) == first


def test_title_announced_for_a_known_presenter(item_ids, ids_file):
    def change(program, x):
        x["b"]["title"] = "Squeezed gizmos at room temperature"
        x["f"]["title"] = "Gizmo metrology"
    first = build(item_ids, BASE, ids_file)
    assert build(item_ids, edited(change), ids_file) == first


def test_title_and_presenter_announced_in_the_same_slot(item_ids, ids_file):
    def change(program, x):
        x["c"].update(title="Nonlinear thingamajigs", speaker="Eli Proxy")
        x["p1"].update(title="A doohickey laser", speaker="Flo Dummy")
    first = build(item_ids, BASE, ids_file)
    assert build(item_ids, edited(change), ids_file) == first


def test_edited_title_keeps_its_id(item_ids, ids_file):
    def change(program, x):
        x["a"]["title"] = "Broad-band gadgets on a chip."
        x["e"]["title"] = "Low-noise widget combs: a new platform"
        x["s5"]["title"] = "Poster"
    first = build(item_ids, BASE, ids_file)
    assert build(item_ids, edited(change), ids_file) == first


def test_a_differently_numbered_title_is_another_item(item_ids, ids_file):
    old = [S("s", "Workshop", talks=[T("one", "Gadget theory, part 1", "Ana Sample")])]
    new = [S("s", "Workshop", talks=[T("two", "Gadget theory, part 2", "Bo Specimen", "11:00")])]
    first = build(item_ids, old, ids_file)
    second = build(item_ids, new, ids_file)
    assert second["s"] == first["s"]
    assert second["two"] != first["one"]


def test_talk_moved_to_another_session_and_time(item_ids, ids_file):
    def change(program, x):
        for k in ("a", "e"):                         # found by their titles
            home = x["s1"] if k == "a" else x["s2"]
            home["talks"].remove(x[k])
            x[k]["start_ts"] = "2030-01-02T14:00"
            x["s5"]["talks"].append(x[k])
    first = build(item_ids, BASE, ids_file)
    assert build(item_ids, edited(change), ids_file) == first


def test_untitled_talk_of_a_one_talk_presenter_moves(item_ids, ids_file):
    old = [S("s1", "Track 1", talks=[T("t", "TBA", "Ana Sample"), T("u", "TBA", "Bo Specimen", "09:30")]),
           S("s2", "Track 2", "11:00")]
    new = [S("s1", "Track 1", talks=[T("u", "TBA", "Bo Specimen", "09:30")]),
           S("s2", "Track 2", "11:00", talks=[T("t", "Gadgets at last", "Ana Sample", "11:00")])]
    first = build(item_ids, old, ids_file)
    assert build(item_ids, new, ids_file) == first


def test_two_placeholders_of_one_presenter_stay_apart(item_ids, ids_file):
    def change(program, x):
        x["b"].update(title="Squeezed gizmos", start_ts="2030-01-01T09:40")
        x["f"].update(title="Gizmo metrology", start_ts="2030-01-01T09:50")
    first = build(item_ids, BASE, ids_file)
    assert build(item_ids, edited(change), ids_file) == first


def test_replacement_in_the_same_slot_gets_a_new_id(item_ids, ids_file):
    def change(program, x):
        x["a"].update(k="a2", title="Something else entirely", speaker="Gus Standin")
        x["b"].update(k="b2", speaker="Hal Filler")      # still untitled
    first = build(item_ids, BASE, ids_file)
    second = build(item_ids, edited(change), ids_file)
    assert second["a2"] not in first.values()
    assert second["b2"] not in first.values()
    assert {k: v for k, v in second.items() if k not in ("a2", "b2")} == \
           {k: v for k, v in first.items() if k not in ("a", "b")}


def test_presenter_named_differently_is_not_a_replacement(item_ids, ids_file):
    old = [S("s", "Workshop", talks=[T("t", "TBA", "A. Sample"), T("u", "TBA", "B. Q. Specimen", "09:30")])]
    new = [S("s", "Workshop", talks=[T("t", "Gadgets", "Ana Sample"), T("u", "Widgets", "Bo Specimen", "09:30")])]
    first = build(item_ids, old, ids_file)
    assert build(item_ids, new, ids_file) == first


def test_renamed_session_is_known_by_its_talks(item_ids, ids_file):
    def change(program, x):
        x["s2"].update(title="Frequency Standards", start_ts="2030-01-01T11:00", location="Room 9")
    first = build(item_ids, BASE, ids_file)
    assert build(item_ids, edited(change), ids_file) == first


def test_retimed_breaks_keep_their_ids(item_ids, ids_file):
    def change(program, x):
        x["s3"]["start_ts"] = "2030-01-01T10:15"
        x["s4"]["start_ts"] = "2030-01-01T15:15"
        x["g"]["start_ts"] = "2030-01-01T09:35"
    first = build(item_ids, BASE, ids_file)
    assert build(item_ids, edited(change), ids_file) == first


def test_added_items_leave_the_others_alone(item_ids, ids_file):
    def change(program, x):
        x["s1"]["talks"].insert(0, T("new1", "TBA", "", "08:45"))
        x["s5"]["talks"].insert(0, T("new2", "Yet another doodad", "Ida Mock", "16:00"))
        program.insert(0, S("new3", "Registration", "08:00", "Foyer"))
        program.insert(3, S("new4", "Coffee Break", "12:00", "Foyer"))
    first = build(item_ids, BASE, ids_file)
    second = build(item_ids, edited(change), ids_file)
    assert {k: v for k, v in second.items() if not k.startswith("new")} == first
    assert not {second[k] for k in ("new1", "new2", "new3", "new4")} & set(first.values())


def test_removed_item_gets_its_id_back(item_ids, ids_file):
    def without(program, x):
        x["s1"]["talks"].remove(x["a"])
        program.remove(x["s2"])
    first = build(item_ids, BASE, ids_file)
    middle = build(item_ids, edited(without), ids_file)
    assert all(first[k] == v for k, v in middle.items())
    assert build(item_ids, BASE, ids_file) == first


def test_a_removed_items_id_is_never_given_to_another(item_ids, ids_file):
    def change(program, x):
        x["s1"]["talks"].remove(x["c"])
        x["s2"]["talks"].append(T("fresh", "TBA", "", "09:30"))
    first = build(item_ids, BASE, ids_file)
    second = build(item_ids, edited(change), ids_file)
    third = build(item_ids, edited(change), ids_file)
    assert second["fresh"] != first["c"]
    assert third == second


def test_unreadable_ids_file_stops_the_build(item_ids, ids_file):
    ids_file.write_text("{ not json", encoding="utf-8")
    with pytest.raises(SystemExit):
        build(item_ids, BASE, ids_file)


def test_parallel_sessions_of_untitled_talks(item_ids, ids_file):
    """Untitled talks starting together in several sessions at once."""
    program = [S(f"s{n}", f"Track {n}", talks=[T(f"t{n}{m}", "TBA") for m in range(3)])
               for n in range(3)]
    first = build(item_ids, program, ids_file)
    assert build(item_ids, program, ids_file) == first
