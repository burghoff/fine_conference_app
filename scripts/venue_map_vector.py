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

A plan that is a line drawing, with nothing painted, says "lines" in its
"plan" entry. An area is then the space its walls enclose around the point:
the strokes and the edges of what is painted are walls, a wall drawn in
pieces (dashes, a doorway) is joined across openings no wider than "gaps",
"close" adds lines of the curator's own, and "ignore" points out lines that
are not walls. Small symbols (a sign, a drinking fountain, a column) are not
walls. Rooms divided only by a tick at each wall are cut between the ticks,
and stairs and escalators are the box around their hatching.

A floor drawn at a slant gives "straighten": three corners of a rectangle as
the page draws it, and its true size. Its outlines are taken from the plan
as it reads once straightened, and all its coordinates come back straight.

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
        self.frame = (0.0, 0.0, float(width), float(height))
        self._areas: dict = {}
        self._walls = None
        self._spaces: dict = {}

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
# A plan drawn in lines
# -----------------------------------------------------------------------------
def _blank(colour) -> bool:
    """Whether a colour is the page's own: white, in any colour space."""
    import re
    if isinstance(colour, (tuple, list)):
        colour = colour[-1]
    nums = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", str(colour))]
    if len(nums) == 4:
        return max(nums) <= 0.01
    return len(nums) in (1, 3) and min(nums) >= 0.99


def _wall_lines(plan) -> list:
    """What a plan drawn in lines shows as walls, as [((x, y), (x, y)), ...]:
    every stroke, and the edge of every filled shape that is not the page's
    own colour. Filled shapes no bigger than a letter or a symbol are left
    out, unless they are a thin straight bar (a short wall drawn as a filled
    shape); so is anything painted white."""
    if plan._walls is None:
        u = plan.unit
        least = 12 * u

        def bar(ring):
            if len(ring) != 4:
                return False
            (ax, ay), (bx, by), (cx, cy) = ring[:3]
            one, two = math.hypot(bx - ax, by - ay), math.hypot(cx - bx, cy - by)
            square = abs((bx - ax) * (cx - bx) + (by - ay) * (cy - by))
            return (min(one, two) <= 1.2 * u and max(one, two) >= 3 * u
                    and square <= 0.05 * one * two)

        out = []
        for s in plan.segments:
            if s["style"][2] and not _blank(s["style"][1]):
                out.append((s["a"], s["b"]))
        for s in plan.shapes:
            if _blank(s["colour"]):
                continue
            x0, y0, x1, y1 = s["geom"].bounds
            if max(x1 - x0, y1 - y0) <= least and not bar(s["ring"]):
                continue
            for part in getattr(s["geom"], "geoms", [s["geom"]]):
                if part.geom_type != "Polygon":
                    continue
                for ring in (part.exterior, *part.interiors):
                    pts = list(ring.coords)
                    out += [(a, b) for a, b in zip(pts, pts[1:]) if a != b]
        plan._walls = out
    return plan._walls


def _bridges(lines, gap: float, u: float) -> list:
    """Lines across the openings of walls that are drawn in pieces: one
    between every two pieces that lie end to end on one straight line with no
    more than `gap` between them (the dashes of a movable wall, a doorway)."""
    import numpy as np
    import shapely
    from shapely import STRtree
    if not lines or gap <= 0:
        return []
    a = np.array([ln[0] for ln in lines], dtype=float)
    b = np.array([ln[1] for ln in lines], dtype=float)
    length = np.hypot(*(b - a).T)
    keep = length > 0.5 * u
    a, b, length = a[keep], b[keep], length[keep]
    n = len(a)
    if n < 2:
        return []
    t = (b - a) / length[:, None]
    # Each end, the other end of its piece, and the way the line runs on.
    end = np.vstack([a, b])
    other = np.vstack([b, a])
    out = np.vstack([-t, t])
    owner = np.concatenate([np.arange(n), np.arange(n)])
    span = np.concatenate([length, length])
    slack = 0.4 * u
    probes = shapely.buffer(
        shapely.linestrings(np.stack([end, end + gap * out], axis=1)),
        slack, cap_style="flat")
    tree = STRtree(shapely.points(end))
    i, j = tree.query(probes, predicate="intersects")
    ok = owner[i] != owner[j]
    i, j = i[ok], j[ok]
    reach = end[j] - end[i]
    along = (reach * out[i]).sum(axis=1)
    # End to end: the other piece starts ahead and runs on the same way.
    ahead = ((other[j] - end[j]) * out[i]).sum(axis=1)
    ok = (along > 1e-6) & (along <= gap) & (ahead > 0)
    # On one line: both ends of the shorter piece lie on the longer one's.
    lead = np.where(span[i] >= span[j], i, j)
    rest = np.where(span[i] >= span[j], j, i)

    def off(p, k):
        d = p - end[k]
        return np.abs(d[:, 0] * out[k][:, 1] - d[:, 1] * out[k][:, 0])

    ok &= (off(end[rest], lead) <= slack) & (off(other[rest], lead) <= slack)
    ok &= i < j
    return [((float(p[0]), float(p[1])), (float(q[0]), float(q[1])))
            for p, q in zip(end[i[ok]], end[j[ok]])]


def _spaces(plan, walls, gap: float):
    """The spaces the lines `walls` enclose: (parts, r), the page less the
    walls widened by r on either side, cut into its separate pieces. Openings
    up to `gap` wide in a wall drawn in pieces are closed."""
    key = (round(gap, 3), id(walls))
    if key not in plan._spaces:
        import numpy as np
        import shapely
        u = plan.unit
        r = 0.75 * u
        lines = list(walls)
        # Hatching is not a wall in pieces: a stroke of it that happens to
        # lie in line with a wall nearby is not joined to that wall.
        hatches = _hatches(plan)
        plain = lines
        if hatches and lines:
            inside = shapely.contains(
                shapely.union_all(hatches).buffer(0.5 * u),
                shapely.linestrings(np.array(lines, dtype=float)))
            plain = [ln for ln, hatch in zip(lines, inside) if not hatch]
        lines += _bridges(plain, gap, u)
        x0, y0, x1, y1 = plan.frame
        page = shapely.box(x0, y0, x1, y1)
        if lines:
            walls = shapely.union_all(shapely.buffer(
                shapely.linestrings(np.array(lines, dtype=float)), r,
                cap_style="square", join_style="mitre"))
            page = page.difference(walls)
        parts = [q for q in getattr(page, "geoms", [page])
                 if q.geom_type == "Polygon" and not q.is_empty]
        plan._spaces[key] = (parts, r)
    return plan._spaces[key]


def _symbols(lines, u: float) -> set:
    """Which of `lines` (by position in the list) make up symbols and not
    walls: a run of six or more lines joined end to end that is no bigger
    than a letter. A drinking fountain, a door's swing and a figure on a
    sign are drawn so; a wall is longer, and a dash or a tick is one line."""
    ends = {}
    for n, ln in enumerate(lines):
        for x, y in ln:
            ends.setdefault((round(x, 1), round(y, 1)), []).append(n)
    seen, out = set(), set()
    for start in range(len(lines)):
        if start in seen:
            continue
        seen.add(start)
        todo, run = [start], []
        while todo:
            n = todo.pop()
            run.append(n)
            for x, y in lines[n]:
                for m in ends[(round(x, 1), round(y, 1))]:
                    if m not in seen:
                        seen.add(m)
                        todo.append(m)
        if len(run) < 6:
            continue
        xs = [x for n in run for x, _ in lines[n]]
        ys = [y for n in run for _, y in lines[n]]
        if max(max(xs) - min(xs), max(ys) - min(ys)) <= 16 * u:
            out.update(run)
    return out


def _walls_of(plan, close, ignore) -> list:
    """The plan's walls as one floor reads them: with the curator's own lines
    (`close`), without the symbols drawn on it, and without what is drawn
    through a point of `ignore`: the line there and the lines joined to it
    end to end, which make up one thing drawn (a leader from a caption, the
    frame of a stand)."""
    key = ("walls", tuple(close), tuple(ignore))
    if key not in plan._spaces:
        if "plain" not in plan._spaces:
            lines = _wall_lines(plan)
            symbols = _symbols(lines, plan.unit)
            plan._spaces["plain"] = [ln for n, ln in enumerate(lines)
                                     if n not in symbols]
        lines = plan._spaces["plain"]
        if ignore:
            reach = plan.unit
            ends = {}
            for n, ln in enumerate(lines):
                for x, y in ln:
                    ends.setdefault((round(x, 1), round(y, 1)), []).append(n)
            out = {n for n, ln in enumerate(lines)
                   if any(_nearest_on_segment(p, ln[0], ln[1])[1] <= reach
                          for p in ignore)}
            todo = list(out)
            while todo:
                for x, y in lines[todo.pop()]:
                    for n in ends[(round(x, 1), round(y, 1))]:
                        if n not in out:
                            out.add(n)
                            todo.append(n)
            lines = [ln for n, ln in enumerate(lines) if n not in out]
        plan._spaces[key] = list(lines) + list(close)
    return plan._spaces[key]


def _space_at(plan, p, walls, gap: float):
    """The space the lines `walls` enclose around p, as _area_at gives an
    area. None when p is on a line. A space that runs out to the edge of the
    page is not enclosed, and comes back as {"open": True}."""
    from shapely.geometry import Point
    parts, r = _spaces(plan, walls, gap)
    spot = Point(p)
    for k, part in enumerate(parts):
        if part.contains(spot):
            break
    else:
        return None
    x0, y0, x1, y1 = plan.frame
    bx = part.bounds
    edge = 1e-6
    if (bx[0] <= x0 + edge or bx[1] <= y0 + edge
            or bx[2] >= x1 - edge or bx[3] >= y1 - edge):
        return {"open": True}
    key = ("space", id(parts), k)
    if key not in plan._areas:
        geom = part.buffer(r, join_style=2)
        whole = [q for q in getattr(geom, "geoms", [geom])
                 if q.geom_type == "Polygon" and q.contains(spot)]
        plan._areas[key] = ({"geom": whole[0], "top": key, "of": {key}}
                            if whole else None)
    return plan._areas[key]


def _hatches(plan) -> list:
    """The patches of hatching on a plan in lines, which is how it draws
    stairs and escalators: strokes set so close that, widened a little, they
    run together. Walls, being single lines, do not."""
    import numpy as np
    import shapely
    u = plan.unit
    if "hatch" not in plan._spaces:
        lines = _wall_lines(plan)
        patches = []
        if lines:
            inked = shapely.union_all(shapely.buffer(
                shapely.linestrings(np.array(lines, dtype=float)), 1.25 * u,
                cap_style="flat"))
            solid = inked.buffer(-2 * u).buffer(2 * u)
            patches = [q for q in getattr(solid, "geoms", [solid])
                       if q.geom_type == "Polygon"
                       and q.area > 16 * u * u]
        plan._spaces["hatch"] = patches
    return plan._spaces["hatch"]


def _hatch_at(plan, p):
    """The box around the hatching at p (see _hatches). None when there is
    no such patch at p or within a few units of it."""
    from shapely.geometry import Point
    u = plan.unit
    spot = Point(p)
    near = [(q.distance(spot), q) for q in _hatches(plan)]
    near = [t for t in near if t[0] <= 4 * u]
    if not near:
        return None
    patch = min(near, key=lambda t: t[0])[1]
    box = patch.minimum_rotated_rectangle
    if box.geom_type != "Polygon" or patch.area < 0.5 * box.area:
        return None
    return _clean(list(box.exterior.coords))


# -----------------------------------------------------------------------------
# A plan drawn at a slant
# -----------------------------------------------------------------------------
def straightener(spec, log=print):
    """The two ways across a floor's "straighten" entry: (onto the straight
    floor, back onto the page), each a function of a point; or None when the
    floor has none, or it cannot be used.

    The entry names three corners of something on the page that is really a
    rectangle, and that rectangle's true width and height:
    {"corners": [[x, y], [x, y], [x, y]], "size": [w, h]}. The first two
    corners are the ends of its top side, left then right, and the third is
    the bottom end of its right side. The floor is then drawn so that this
    rectangle is one, upright, with its first corner where it was and its top
    side the length it had on the page."""
    if spec is None:
        return None
    try:
        (ax, ay), (bx, by), (cx, cy) = [
            (float(p[0]), float(p[1])) for p in spec["corners"]]
        w, h = float(spec["size"][0]), float(spec["size"][1])
    except (KeyError, IndexError, TypeError, ValueError):
        log('[map] WARNING: "straighten" needs "corners" (three points) and '
            '"size" (width and height); left as drawn')
        return None
    e1x, e1y, e2x, e2y = bx - ax, by - ay, cx - bx, cy - by
    det = e1x * e2y - e1y * e2x
    top = math.hypot(e1x, e1y)
    if w <= 0 or h <= 0 or top == 0 or abs(det) < 1e-9 * top * top:
        log('[map] WARNING: the "straighten" corners do not span a '
            'rectangle; left as drawn')
        return None
    side = top * h / w
    # The matrix that takes e1 to (top, 0) and e2 to (0, side).
    m00, m01 = top * e2y / det, -top * e2x / det
    m10, m11 = -side * e1y / det, side * e1x / det
    inv = m00 * m11 - m01 * m10

    def onto(p):
        x, y = p[0] - ax, p[1] - ay
        return (ax + m00 * x + m01 * y, ay + m10 * x + m11 * y)

    def back(p):
        x, y = p[0] - ax, p[1] - ay
        return (ax + (m11 * x - m01 * y) / inv, ay + (m00 * y - m10 * x) / inv)

    return onto, back


def straighten_areas(areas, move, places: int = 1) -> list:
    """The areas with every coordinate they carry put through `move`."""
    def at(p):
        x, y = move((float(p[0]), float(p[1])))
        return [round(x, places), round(y, places)]

    def is_point(p):
        return (isinstance(p, (list, tuple)) and len(p) == 2
                and all(isinstance(v, (int, float)) and not isinstance(v, bool)
                        for v in p))

    out = []
    for a in areas:
        if not isinstance(a, dict):
            out.append(a)
            continue
        a = dict(a)
        if isinstance(a.get("points"), (list, tuple)):
            a["points"] = [at(p) if is_point(p) else p for p in a["points"]]
        if isinstance(a.get("holes"), (list, tuple)):
            a["holes"] = [[at(p) if is_point(p) else p for p in h]
                          if isinstance(h, (list, tuple)) else h
                          for h in a["holes"]]
        if is_point(a.get("at")):
            a["at"] = at(a["at"])
        if isinstance(a.get("to"), dict):
            a["to"] = {k: at(v) if is_point(v) else v
                       for k, v in a["to"].items()}
        out.append(a)
    return out


def _straight_plan(plan, onto, key):
    """The plan as it reads once straightened."""
    made = plan._spaces.get(("straight", key))
    if made is None:
        made = Plan(plan.width, plan.height)
        corners = [onto(c) for c in ((0, 0), (plan.width, 0),
                                     (plan.width, plan.height),
                                     (0, plan.height))]
        x0, y0, x1, y1 = _bbox(corners)
        made.frame = (x0 - 1, y0 - 1, x1 + 1, y1 + 1)
        from shapely.ops import transform
        for s in plan.shapes:
            geom = transform(lambda x, y, z=None: onto((x, y)), s["geom"])
            made.shapes.append({"geom": geom, "area": geom.area,
                                "colour": s["colour"],
                                "ring": [onto(p) for p in s["ring"]]})
        for o in plan.outlines:
            ring = [onto(p) for p in o["ring"]]
            made.outlines.append({"ring": ring, "area": _area(ring)})
        for s in plan.segments:
            made.segments.append(dict(s, a=onto(s["a"]), b=onto(s["b"])))
        plan._spaces[("straight", key)] = made
    return made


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


def _dividers(plan, ring, lines=None):
    """Straight lines the plan draws across the shape from wall to wall, the
    longest first, each as the two points where it meets the outline. A line
    drawn in pieces (dashes, or a gap for a door) counts as one, and a line
    that runs on past the outline is cut off at it. `lines` are the lines to
    look among, where those are not the plan's strokes alone."""
    u = plan.unit
    tol = 1.5 * u
    n = len(ring)
    x0, y0, x1, y1 = _bbox(ring)
    pad = 6 * u

    segs = []
    ticks = lines is not None
    marks = []
    if lines is None:
        lines = [(s["a"], s["b"]) for s in plan.segments]
    for a, b in lines:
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
        # Where the line meets the outline: within the stretch it is drawn,
        # and anywhere along it.
        meets, every = [], []
        for k in range(n):
            p, q = ring[k], ring[(k + 1) % n]
            ex, ey = q[0] - p[0], q[1] - p[1]
            den = tx * ey - ty * ex
            if abs(den) < 1e-12:
                continue
            t = ((p[0] - ox) * ey - (p[1] - oy) * ex) / den
            w = ((p[0] - ox) * ty - (p[1] - oy) * tx) / den
            if -1e-9 <= w <= 1 + 1e-9:
                every.append(t)
                if lo <= t <= hi:
                    meets.append(t)

        def across(t1, t2):
            tm = (t1 + t2) / 2
            mid = (ox + tm * tx, oy + tm * ty)
            return _inside(mid, ring) and _nearest_edge(mid, ring)[0] > tol

        meets.sort()
        for t1, t2 in zip(meets, meets[1:]):
            if t2 - t1 > 6 * u and across(t1, t2):
                out.append((t2 - t1, (ox + t1 * tx, oy + t1 * ty),
                            (ox + t2 * tx, oy + t2 * ty)))
        if not ticks:
            continue
        # A plan in lines may mark a dividing wall by a tick at one side of
        # the room, or at each: a line that starts at the outline, runs in a
        # little way and stops. It stands for the wall it starts.
        every.sort()
        for t1, t2 in zip(every, every[1:]):
            if t2 - t1 <= 6 * u or (lo <= t1 and t2 <= hi):
                continue
            drawn = max(min(hi, t2) - t1 if lo <= t1 + tol else 0.0,
                        t2 - max(lo, t1) if hi >= t2 - tol else 0.0)
            if drawn >= 4 * u and across(t1, t2):
                marks.append((drawn, (ox + t1 * tx, oy + t1 * ty),
                              (ox + t2 * tx, oy + t2 * ty)))
    out.sort(key=lambda t: -t[0])
    marks.sort(key=lambda t: -t[0])
    return [(a, b) for _, a, b in out + marks]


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


def _share(plan, ring, seeds, lines=None):
    """Cut a shape that several rooms point into along its dividers. Returns
    one (ring, shared corners) per seed, in order; rooms the plan draws no
    divider between come back with the same ring."""
    pieces = [(ring, [])]
    total = _area(ring)
    for a, b in _dividers(plan, ring, lines):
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


def _lines_of(raw) -> list:
    """The curator's own lines, [[[x, y], [x, y]], ...], without what is
    unusable."""
    out = []
    for ln in raw if isinstance(raw, (list, tuple)) else ():
        try:
            (ax, ay), (bx, by) = ln
            a, b = (float(ax), float(ay)), (float(bx), float(by))
        except (TypeError, ValueError):
            continue
        if a != b:
            out.append((a, b))
    return out


def _points_of(raw) -> list:
    """The curator's own points, [[x, y], ...], without what is unusable."""
    out = []
    for p in raw if isinstance(raw, (list, tuple)) else ():
        try:
            x, y = p
            out.append((float(x), float(y)))
        except (TypeError, ValueError):
            continue
    return out


def fill_floor(floor: dict, data_dir, log=print, straight: bool = True) -> list:
    """The floor's areas, with an outline worked out for each one that names
    only a point. `floor` is one entry of a venue map that has a "plan"; the
    plan file is looked for in `data_dir`. Areas that already have "points",
    and entrances, pass through as they are. An area whose outline can't be
    found comes back without one, and a line is logged.

    A floor with a "straighten" entry comes back straightened, every
    coordinate of its areas with it; with `straight` false it comes back as
    it lies on the page, for drawing over the plan."""
    areas = [dict(a) for a in floor.get("areas") or [] if isinstance(a, dict)]
    ways = straightener(floor.get("straighten"), log)
    done = _fill_floor(floor, areas, data_dir, log, ways)
    if ways and straight:
        # What was not taken from the plan is still as the curator wrote it.
        return [a if a.pop("_straight", False)
                else straighten_areas([a], ways[0])[0] for a in done]
    if ways:
        return [straighten_areas([a], ways[1], 2)[0]
                if a.pop("_straight", False) else a for a in done]
    return done


def _fill_floor(floor: dict, areas: list, data_dir, log, ways) -> list:
    """fill_floor's work. With `ways`, the outlines are taken from the plan
    as it reads once straightened; an area given one is marked "_straight",
    and everything else is left as it was."""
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
    seeds = dict(wanted)                    # as the curator wrote them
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
    close = _lines_of(spec.get("close"))
    ignore = _points_of(spec.get("ignore"))
    if ways:
        key = repr(floor.get("straighten"))
        plan = _straight_plan(plan, ways[0], key)
        wanted = [(i, ways[0](p)) for i, p in wanted]
        close = [(ways[0](a), ways[0](b)) for a, b in close]
        ignore = [ways[0](p) for p in ignore]

    # What the plan shows at each point: the shape painted there or, on a
    # plan drawn in lines, the space its lines enclose.
    in_lines = spec.get("lines") is True
    walls = None
    if in_lines:
        gap = spec.get("gaps")
        if (not isinstance(gap, (int, float)) or isinstance(gap, bool)
                or gap < 0):
            gap = 18 * plan.unit
        walls = _walls_of(plan, close, ignore)
        found = {i: _space_at(plan, p, walls, gap) for i, p in wanted}
        for i, p in wanted:
            if found[i] and found[i].get("open"):
                a = areas[i]
                if a.get("kind") not in _STROKE_KINDS:
                    log(f"[map] WARNING: {label}: the plan's lines do not "
                        f"close around {list(seeds[i])} "
                        f"({a.get('name') or a.get('kind')}); the space "
                        "runs off the page")
                found[i] = None
    else:
        found = {i: _area_at(plan, p) for i, p in wanted}
    floors = set()
    for i, _ in wanted:
        if found[i] and areas[i].get("kind") in ("hall", "room"):
            floors |= found[i]["of"]
    boxes: dict = {}
    for i, p in wanted:
        a, got = areas[i], found[i]
        box = None
        if a.get("kind") in _STROKE_KINDS:
            box = (_hatch_at(plan, p) if in_lines else None) or _strokes_at(
                plan, p)
        if box and (in_lines or got is None or got["top"] in floors
                    or got["geom"].area > 30 * _area(box)):
            boxes[i] = box
        elif got is None:
            log(f"[map] WARNING: {label}: the plan draws nothing closed "
                f"around {list(seeds[i])} "
                f"({a.get('name') or a.get('kind')})")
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
        parts = _share(plan, ring, [p for _, p in members], walls)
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
        if ways:
            a["_straight"] = True
    return areas
