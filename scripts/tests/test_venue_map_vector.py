"""Tests for venue_map_vector: the outlines a venue map takes from a floor
plan's drawing.

No PDF is read here. Each test paints the drawing of an invented floor by hand
(the fills and strokes a plan holds, in the order it paints them) and checks
which outline each point is given.
"""
import importlib.util
import math
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
THIN = (0.5, "0", True)          # a stroke style


@pytest.fixture()
def V():
    spec = importlib.util.spec_from_file_location(
        "venue_map_vector", SCRIPTS_DIR / "venue_map_vector.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def rect(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def box(ring):
    xs = [p[0] for p in ring]
    ys = [p[1] for p in ring]
    return [min(xs), min(ys), max(xs), max(ys)]


class Drawing:
    """An invented floor: fills, painted in order, and straight strokes."""

    def __init__(self, V, tmp_path):
        self.V = V
        self.plan = V.Plan(612, 792)
        self.dir = tmp_path
        (tmp_path / "plan.pdf").write_bytes(b"")
        V._PLANS[(str(tmp_path / "plan.pdf"), 1)] = self.plan
        self.log = []

    def shape(self, ring, colour="floor", *holes):
        self.plan.fill([ring, *holes], colour, evenodd=True)

    def outline(self, ring):
        self.plan.stroke(list(ring), closed=True, style=THIN)

    def stroke(self, a, b, style=THIN):
        self.plan.stroke([a, b], style=style)

    def areas(self, *areas, **plan):
        floor = {"building": "Hall", "floor": "1",
                 "plan": dict({"file": "plan.pdf"}, **plan),
                 "areas": list(areas)}
        return self.V.fill_floor(floor, self.dir, log=self.log.append)


@pytest.fixture()
def D(V, tmp_path):
    return Drawing(V, tmp_path)


def test_a_point_takes_the_shape_seen_at_it(D):
    D.shape(rect(0, 0, 600, 400), "ground")     # the building
    D.shape(rect(100, 100, 300, 200), "room")   # a room painted on it
    D.shape(rect(150, 150, 152, 152), "white")  # a speck in the room
    got = D.areas({"kind": "room", "name": "Aspen", "at": [151, 151]})
    assert box(got[0]["points"]) == [100, 100, 300, 200]
    assert "at" not in got[0]


def test_entrances_and_given_outlines_pass_through(D):
    D.shape(rect(0, 0, 600, 400))
    given = [[1, 1], [5, 1], [5, 5]]
    got = D.areas({"kind": "entrance", "name": "Door", "at": [10, 10]},
                  {"kind": "room", "name": "Aspen", "points": given})
    assert got[0] == {"kind": "entrance", "name": "Door", "at": [10, 10]}
    assert got[1]["points"] == given


def test_a_hall_keeps_the_holes_painted_into_it(D):
    D.shape(rect(0, 0, 400, 300), "hall")       # the hall
    D.shape(rect(150, 100, 250, 200), "block")  # a block it runs round
    D.shape(rect(20, 20, 24, 24), "white")      # a column: too small to count
    got = D.areas({"kind": "hall", "at": [50, 50]})
    assert box(got[0]["points"]) == [0, 0, 400, 300]
    assert [box(h) for h in got[0]["holes"]] == [[150, 100, 250, 200]]


def test_a_hall_drawn_with_a_hole_keeps_it(D):
    D.shape(rect(0, 0, 400, 300), "hall", rect(150, 100, 250, 200))
    got = D.areas({"kind": "hall", "at": [50, 50]},
                  {"kind": "room", "name": "Aspen", "at": [60, 60]})
    assert [box(h) for h in got[0]["holes"]] == [[150, 100, 250, 200]]
    assert "holes" not in got[1]                # only a hall has holes


def test_what_is_painted_over_an_area_later_hides_it(D):
    D.shape(rect(100, 100, 300, 220), "room")
    D.shape(rect(50, 200, 350, 260), "terrace")     # over the room's far end
    got = D.areas({"kind": "room", "name": "Aspen", "at": [150, 150]})
    assert box(got[0]["points"]) == [100, 100, 300, 200]


def test_a_patch_of_the_same_colour_is_part_of_the_area(D):
    D.shape([(100, 100), (300, 100), (300, 190), (250, 170), (200, 190),
             (150, 170), (100, 190)], "room")       # a folding wall
    D.shape(rect(100, 160, 300, 200), "room")       # painted flat over it
    D.shape(rect(300, 100, 400, 200), "room")       # the room next door
    for at in ([150, 120], [120, 195]):
        got = D.areas({"kind": "room", "name": "Aspen", "at": at})
        assert box(got[0]["points"]) == [100, 100, 300, 200]
        assert len(got[0]["points"]) == 4


def test_a_room_drawn_only_as_an_outline_is_found(D):
    D.outline(rect(100, 100, 300, 200))
    got = D.areas({"kind": "room", "name": "Aspen", "at": [150, 150]})
    assert box(got[0]["points"]) == [100, 100, 300, 200]


def test_a_divisible_hall_is_cut_along_its_dividers(D):
    D.shape(rect(0, 0, 300, 100))
    D.stroke((100, 0), (100, 100))              # one divider, drawn whole
    for y in range(-8, 108, 12):                # the other in dashes that
        D.stroke((200, y), (200, y + 6))        # run on past both walls
    got = D.areas({"kind": "room", "name": "A", "at": [50, 50]},
                  {"kind": "room", "name": "B", "at": [150, 50]},
                  {"kind": "room", "name": "C", "at": [250, 50]})
    assert [box(a["points"]) for a in got] == [
        [0, 0, 100, 100], [100, 0, 200, 100], [200, 0, 300, 100]]
    assert not D.log
    # Neighbours share the divider's two ends exactly.
    a, b = ({tuple(p) for p in got[i]["points"]} for i in (0, 1))
    assert {(100.0, 0.0), (100.0, 100.0)} <= a & b


def test_only_dividers_between_listed_rooms_are_used(D):
    D.shape(rect(0, 0, 300, 100))
    D.stroke((100, 0), (100, 100))
    D.stroke((200, 0), (200, 100))
    got = D.areas({"kind": "room", "name": "A", "at": [50, 50]},
                  {"kind": "room", "name": "BC", "at": [150, 50]})
    assert [box(a["points"]) for a in got] == [
        [0, 0, 100, 100], [100, 0, 300, 100]]


def test_rooms_with_no_divider_between_them_share_an_outline(D):
    D.shape(rect(0, 0, 300, 100))
    got = D.areas({"kind": "room", "name": "A", "at": [50, 50]},
                  {"kind": "room", "name": "B", "at": [250, 50]})
    assert got[0]["points"] == got[1]["points"]
    assert len(D.log) == 1 and "no dividing line" in D.log[0]


def test_stairs_drawn_on_the_hall_are_the_box_round_their_strokes(D):
    D.shape(rect(0, 0, 400, 300))
    for i in range(8):                          # eight treads
        D.stroke((100 + 3 * i, 50), (100 + 3 * i, 70))
    got = D.areas({"kind": "hall", "at": [300, 200]},
                  {"kind": "stairs", "at": [110, 60]})
    assert box(got[0]["points"]) == [0, 0, 400, 300]
    assert box(got[1]["points"]) == [100, 50, 121, 70]


def test_stairs_with_a_shape_of_their_own_take_that_shape(D):
    D.shape(rect(0, 0, 400, 300))
    D.shape(rect(96, 46, 125, 74))              # the stairwell
    for i in range(8):
        D.stroke((100 + 3 * i, 50), (100 + 3 * i, 70))
    got = D.areas({"kind": "hall", "at": [300, 200]},
                  {"kind": "stairs", "at": [110, 60]})
    assert box(got[1]["points"]) == [96, 46, 125, 74]


def test_small_jogs_are_simplified_away(D):
    D.shape(rect(0, 0, 600, 400))
    D.shape([(100, 100), (200, 100), (200, 150), (200.3, 150), (200.3, 151),
             (200, 151), (200, 200), (100, 200)])
    room = {"kind": "room", "name": "Aspen", "at": [150, 150]}
    assert len(D.areas(room)[0]["points"]) == 4
    assert len(D.areas(room, simplify=0)[0]["points"]) == 8


def test_a_recess_in_a_straight_wall_is_flattened(D):
    D.shape(rect(0, 0, 600, 400))
    # A doorway 10 wide set 5 into the room's long wall.
    D.shape([(100, 100), (300, 100), (300, 200), (160, 200), (160, 195),
             (150, 195), (150, 200), (100, 200)])
    hall = {"kind": "hall", "at": [50, 50]}
    room = {"kind": "room", "name": "Aspen", "at": [200, 150]}
    got = D.areas(hall, room)[1]["points"]
    assert len(got) == 4 and box(got) == [100, 100, 300, 200]


def test_a_pocket_between_two_rooms_is_filled(D):
    D.shape(rect(0, 0, 600, 400))
    D.shape(rect(100, 100, 200, 200), "a")
    # The second room stops short of the first for part of their wall: a
    # closet 3 wide and 12 deep between them.
    D.shape([(203, 100), (300, 100), (300, 200), (200, 200), (200, 112),
             (203, 112)], "b")
    one, two = D.areas({"kind": "room", "name": "Aspen", "at": [150, 150]},
                       {"kind": "room", "name": "Birch", "at": [250, 150]})
    assert box(one["points"]) == [100, 100, 200, 200]
    assert len(two["points"]) == 4 and box(two["points"]) == [200, 100, 300, 200]


def test_a_strip_that_trails_from_a_pocket_does_not_go_with_it(D):
    D.shape(rect(0, 0, 600, 400), "paper")
    D.shape(rect(200, 100, 400, 140), "h")
    # A room with a recess 3 deep in the wall it shares with its neighbour,
    # and that neighbour stopping a hair short of the hallway above it: the
    # strip between those two runs into the recess.
    D.shape([(100, 100), (200, 100), (200, 140), (197, 140), (197, 160),
             (200, 160), (200, 200), (100, 200)], "a")
    D.shape(rect(200, 140.2, 400, 200), "b")
    hall, one, two = D.areas(
        {"kind": "hall", "at": [300, 120]},
        {"kind": "room", "name": "Aspen", "at": [150, 150]},
        {"kind": "room", "name": "Birch", "at": [300, 170]})
    assert len(one["points"]) == 4 and box(one["points"]) == [100, 100, 200, 200]
    # The strip goes to one of the two it lies between, so that they meet.
    assert len(two["points"]) == 4 and len(hall["points"]) == 4
    assert box(hall["points"])[3] == box(two["points"])[1]


def test_what_else_an_area_says_is_kept(D):
    D.shape(rect(0, 0, 600, 400))
    D.shape(rect(100, 100, 200, 200))
    got = D.areas({"kind": "restroom", "who": "women", "at": [150, 150]})[0]
    assert got["who"] == "women" and box(got["points"]) == [100, 100, 200, 200]


def test_a_point_with_nothing_around_it_is_reported(D):
    got = D.areas({"kind": "room", "name": "Aspen", "at": [150, 150]})
    assert "points" not in got[0]
    assert len(D.log) == 1 and "nothing closed" in D.log[0]


def test_a_missing_plan_is_reported(V, tmp_path):
    log = []
    floor = {"floor": "1", "plan": {"file": "plan.pdf"},
             "areas": [{"kind": "room", "name": "Aspen", "at": [1, 1]}]}
    got = V.fill_floor(floor, tmp_path, log=log.append)
    assert "points" not in got[0]
    assert len(log) == 1 and "not in data/" in log[0]


def test_the_second_copy_of_a_drawing_is_dropped(V):
    plan = V.Plan(612, 792)
    rings = [[(10 * k, 0), (10 * k + 7, 0), (10 * k + 9, 4), (10 * k + 7, 8),
              (10 * k, 8 + k)] for k in range(6)]
    for dx, dy in ((0, 0), (0.6, 1.3)):
        for r in rings:
            plan.fill([[(x + dx, y + dy) for x, y in r]], "floor")
        for i in range(5):
            plan.stroke([(300 + dx + 2 * i, 100 + dy),
                         (300 + dx + 2 * i, 110 + dy)], style=THIN)
    V._drop_second_copy(plan)
    assert [s["ring"] for s in plan.shapes] == rings
    assert [s["a"] for s in plan.segments] == [(300 + 2 * i, 100)
                                              for i in range(5)]


# ---- a plan drawn in lines ---------------------------------------------------

def near(ring, want, tol=2):
    return all(abs(a - b) <= tol for a, b in zip(box(ring), want))


def test_in_a_line_drawing_a_room_is_the_space_between_its_walls(D):
    D.outline(rect(50, 50, 450, 350))           # the building
    D.stroke((250, 50), (250, 350))             # a wall across it
    got = D.areas({"kind": "room", "name": "Aspen", "at": [150, 200]},
                  {"kind": "room", "name": "Birch", "at": [350, 200]},
                  lines=True)
    assert near(got[0]["points"], [50, 50, 250, 350])
    assert near(got[1]["points"], [250, 50, 450, 350])


def test_a_dashed_wall_still_closes_a_room(D):
    D.outline(rect(50, 50, 450, 350))
    for y in range(50, 350, 10):                # dashes with gaps of 5
        D.stroke((250, y), (250, y + 5))
    D.stroke((250, 345), (250, 350))            # the last one meets the wall
    got = D.areas({"kind": "room", "name": "Aspen", "at": [150, 200]},
                  lines=True)
    assert near(got[0]["points"], [50, 50, 250, 350])


def test_a_space_open_to_the_page_is_refused_until_it_is_closed(D):
    D.stroke((250, 50), (50, 50))               # three walls of a room
    D.stroke((50, 50), (50, 350))
    D.stroke((50, 350), (250, 350))
    room = {"kind": "room", "name": "Aspen", "at": [150, 200]}
    got = D.areas(dict(room), lines=True)
    assert "points" not in got[0]
    assert any("do not close" in line for line in D.log)
    got = D.areas(dict(room), lines=True,
                  close=[[[250, 50], [250, 350]]])
    assert near(got[0]["points"], [50, 50, 250, 350])


def test_a_line_that_is_no_wall_can_be_ignored(D):
    D.outline(rect(50, 50, 250, 350))
    D.stroke((50, 200), (250, 200))             # a caption's leader
    room = {"kind": "room", "name": "Aspen", "at": [150, 100]}
    got = D.areas(dict(room), lines=True)
    assert near(got[0]["points"], [50, 50, 250, 200])
    got = D.areas(dict(room), lines=True, ignore=[[150, 200]])
    assert near(got[0]["points"], [50, 50, 250, 350])


def test_ignoring_a_line_takes_what_is_joined_to_it(D):
    D.outline(rect(50, 50, 450, 350))
    D.outline(rect(200, 150, 300, 250))         # a stand in the hall
    hall = {"kind": "hall", "at": [100, 100]}
    got = D.areas(dict(hall), lines=True)
    assert len(got[0].get("holes") or []) == 1
    got = D.areas(dict(hall), lines=True, ignore=[[200, 200]])
    assert not got[0].get("holes")


def ring_of(cx, cy, r, sides=8):
    return [(cx + r * math.cos(2 * math.pi * k / sides),
             cy + r * math.sin(2 * math.pi * k / sides))
            for k in range(sides)]


def test_a_symbol_drawn_in_lines_is_no_wall(D):
    D.outline(rect(50, 50, 250, 350))
    D.outline([(50, 200), (60, 200), (60, 206), (64, 208), (64, 214),
               (50, 214)])                      # a fountain on the wall
    got = D.areas({"kind": "room", "name": "Aspen", "at": [150, 100]},
                  lines=True)
    assert near(got[0]["points"], [50, 50, 250, 350])
    assert len(got[0]["points"]) == 4


def test_a_drawing_bigger_than_a_symbol_stays_a_wall(D):
    D.outline(rect(50, 50, 450, 350))
    D.outline(ring_of(250, 200, 30))            # a round stand
    got = D.areas({"kind": "hall", "at": [100, 100]}, lines=True)
    assert len(got[0].get("holes") or []) == 1


def test_a_painted_sign_is_no_wall(D):
    D.outline(rect(50, 50, 250, 350))
    D.shape(rect(50, 200, 60.5, 210.5), "0")    # a sign against the wall
    D.shape(rect(50, 300, 80, 350), "0")        # a painted core in a corner
    got = D.areas({"kind": "room", "name": "Aspen", "at": [150, 100]},
                  lines=True)
    assert near(got[0]["points"], [50, 50, 250, 350])
    assert len(got[0]["points"]) == 6


def test_hatching_is_not_joined_to_a_wall_in_line_with_it(D):
    D.outline(rect(50, 50, 150, 350))           # a corridor
    for y in range(150, 251, 2):                # an escalator down its middle
        D.stroke((90, y), (110, y))
    D.stroke((50, 200), (75, 200))              # a stub of wall on each side,
    D.stroke((150, 200), (125, 200))            # in line with one of its steps
    got = D.areas({"kind": "hall", "at": [100, 100]}, lines=True)
    assert near(got[0]["points"], [50, 50, 150, 350])


def test_rooms_divided_only_by_ticks_are_cut_between_them(D):
    D.outline(rect(50, 50, 450, 250))
    D.stroke((250, 50), (250, 62))              # a tick at either wall
    D.stroke((250, 250), (250, 238))
    got = D.areas({"kind": "room", "name": "Aspen", "at": [150, 150]},
                  {"kind": "room", "name": "Birch", "at": [350, 150]},
                  lines=True)
    assert near(got[0]["points"], [50, 50, 250, 250])
    assert near(got[1]["points"], [250, 50, 450, 250])


def test_hatched_escalators_are_the_box_round_their_hatching(D):
    D.outline(rect(50, 50, 450, 350))
    for i in range(15):                         # hatching, 2 apart
        D.stroke((100 + 2 * i, 100), (100 + 2 * i, 140))
    got = D.areas({"kind": "hall", "at": [300, 250]},
                  {"kind": "escalator", "at": [114, 120]}, lines=True)
    assert near(got[0]["points"], [50, 50, 450, 350])
    assert near(got[1]["points"], [100, 100, 128, 140], 2.5)


def slanted(D, straight=True, **plan):
    """A room 200 by 100, drawn leaning to the right, and an elevator by it
    with an outline of its own."""
    D.outline([(100, 100), (300, 100), (350, 200), (150, 200)])
    floor = {"building": "Hall", "floor": "1",
             "plan": dict({"file": "plan.pdf", "lines": True}, **plan),
             "straighten": {"corners": [[100, 100], [300, 100], [350, 200]],
                            "size": [200, 100]},
             "areas": [{"kind": "room", "name": "Aspen", "at": [225, 150]},
                       {"kind": "elevator",
                        "points": [[300, 100], [310, 100], [315, 110],
                                   [305, 110]]},
                       {"kind": "entrance", "at": [150, 200]}]}
    return D.V.fill_floor(floor, D.dir, log=D.log.append, straight=straight)


def test_a_floor_drawn_at_a_slant_is_straightened(D):
    got = slanted(D)
    assert near(got[0]["points"], [100, 100, 300, 200])
    assert near(got[1]["points"], [300, 100, 310, 110], 0.2)
    assert near([got[2]["at"]], [100, 200, 100, 200], 0.2)


def test_a_slanted_floor_can_be_had_as_it_lies_on_the_page(D):
    got = slanted(D, straight=False)
    assert near(got[0]["points"], [100, 100, 350, 200])
    assert box(got[1]["points"]) == [300, 100, 315, 110]
    assert got[2]["at"] == [150, 200]
