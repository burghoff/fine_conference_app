#!/usr/bin/env python3
"""Take a venue map's outlines from a vector floor plan.

A venue map (scripts/docs/VENUE_MAPS.md) can name the floor plan a floor is
drawn on instead of carrying the outlines itself. An area of such a floor
gives only a point, "at", and its outline is whatever the plan shows there.
This module reads the plan's drawing and works those outlines out. The
builder calls it on every build, so the outlines are never stored anywhere
but in the built app.

What is taken at a point:

* The area the plan shows around the point, as a reader of the plan sees it:
  the topmost filled shape there, together with any patch of the same colour
  painted over part of it, and less whatever is painted over it afterwards in
  another colour. A hall keeps the sizeable holes this leaves in it.
* When several rooms point into the same area (a hall that divides into
  sections), the area is cut along the straight lines the plan draws across
  it from wall to wall, and each room gets the piece its point is in.
* For stairs and escalators, which plans draw as a run of parallel strokes,
  the box around the run of strokes at the point, when the area around the
  point is a hall's or a room's (or far larger than the run) and so is not
  the stairs' own.

Every outline is then simplified, so that the map shows rooms and hallways
and not their doors, closets and wall recesses:

* slivers and slits narrower than a small tolerance are closed up;
* a narrow pocket left between two mapped rooms or hallways (a closet, the
  thickness of a wall) is filled in, and goes to the neighbour whose corner
  or recess it fills;
* a short recess or bump in an otherwise straight wall is flattened;
* corners that hardly move the outline (by less than a third of the
  tolerance) are dropped. A real corner is kept: dropping it would turn the
  two walls that meet there into one slanted wall.

The tolerance is 0.6% of the size of the mapped part of the floor unless the
floor's "plan" entry gives "simplify" (in plan units).

Coordinates are a venue map's: x to the right and y DOWN from the top-left
corner of the page, in PDF points.

Only PDF plans are read. Needs pdfminer.six and shapely, which are installed
on first use. Makes no network access otherwise and writes nothing.
"""
from __future__ import annotations

import math
import subprocess
import sys
from collections import Counter
from pathlib import Path

# Kinds whose outline may come from a run of parallel strokes.
_STROKE_KINDS = ("stairs", "escalator")


# -----------------------------------------------------------------------------
# Geometry
# -----------------------------------------------------------------------------
def _area(ring) -> float:
    a = 0.0
    for i, (x0, y0) in enumerate(ring):
        x1, y1 = ring[(i + 1) % len(ring)]
        a += x0 * y1 - x1 * y0
    return abs(a) / 2


def _inside(p, ring) -> bool:
    x, y = p
    hit = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            hit = not hit
        j = i
    return hit


def _nearest_on_segment(p, a, b):
    """The point of segment a-b nearest to p, and its distance from p."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    d2 = dx * dx + dy * dy
    t = 0.0 if d2 == 0 else max(0.0, min(1.0, (
        (p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / d2))
    q = (a[0] + t * dx, a[1] + t * dy)
    return q, math.hypot(p[0] - q[0], p[1] - q[1])


def _nearest_edge(p, ring):
    """(distance, edge index, nearest point) of the ring edge nearest to p.
    Edge i runs from ring[i] to ring[i + 1]."""
    best = (float("inf"), -1, p)
    for i in range(len(ring)):
        q, d = _nearest_on_segment(p, ring[i], ring[(i + 1) % len(ring)])
        if d < best[0]:
            best = (d, i, q)
    return best


def _bbox(points):
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def _clean(ring, eps: float = 1e-6):
    """The ring without repeated consecutive points or a closing repeat."""
    out = []
    for p in ring:
        if not out or math.hypot(p[0] - out[-1][0], p[1] - out[-1][1]) > eps:
            out.append((float(p[0]), float(p[1])))
    while len(out) > 1 and math.hypot(out[0][0] - out[-1][0],
                                      out[0][1] - out[-1][1]) <= eps:
        out.pop()
    return out


def _no_hairs(ring, eps: float):
    """The ring without the points it runs out to and straight back from: a
    point whose two neighbours are within eps of each other."""
    ring = _clean(ring)
    again = True
    while again and len(ring) > 3:
        again = False
        for i in range(len(ring)):
            a, c = ring[i - 1], ring[(i + 1) % len(ring)]
            if math.hypot(a[0] - c[0], a[1] - c[1]) <= eps:
                ring = _clean(ring[:i] + ring[i + 1:])
                again = True
                break
    return ring


def _thin(points, tol):
    """An open run of points without those nearer than tol to the line
    between the points kept on either side. The two ends are kept."""
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        i, j = stack.pop()
        worst, far = -1, tol
        for k in range(i + 1, j):
            d = _nearest_on_segment(points[k], points[i], points[j])[1]
            if d > far:
                worst, far = k, d
        if worst >= 0:
            keep[worst] = True
            stack += [(i, worst), (worst, j)]
    return [p for p, k in zip(points, keep) if k]


def flatten_ring(ring, depth: float, span: float, fixed=()):
    """The ring without the short recesses and bumps of its straight walls: a
    run of corners that leaves a wall's line by no more than `depth` and comes
    back to the same line within `span` is dropped. A run holding a point of
    `fixed` is left alone."""
    ring = _clean(ring)
    if depth <= 0:
        return ring
    on = 0.1 * depth                    # how far off a line still counts as on it

    def off(q, a, ux, uy):
        return abs((q[0] - a[0]) * uy - (q[1] - a[1]) * ux)

    def held(q):
        return any(math.hypot(q[0] - f[0], q[1] - f[1]) < 1e-6 for f in fixed)

    changed = True
    while changed and len(ring) >= 7:
        changed = False
        n = len(ring)
        for i in range(n):
            a, b = ring[i - 1], ring[i]
            length = math.hypot(b[0] - a[0], b[1] - a[1])
            if length < on:
                continue
            ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
            # The run b .. c leaves the line of a-b and is back on it at c-d.
            for m in range(2, min(12, n - 3) + 1):
                run = [ring[(i + k) % n] for k in range(m + 1)]
                c, d = run[-1], ring[(i + m + 1) % n]
                if any(off(q, a, ux, uy) > depth for q in run):
                    break
                along = (c[0] - b[0]) * ux + (c[1] - b[1]) * uy
                if along > span:
                    break
                ahead = (d[0] - c[0]) * ux + (d[1] - c[1]) * uy
                if (along <= 0 or ahead <= on
                        or off(c, a, ux, uy) > on or off(d, a, ux, uy) > on
                        or max(off(q, a, ux, uy) for q in run) <= on
                        or any(held(q) for q in run)):
                    continue
                drop = {(i + k) % n for k in range(m + 1)}
                ring = [q for k, q in enumerate(ring) if k not in drop]
                changed = True
                break
            if changed:
                break
    return ring


def simplify_ring(ring, tol: float, fixed=()):
    """The ring with corners dropped that move it by less than tol. Points in
    `fixed` (corners shared with a neighbouring outline) are always kept."""
    ring = _clean(ring)
    n = len(ring)
    if n < 5 or tol <= 0:
        return ring
    anchors = {i for i, p in enumerate(ring)
               if any(math.hypot(p[0] - f[0], p[1] - f[1]) < 1e-6
                      for f in fixed)}

    def farthest(q):
        return max(range(n), key=lambda i: math.hypot(ring[i][0] - q[0],
                                                      ring[i][1] - q[1]))

    if not anchors:
        cx = sum(p[0] for p in ring) / n
        cy = sum(p[1] for p in ring) / n
        anchors.add(farthest((cx, cy)))
    if len(anchors) == 1:
        anchors.add(farthest(ring[next(iter(anchors))]))
    order = sorted(anchors)
    out = []
    for a, b in zip(order, order[1:] + [order[0] + n]):
        out += _thin([ring[k % n] for k in range(a, b + 1)], tol)[:-1]
    return out if len(out) >= 3 else ring


# -----------------------------------------------------------------------------
# Reading the plan
# -----------------------------------------------------------------------------
def _need(module: str, package: str) -> bool:
    """Import `module`, installing `package` first if it is missing."""
    import importlib
    try:
        importlib.import_module(module)
        return True
    except ImportError:
        pass
    print(f"[map] {package} not installed; installing it now to read the "
          "floor plan")
    try:
        subprocess.check_call([sys.executable, "-m", "pip", "install",
                               "--quiet", package])
        importlib.import_module(module)
        return True
    except Exception as e:  # pip missing, offline, ...
        print(f"[map] could not install {package} ({e})")
        return False


def _signed(ring) -> float:
    return sum(ring[i][0] * ring[(i + 1) % len(ring)][1]
               - ring[(i + 1) % len(ring)][0] * ring[i][1]
               for i in range(len(ring))) / 2


def _painted(rings, evenodd: bool):
    """The area one fill covers: its closed sub-paths put together by the
    fill rule (a sub-path inside another is a hole in it, or more of it)."""
    from shapely.geometry import Polygon
    parts = []
    for r in rings:
        r = _clean(r)
        if len(r) < 3:
            continue
        g = Polygon(r)
        if not g.is_valid:
            g = g.buffer(0)
        if not g.is_empty and g.area > 0:
            parts.append((g, _signed(r) > 0))
    if not parts:
        return None
    parts.sort(key=lambda t: -t[0].area)
    out = parts[0][0]
    outer = [parts[0]]
    for g, turn in parts[1:]:
        if evenodd:
            out = out.symmetric_difference(g)
            continue
        spot = g.representative_point()
        around = [o for o in outer if o[0].contains(spot)]
        if around and min(around, key=lambda o: o[0].area)[1] != turn:
            out = out.difference(g)       # wound the other way: a hole
        else:
            out = out.union(g)
            outer.append((g, turn))
    return None if out.is_empty else out


class Plan:
    """What one page of a plan draws.

    shapes    the filled areas in the order they are painted, each
              {"geom": shapely geometry, "area", "colour", "ring"}
    outlines  closed paths that are stroked, each {"ring", "area"}
    segments  straight pieces of stroked paths, each
              {"a": (x, y), "b": (x, y), "style": ..., "line": bool}; "line"
              marks a path that is one straight stroke on its own
    unit      a thousandth of the page diagonal, the yardstick for every
              tolerance here
    """

    def __init__(self, width: float, height: float):
        self.width = width
        self.height = height
        self.unit = math.hypot(width, height) / 1000
        self.shapes = []
        self.outlines = []
        self.segments = []
        self._areas: dict = {}

    def fill(self, rings, colour="", evenodd: bool = False) -> None:
        """Paint a fill: one closed ring, or several making up one path."""
        rings = [_clean(r) for r in rings]
        geom = _painted(rings, evenodd)
        if geom is not None:
            self.shapes.append({"geom": geom, "area": geom.area,
                                "colour": colour,
                                "ring": max(rings, key=_area)})

    def stroke(self, points, closed: bool = False, style=(0.0, "", True)) -> None:
        """Draw a stroked path through `points`."""
        ring = _clean(points) if closed else _run(points)
        if len(ring) < 2:
            return
        if closed and len(ring) >= 3 and _area(ring) > 0:
            self.outlines.append({"ring": ring, "area": _area(ring)})
        run = ring + [ring[0]] if closed and len(ring) > 2 else ring
        for a, b in zip(run, run[1:]):
            self.segments.append({"a": a, "b": b, "style": style,
                                  "line": len(ring) == 2})


def _run(points):
    """An open run of points without repeated consecutive ones."""
    out = []
    for p in points:
        q = (float(p[0]), float(p[1]))
        if not out or math.hypot(q[0] - out[-1][0], q[1] - out[-1][1]) > 1e-6:
            out.append(q)
    return out


def read_plan(path, page: int = 1):
    """The Plan for one page (1-based) of a PDF, or None if it can't be read."""
    path = Path(path)
    if path.suffix.lower() != ".pdf":
        print(f"[map] WARNING: {path.name} is not a PDF; only PDF plans can "
              "be read")
        return None
    if not (_need("pdfminer.high_level", "pdfminer.six")
            and _need("shapely", "shapely")):
        return None
    from pdfminer.pdfdevice import PDFDevice
    from pdfminer.pdfinterp import PDFPageInterpreter, PDFResourceManager
    from pdfminer.pdfpage import PDFPage
    from pdfminer.utils import apply_matrix_pt

    class Paths(PDFDevice):
        """Collects every path the page paints, in page coordinates."""

        def __init__(self, rsrcmgr):
            super().__init__(rsrcmgr)
            self.painted = []

        def paint_path(self, gstate, stroke, fill, evenodd, path):
            subs, cur = [], None
            for seg in path:
                op = seg[0]
                if op == "m":
                    cur = {"pts": [apply_matrix_pt(self.ctm, seg[1:3])],
                           "closed": False}
                    subs.append(cur)
                elif cur is None:
                    continue
                elif op == "h":
                    cur["closed"] = True
                elif op == "l":
                    cur["pts"].append(apply_matrix_pt(self.ctm, seg[1:3]))
                else:                       # a curve: follow it in six steps
                    p0 = cur["pts"][-1]
                    nums = [apply_matrix_pt(self.ctm, seg[i:i + 2])
                            for i in range(1, len(seg), 2)]
                    if op == "c":
                        p1, p2, p3 = nums
                    elif op == "v":
                        p1, (p2, p3) = p0, nums
                    else:                   # "y"
                        (p1, p3), p2 = nums, nums[1]
                    for k in range(1, 7):
                        t = k / 6
                        w = ((1 - t) ** 3, 3 * t * (1 - t) ** 2,
                             3 * t * t * (1 - t), t ** 3)
                        cur["pts"].append(tuple(
                            w[0] * p0[i] + w[1] * p1[i] + w[2] * p2[i]
                            + w[3] * p3[i] for i in (0, 1)))
            self.painted.append({
                "subs": subs, "stroke": bool(stroke), "fill": bool(fill),
                "evenodd": bool(evenodd),
                "colour": (str(getattr(gstate.ncs, "name", "")),
                           str(gstate.ncolor)),
                "style": (round(float(gstate.linewidth or 0), 2),
                          str(gstate.scolor), bool(stroke))})

    try:
        with open(path, "rb") as fh:
            pages = list(PDFPage.get_pages(fh, pagenos=[page - 1]))
            if not pages:
                print(f"[map] WARNING: {path.name} has no page {page}")
                return None
            rsrcmgr = PDFResourceManager()
            device = Paths(rsrcmgr)
            PDFPageInterpreter(rsrcmgr, device).process_page(pages[0])
    except Exception as e:
        print(f"[map] WARNING: could not read {path.name} ({e})")
        return None
    x0, y0, x1, y1 = pages[0].mediabox
    width, height = x1 - x0, y1 - y0
    if (pages[0].rotate or 0) % 180 == 90:
        width, height = height, width
    plan = Plan(width, height)

    for op in device.painted:
        subs = [([(float(x), height - float(y)) for x, y in sub["pts"]],
                 sub["closed"]) for sub in op["subs"]]
        if op["fill"]:
            plan.fill([pts for pts, _ in subs if len(_clean(pts)) >= 3],
                      op["colour"], op["evenodd"])
        for pts, closed in subs:
            if op["stroke"]:
                plan.stroke(pts, closed, op["style"])
            elif len(_run(pts)) == 2 and len(_clean(pts)) == 2:
                plan.stroke(pts, False, (0.0, "", False))   # an unstroked line
    _drop_second_copy(plan)
    return plan


def _drop_second_copy(plan) -> None:
    """Some plans hold their whole drawing twice, the second a hair's breadth
    from the first. Keep the first: two copies would double every stroke and
    put two shapes at every point."""
    u = plan.unit
    buckets: dict = {}
    votes = Counter()
    sums: dict = {}
    n_big = 0

    def same(r, s, dx, dy, tol):
        return len(r) == len(s) and all(
            abs(q[0] - p[0] - dx) <= tol and abs(q[1] - p[1] - dy) <= tol
            for p, q in zip(r, s))

    for s in plan.shapes:
        r = s["ring"]
        if len(r) < 5:
            continue
        n_big += 1
        bx = _bbox(r)
        key = (len(r), round(bx[2] - bx[0]), round(bx[3] - bx[1]))
        for e in buckets.get(key, ()):
            dx, dy = r[0][0] - e[0][0], r[0][1] - e[0][1]
            if 0 < math.hypot(dx, dy) <= 10 * u and same(e, r, dx, dy, 0.05 * u):
                k = (round(dx / u, 1), round(dy / u, 1))
                votes[k] += 1
                sx, sy = sums.get(k, (0.0, 0.0))
                sums[k] = (sx + dx, sy + dy)
                break
        buckets.setdefault(key, []).append(r)
    if not votes:
        return
    k, n = votes.most_common(1)[0]
    if n < 3 or n < n_big / 4:
        return
    dx, dy = sums[k][0] / n, sums[k][1] / n
    tol = 0.15 * u

    for name in ("shapes", "outlines"):
        kept, seen = [], {}
        for s in getattr(plan, name):
            r = s["ring"]
            key = (len(r), round(s["area"] / (u * u)))
            twins = [e for kk in (key, (key[0], key[1] - 1), (key[0], key[1] + 1))
                     for e in seen.get(kk, ())]
            if any(same(e, r, dx, dy, tol) for e in twins):
                continue
            seen.setdefault(key, []).append(r)
            kept.append(s)
        setattr(plan, name, kept)

    cell = 2 * u
    kept, grid = [], {}
    for s in plan.segments:
        ax, ay = s["a"][0] - dx, s["a"][1] - dy
        bx_, by_ = s["b"][0] - dx, s["b"][1] - dy
        ci, cj = int(ax // cell), int(ay // cell)
        twin = False
        for i in (ci - 1, ci, ci + 1):
            for j in (cj - 1, cj, cj + 1):
                for e in grid.get((i, j), ()):
                    if (abs(e["a"][0] - ax) <= tol and abs(e["a"][1] - ay) <= tol
                            and abs(e["b"][0] - bx_) <= tol
                            and abs(e["b"][1] - by_) <= tol):
                        twin = True
        if twin:
            continue
        grid.setdefault((int(s["a"][0] // cell), int(s["a"][1] // cell)),
                        []).append(s)
        kept.append(s)
    plan.segments = kept


# -----------------------------------------------------------------------------
# What the plan draws at a point
# -----------------------------------------------------------------------------
def _area_at(plan, p):
    """The area the plan shows around p: {"geom": a polygon, "top": index of
    the shape p is seen on, "of": indexes of every shape that makes it up}.
    None when nothing is drawn there."""
    from shapely.geometry import Point, Polygon
    spot = Point(p)
    speck = 9 * plan.unit ** 2            # dots, door swings
    top = None
    for i, s in enumerate(plan.shapes):
        if s["area"] >= speck and s["geom"].contains(spot):
            top = i
    if top is None:
        ring = min((o for o in plan.outlines
                    if o["area"] >= speck and _inside(p, o["ring"])),
                   key=lambda o: o["area"], default=None)
        if ring is None:
            return None
        return {"geom": Polygon(ring["ring"]), "top": id(ring), "of": {id(ring)}}
    if top in plan._areas:
        return plan._areas[top]

    def boxes_meet(a, b):
        return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]

    # A shape of the same colour that lies partly over this one and partly
    # off it is more of the same area (a patch painted over a wall, or the part
    # of the floor the patch was painted on). One that lies wholly inside is
    # something of its own drawn on the floor, a stairwell say, and is not.
    first = plan.shapes[top]
    colour = first["colour"]

    def overlap(a, b):
        if not boxes_meet(a["geom"].bounds, b["geom"].bounds):
            return 0.0
        return (a["geom"].intersection(b["geom"]).area
                / min(a["area"], b["area"]))

    group = [top] + [i for i, s in enumerate(plan.shapes)
                     if i != top and s["colour"] == colour
                     and s["area"] >= speck
                     and 0.2 <= overlap(s, first) < 0.98]
    # Whatever is painted over it afterwards hides it, unless it is a small
    # thing or one of those shapes of its own colour drawn inside it.
    least = 0.01 * first["area"]
    seen = None
    for i in group:
        m = plan.shapes[i]
        g = m["geom"]
        for j in range(i + 1, len(plan.shapes)):
            s = plan.shapes[j]
            if j in group or s["area"] < least:
                continue
            if not boxes_meet(s["geom"].bounds, g.bounds):
                continue
            if s["colour"] == colour and overlap(s, m) >= 0.98:
                continue
            g = g.difference(s["geom"])
        seen = g if seen is None else seen.union(g)
    parts = [q for q in getattr(seen, "geoms", [seen])
             if q.geom_type == "Polygon" and not q.is_empty]
    if not parts:
        return None
    here = [q for q in parts if q.contains(spot)]
    geom = here[0] if here else min(parts, key=lambda q: q.distance(spot))
    found = {"geom": geom, "top": top, "of": set(group)}
    plan._areas[top] = found
    return found


def _tidy(geom, by: float, p):
    """The polygon with slits and slivers narrower than 2 x `by` closed up or
    shaved off, corners left square."""
    if by <= 0:
        return geom
    from shapely.geometry import Point
    g = geom.buffer(by, join_style=2).buffer(-2 * by, join_style=2)
    g = g.buffer(by, join_style=2)
    parts = [q for q in getattr(g, "geoms", [g])
             if q.geom_type == "Polygon" and not q.is_empty]
    if not parts:
        return geom
    spot = Point(p)
    here = [q for q in parts if q.contains(spot)]
    return here[0] if here else max(parts, key=lambda q: q.area)


def _fill_gaps(picks: dict, floor: list, reach: float) -> None:
    """Fill the narrow pockets left between rooms and hallways: a closet, a
    recess, the thickness of a wall. `picks` maps an area's index to its
    (ring, holes, fixed) and is changed in place; `floor` lists the indexes
    of the rooms and hallways. A pocket is whatever lies within `reach` of
    floor on two sides and touches at least two of those areas. It goes to
    the neighbour whose corner or recess it fills (the one whose convex hull
    holds most of it), and between equals to the one it borders longest."""
    from shapely.geometry import Polygon
    from shapely.ops import unary_union

    def poly(i):
        ring, holes, _ = picks[i]
        g = Polygon(ring, holes)
        return g if g.is_valid else g.buffer(0)

    geoms = {i: poly(i) for i in floor}
    geoms = {i: g for i, g in geoms.items()
             if g.geom_type == "Polygon" and not g.is_empty}
    if len(geoms) < 2 or reach <= 0:
        return
    whole = unary_union(list(geoms.values()))
    gaps = whole.buffer(reach, join_style=2).buffer(-reach, join_style=2)
    gaps = gaps.difference(whole)
    rest = [poly(i) for i in picks if i not in geoms]
    if rest:
        gaps = gaps.difference(unary_union(rest))
    edge = 0.05 * reach

    def polygons(g):
        return [q for q in getattr(g, "geoms", [g])
                if q.geom_type == "Polygon" and q.area > edge * edge]

    # A pocket may trail a hair-thin strip, where two walls that should meet
    # just miss each other. Such a strip is a gap of its own: left on the
    # pocket it would go to the pocket's neighbour, and show there as a spike
    # running along a wall that is not that neighbour's.
    pieces = []
    for gap in polygons(gaps):
        body = gap.buffer(-edge, join_style=2).buffer(edge, join_style=2)
        strips = []
        for s in polygons(gap.difference(body)):
            x0, y0, x1, y1 = s.bounds
            if math.hypot(x1 - x0, y1 - y0) > reach:
                strips.append(s)
        if strips:
            gap = gap.difference(unary_union(strips))
        pieces += polygons(gap) + strips
    grown = set()
    for gap in sorted(pieces, key=lambda g: -g.area):
        near = gap.buffer(edge, join_style=2)
        beside = []
        for i, g in geoms.items():
            border = near.intersection(g).area / edge
            if border > 0.25 * reach:
                held = gap.intersection(g.convex_hull).area / gap.area
                beside.append((round(held, 1), border, i))
        if len(beside) < 2:
            continue
        i = max(beside)[2]
        joined = geoms[i].union(gap)
        parts = [q for q in getattr(joined, "geoms", [joined])
                 if q.geom_type == "Polygon"]
        if parts:
            geoms[i] = max(parts, key=lambda q: q.area)
            grown.add(i)
    for i in grown:
        # A strip that runs on past the area it went to is left sticking out
        # of it, with no width to speak of. Those hairs come off.
        g = geoms[i]
        bare = polygons(g.buffer(-edge, join_style=2).buffer(edge, join_style=2))
        if bare:
            g = max(bare, key=lambda q: q.area)
        keep = min((_area(h) for h in picks[i][1]), default=None)
        holes = [list(h.coords) for h in g.interiors
                 if keep is not None and _area(list(h.coords)) >= 0.5 * keep]
        picks[i] = (_no_hairs(list(g.exterior.coords), edge), holes,
                    picks[i][2])


def _strokes_at(plan, p):
    """The box around the run of parallel strokes at p (how plans draw stairs
    and escalators), or None."""
    u = plan.unit
    near = [(d, s) for s in plan.segments if s["line"] and s["style"][2]
            for d in [_nearest_on_segment(p, s["a"], s["b"])[1]] if d <= 4 * u]
    if not near:
        return None
    seed = min(near, key=lambda t: t[0])[1]

    def vec(s):
        return s["b"][0] - s["a"][0], s["b"][1] - s["a"][1]

    dx, dy = vec(seed)
    length = math.hypot(dx, dy)
    if length == 0:
        return None
    tx, ty = dx / length, dy / length          # along the strokes
    nx, ny = -ty, tx                           # across them

    def span(s):
        a = s["a"][0] * tx + s["a"][1] * ty
        b = s["b"][0] * tx + s["b"][1] * ty
        return min(a, b), max(a, b)

    def across(s):
        return ((s["a"][0] + s["b"][0]) / 2 * nx
                + (s["a"][1] + s["b"][1]) / 2 * ny)

    def beside(s, t):
        (a0, a1), (b0, b1) = span(s), span(t)
        return min(a1, b1) - max(a0, b0) >= 0.3 * min(a1 - a0, b1 - b0)

    reach = 40 * u
    pool = []
    for s in plan.segments:
        if not s["line"] or s["style"] != seed["style"]:
            continue
        if abs(s["a"][0] - p[0]) > reach or abs(s["a"][1] - p[1]) > reach:
            continue
        sx, sy = vec(s)
        sl = math.hypot(sx, sy)
        if not (0.4 * length <= sl <= 2.5 * length):
            continue
        if abs(sx * ty - sy * tx) / sl > 0.14:          # about 8 degrees
            continue
        pool.append(s)
    gaps = [abs(across(s) - across(seed)) for s in pool
            if s is not seed and beside(s, seed)]
    gaps = [g for g in gaps if g > 1e-6]
    if not gaps or min(gaps) > 6 * u:
        return None
    step = 1.6 * min(gaps)
    run, todo = [seed], [seed]
    rest = [s for s in pool if s is not seed]
    while todo:
        m = todo.pop()
        still = []
        for s in rest:
            if beside(s, m) and abs(across(s) - across(m)) <= step:
                run.append(s)
                todo.append(s)
            else:
                still.append(s)
        rest = still
    if len(run) < 3:
        return None
    along = [v for s in run for v in span(s)]
    over = [q[0] * nx + q[1] * ny for s in run for q in (s["a"], s["b"])]
    a0, a1, c0, c1 = min(along), max(along), min(over), max(over)
    return [(a * tx + c * nx, a * ty + c * ny)
            for a, c in ((a0, c0), (a1, c0), (a1, c1), (a0, c1))]


def _dividers(plan, ring):
    """Straight lines the plan draws across the shape from wall to wall, the
    longest first, each as the two points where it meets the outline. A line
    drawn in pieces (dashes, or a gap for a door) counts as one, and a line
    that runs on past the outline is cut off at it."""
    u = plan.unit
    tol = 1.5 * u
    n = len(ring)
    x0, y0, x1, y1 = _bbox(ring)
    pad = 6 * u

    segs = []
    for s in plan.segments:
        a, b = s["a"], s["b"]
        if (max(a[0], b[0]) < x0 - pad or min(a[0], b[0]) > x1 + pad
                or max(a[1], b[1]) < y0 - pad or min(a[1], b[1]) > y1 + pad):
            continue
        mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        if all(_nearest_edge(q, ring)[0] <= 0.5 * u for q in (a, b, mid)):
            continue                      # part of the outline itself
        if math.hypot(b[0] - a[0], b[1] - a[1]) > 0:
            segs.append((a, b))

    def frame(s):
        (ax, ay), (bx, by) = s
        length = math.hypot(bx - ax, by - ay)
        return (bx - ax) / length, (by - ay) / length, length

    frames = [frame(s) for s in segs]
    parent = list(range(len(segs)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    # Join pieces that lie on one line with no more than a door's width
    # between them.
    for i in range(len(segs)):
        for j in range(i + 1, len(segs)):
            lo, hi = (i, j) if frames[i][2] >= frames[j][2] else (j, i)
            tx, ty, length = frames[lo]
            ox, oy = segs[lo][0]
            proj = []
            for q in segs[hi]:
                rx, ry = q[0] - ox, q[1] - oy
                if abs(rx * ty - ry * tx) > 0.4 * u:
                    break
                proj.append(rx * tx + ry * ty)
            else:
                if max(min(proj) - length, -max(proj), 0) <= 6 * u:
                    parent[find(i)] = find(j)

    groups: dict = {}
    for i in range(len(segs)):
        groups.setdefault(find(i), []).append(i)
    out = []
    for members in groups.values():
        lead = max(members, key=lambda i: frames[i][2])
        tx, ty, _ = frames[lead]
        ox, oy = segs[lead][0]
        reach = [(q[0] - ox) * tx + (q[1] - oy) * ty
                 for i in members for q in segs[i]]
        lo, hi = min(reach) - tol, max(reach) + tol
        if hi - lo < 6 * u:
            continue
        # Where the line meets the outline, within the stretch it is drawn.
        meets = []
        for k in range(n):
            p, q = ring[k], ring[(k + 1) % n]
            ex, ey = q[0] - p[0], q[1] - p[1]
            den = tx * ey - ty * ex
            if abs(den) < 1e-12:
                continue
            t = ((p[0] - ox) * ey - (p[1] - oy) * ex) / den
            w = ((p[0] - ox) * ty - (p[1] - oy) * tx) / den
            if -1e-9 <= w <= 1 + 1e-9 and lo <= t <= hi:
                meets.append(t)
        meets.sort()
        for t1, t2 in zip(meets, meets[1:]):
            if t2 - t1 <= 6 * u:
                continue
            tm = (t1 + t2) / 2
            mid = (ox + tm * tx, oy + tm * ty)
            if _inside(mid, ring) and _nearest_edge(mid, ring)[0] > tol:
                out.append((t2 - t1, (ox + t1 * tx, oy + t1 * ty),
                            (ox + t2 * tx, oy + t2 * ty)))
    out.sort(key=lambda t: -t[0])
    return [(a, b) for _, a, b in out]


def _cut(ring, a, b, tol):
    """The two rings a straight cut from a to b leaves, with the cut's ends
    as they fall on the ring; or None when a-b does not cross the ring."""
    da, ia, qa = _nearest_edge(a, ring)
    db, ib, qb = _nearest_edge(b, ring)
    if da > tol or db > tol or ia == ib:
        return None
    if ia > ib:
        ia, ib, qa, qb = ib, ia, qb, qa
    one = _clean([qa] + ring[ia + 1:ib + 1] + [qb])
    two = _clean([qb] + ring[ib + 1:] + ring[:ia + 1] + [qa])
    if len(one) < 3 or len(two) < 3:
        return None
    return one, two, qa, qb


def _share(plan, ring, seeds):
    """Cut a shape that several rooms point into along its dividers. Returns
    one (ring, shared corners) per seed, in order; rooms the plan draws no
    divider between come back with the same ring."""
    pieces = [(ring, [])]
    total = _area(ring)
    for a, b in _dividers(plan, ring):
        if all(sum(_inside(s, r) for s in seeds) <= 1 for r, _ in pieces):
            break
        nxt = []
        for r, corners in pieces:
            cut = None
            if sum(_inside(s, r) for s in seeds) > 1:
                cut = _cut(r, a, b, 1.5 * plan.unit)
            if cut:
                one, two, qa, qb = cut
                if (min(_area(one), _area(two)) >= 0.03 * total
                        and any(_inside(s, one) for s in seeds)
                        and any(_inside(s, two) for s in seeds)):
                    nxt.append((one, corners + [qa, qb]))
                    nxt.append((two, corners + [qa, qb]))
                    continue
            nxt.append((r, corners))
        pieces = nxt
    out = []
    for s in seeds:
        hit = [pc for pc in pieces if _inside(s, pc[0])]
        out.append(hit[0] if hit else (ring, []))
    return out


# -----------------------------------------------------------------------------
# A floor
# -----------------------------------------------------------------------------
_PLANS: dict = {}


def _plan_for(path: Path, page: int):
    key = (str(path), page)
    if key not in _PLANS:
        _PLANS[key] = read_plan(path, page)
    return _PLANS[key]


def _round(ring):
    return [[round(x, 1), round(y, 1)] for x, y in ring]


def fill_floor(floor: dict, data_dir, log=print) -> list:
    """The floor's areas, with an outline worked out for each one that names
    only a point. `floor` is one entry of a venue map that has a "plan"; the
    plan file is looked for in `data_dir`. Areas that already have "points",
    and entrances, pass through as they are. An area whose outline can't be
    found comes back without one, and a line is logged."""
    areas = [dict(a) for a in floor.get("areas") or [] if isinstance(a, dict)]
    spec = floor.get("plan")
    if not isinstance(spec, dict) or not spec.get("file"):
        return areas

    def seed_of(a):
        at = a.get("at")
        if (a.get("kind") == "entrance" or a.get("points")
                or not isinstance(at, (list, tuple)) or len(at) != 2):
            return None
        try:
            return float(at[0]), float(at[1])
        except (TypeError, ValueError):
            return None

    wanted = [(i, seed_of(a)) for i, a in enumerate(areas)]
    wanted = [(i, p) for i, p in wanted if p]
    if not wanted:
        return areas
    label = " / ".join(x for x in (str(floor.get("building") or "").strip(),
                                   str(floor.get("floor") or "").strip()) if x)
    path = Path(data_dir) / str(spec["file"]) if data_dir else None
    if path is None or not path.is_file():
        log(f"[map] WARNING: {label}: the plan {spec['file']!r} is not in "
            "data/, so its areas are left off the map")
        return areas
    try:
        page = int(spec.get("page") or 1)
    except (TypeError, ValueError):
        page = 1
    plan = _plan_for(path, page)
    if plan is None:
        return areas

    # What the plan shows at each point.
    found = {i: _area_at(plan, p) for i, p in wanted}
    floors = set()
    for i, _ in wanted:
        if found[i] and areas[i].get("kind") in ("hall", "room"):
            floors |= found[i]["of"]
    boxes: dict = {}
    for i, p in wanted:
        a, got = areas[i], found[i]
        box = _strokes_at(plan, p) if a.get("kind") in _STROKE_KINDS else None
        if box and (got is None or got["top"] in floors
                    or got["geom"].area > 30 * _area(box)):
            boxes[i] = box
        elif got is None:
            log(f"[map] WARNING: {label}: the plan draws nothing closed "
                f"around {list(p)} ({a.get('name') or a.get('kind')})")
    taken = [i for i, _ in wanted if i in boxes or found[i]]
    if not taken:
        return areas

    tol = spec.get("simplify")
    if not isinstance(tol, (int, float)) or isinstance(tol, bool) or tol < 0:
        x0, y0, x1, y1 = _bbox([q for i in taken for q in (
            boxes[i] if i in boxes else found[i]["geom"].exterior.coords)])
        tol = 0.006 * math.hypot(x1 - x0, y1 - y0)

    def simple(ring, fixed=()):
        by = min(tol, 0.1 * math.sqrt(_area(ring)))
        ring = flatten_ring(ring, 1.5 * by, 6 * by, fixed)
        # Dropping a corner turns the walls either side of it into one slanted
        # wall, so only corners that hardly move the outline are dropped.
        return simplify_ring(ring, by / 3, fixed)

    def tidy(geom, p):
        return _tidy(geom, min(tol / 2, 0.05 * math.sqrt(geom.area)), p)

    picks: dict = {}                        # area index -> (ring, holes, fixed)
    shared: dict = {}
    for i, p in wanted:
        if i in boxes:
            picks[i] = (boxes[i], [], [])
        elif found[i] and areas[i].get("kind") == "room":
            shared.setdefault(found[i]["top"], []).append((i, p))
        elif found[i]:
            geom = tidy(found[i]["geom"], p)
            holes = []
            if areas[i].get("kind") == "hall":
                holes = [list(h.coords) for h in geom.interiors
                         if _area(list(h.coords)) >= 0.02 * geom.area]
            picks[i] = (list(geom.exterior.coords), holes, [])
    for members in shared.values():
        first, p0 = members[0]
        ring = _clean(list(tidy(found[first]["geom"], p0).exterior.coords))
        if len(members) == 1:
            picks[first] = (ring, [], [])
            continue
        parts = _share(plan, ring, [p for _, p in members])
        for (i, _), (piece, corners) in zip(members, parts):
            picks[i] = (piece, [], corners)
        for n, (i, _) in enumerate(members):
            same = [areas[j].get("name") for (j, _), part in zip(members, parts)
                    if j > i and part[0] is parts[n][0]]
            if same:
                log(f"[map] WARNING: {label}: the plan draws no dividing line "
                    f"between {areas[i].get('name')!r} and "
                    + ", ".join(repr(x) for x in same)
                    + "; they share one outline")

    _fill_gaps(picks, [i for i in picks
                       if areas[i].get("kind") in ("hall", "room")], 1.5 * tol)
    for i, (ring, holes, fixed) in picks.items():
        a = areas[i]
        a["points"] = _round(simple(ring, fixed))
        hs = [_round(simple(h)) for h in holes]
        if hs:
            a["holes"] = hs
        a.pop("at", None)
    return areas
