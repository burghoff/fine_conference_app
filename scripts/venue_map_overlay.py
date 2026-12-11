#!/usr/bin/env python3
"""Survey and check tool for mapping a venue (scripts/docs/VENUE_MAPS.md).

Renders a floor plan (a PDF page or an image) with a labelled coordinate grid,
so the corners of rooms can be read off in the plan's own coordinates, and
optionally draws one floor of the curator's mapping on top, so it can be
checked against the plan it was made from.

    # 1. survey: a gridded picture of the plan (zoom in with --crop)
    python scripts/venue_map_overlay.py plan.pdf --page 2 --out survey.png
    python scripts/venue_map_overlay.py plan.pdf --page 2 --crop 150 120 450 420

    # 2. check: the mapped floor drawn over the plan
    python scripts/venue_map_overlay.py plan.pdf --page 2 --map <processor>

--map takes the conference's processor (its builder/process_program.py) and reads
its VENUE_MAPS constant straight from the source, without running the
processor, so a mapping can be checked while it is being written. It also
takes a JSON file that holds the same list, bare or under a "maps" key.

Coordinates are the ones a venue map uses: x to the right, y DOWN, from the
top-left corner of the page as it is displayed. The unit is the PDF point for
a PDF and the pixel for an image. The numbers on the grid are those
coordinates, whatever --scale and --crop are.

Each mapped area is drawn in the colour of its kind and numbered with its
position in the floor's "areas" list (0-based). --floor is the floor's
position in the mapping, also 0-based.

A floor that takes its outlines from the plan (it has a "plan" entry, and its
areas give a point instead of an outline) is drawn as the builder will build
it: the outlines are worked out from the source PDF here and now, by the same
code (venue_map_vector.py). Each area's point is marked with a small cross,
and --page defaults to the page the floor names.

Needs Pillow, and pypdfium2 for a PDF source (and pdfminer.six and shapely to
work out outlines from a plan). Makes no network access and writes only the output
picture.
"""
from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path

KIND_COLOURS = {
    "hall": (230, 120, 0),
    "room": (0, 70, 255),
    "restroom": (150, 0, 200),
    "stairs": (0, 140, 60),
    "elevator": (210, 0, 0),
    "escalator": (120, 80, 0),
    "entrance": (0, 0, 0),
}
GRID_STEPS = (1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000)


def _load_source(path: Path, page: int, scale):
    """The plan as an RGB picture, and the picture pixels per plan unit."""
    try:
        from PIL import Image
    except ImportError:
        sys.exit("This tool needs Pillow:  pip install pillow")
    if path.suffix.lower() == ".pdf":
        try:
            import pypdfium2 as pdfium
        except ImportError:
            sys.exit("A PDF source needs pypdfium2:  pip install pypdfium2")
        doc = pdfium.PdfDocument(str(path))
        if not 1 <= page <= len(doc):
            sys.exit(f"{path.name} has {len(doc)} page(s); --page {page} is "
                     "out of range")
        scale = scale or 4.0
        return doc[page - 1].render(scale=scale).to_pil().convert("RGB"), scale
    img = Image.open(path).convert("RGB")
    scale = scale or 1.0
    if scale != 1.0:
        img = img.resize((round(img.width * scale), round(img.height * scale)))
    return img, scale


def _load_floors(path: Path) -> list:
    """The floor list: a processor's VENUE_MAPS literal, or a JSON file."""
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".py":
        for node in ast.parse(text).body:
            targets = (node.targets if isinstance(node, ast.Assign)
                       else [node.target] if isinstance(node, ast.AnnAssign)
                       else [])
            if any(isinstance(t, ast.Name) and t.id == "VENUE_MAPS"
                   for t in targets):
                try:
                    return ast.literal_eval(node.value)
                except ValueError:
                    sys.exit(f"VENUE_MAPS in {path.name} must be a plain "
                             "literal (lists, dicts, numbers, strings)")
        sys.exit(f"{path.name} has no VENUE_MAPS constant")
    raw = json.loads(text)
    return raw.get("maps") if isinstance(raw, dict) else raw


def _from_plan(floor: dict, source: Path) -> dict:
    """The floor with the outlines its plan gives, for a floor that has a
    "plan" entry; any other floor as it is. The plan read is `source`."""
    plan = floor.get("plan") if isinstance(floor, dict) else None
    if not isinstance(plan, dict):
        return floor
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import venue_map_vector
    seeds = [a.get("at") if isinstance(a, dict) and not a.get("points")
             and a.get("kind") != "entrance" else None
             for a in floor.get("areas") or [] if isinstance(a, dict)]
    asked = dict(floor, plan=dict(plan, file=source.name))
    areas = venue_map_vector.fill_floor(asked, source.parent,
                                        straight=False)
    for area, seed in zip(areas, seeds):
        if seed:
            area["_seed"] = seed
            if not area.get("points"):
                print(f"no outline for area {areas.index(area)} at {seed}")
    return dict(floor, areas=areas)


def _font(size: int):
    from PIL import ImageFont
    try:
        return ImageFont.load_default(size=size)
    except TypeError:                       # older Pillow: fixed-size default
        return ImageFont.load_default()


def _draw_grid(draw, size, x0, y0, scale, step):
    w, h = size
    if not step:
        # A line roughly every 70 picture pixels.
        step = next((s for s in GRID_STEPS if s * scale >= 70), GRID_STEPS[-1])
    font = _font(12)
    line, ink = (255, 0, 0, 70), (190, 0, 0, 255)
    gx = (int(x0 // step) + 1) * step
    while (gx - x0) * scale < w:
        px = (gx - x0) * scale
        draw.line([(px, 0), (px, h)], fill=line, width=1)
        draw.text((px + 2, 2), f"{gx:g}", fill=ink, font=font)
        gx += step
    gy = (int(y0 // step) + 1) * step
    while (gy - y0) * scale < h:
        py = (gy - y0) * scale
        draw.line([(0, py), (w, py)], fill=line, width=1)
        draw.text((2, py + 2), f"{gy:g}", fill=ink, font=font)
        gy += step


def _draw_floor(draw, floor, x0, y0, scale):
    font = _font(15)

    def to_px(p):
        return ((p[0] - x0) * scale, (p[1] - y0) * scale)

    for i, area in enumerate(floor.get("areas") or []):
        colour = KIND_COLOURS.get(area.get("kind"), (90, 90, 90))
        spot = None
        pts = area.get("points")
        if pts:
            ring = [to_px(p) for p in pts]
            draw.polygon(ring, fill=colour + (40,))
            draw.line(ring + [ring[0]], fill=colour + (255,), width=3)
            for hole in area.get("holes") or []:
                hr = [to_px(p) for p in hole]
                draw.line(hr + [hr[0]], fill=colour + (255,), width=2)
            spot = (sum(p[0] for p in ring) / len(ring),
                    sum(p[1] for p in ring) / len(ring))
        if area.get("at"):
            cx, cy = to_px(area["at"])
            draw.ellipse([cx - 7, cy - 7, cx + 7, cy + 7], fill=colour + (255,))
            spot = spot or (cx + 9, cy - 9)
        if area.get("_seed"):
            cx, cy = to_px(area["_seed"])
            for dx, dy in ((6, 6), (6, -6)):
                draw.line([(cx - dx, cy - dy), (cx + dx, cy + dy)],
                          fill=(0, 0, 0, 255), width=2)
            spot = spot or (cx + 9, cy - 9)
        if spot:
            tag = str(i)
            box = draw.textbbox(spot, tag, font=font)
            draw.rectangle([box[0] - 2, box[1] - 1, box[2] + 2, box[3] + 1],
                           fill=(255, 255, 255, 215))
            draw.text(spot, tag, fill=colour + (255,), font=font)


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Render a floor plan with a coordinate grid, optionally "
                    "with one floor of a venue mapping on top.")
    ap.add_argument("source", type=Path, help="the floor plan: a PDF or an image")
    ap.add_argument("--page", type=int, default=None,
                    help="page of a PDF source, 1-based (default: the page "
                         "the floor names, else 1)")
    ap.add_argument("--scale", type=float, default=None,
                    help="picture pixels per plan unit (default 4 for a PDF, "
                         "1 for an image)")
    ap.add_argument("--crop", type=float, nargs=4,
                    metavar=("X0", "Y0", "X1", "Y1"),
                    help="render only this rectangle, in plan coordinates")
    ap.add_argument("--grid", type=float, default=None,
                    help="grid spacing in plan units (default: chosen to fit)")
    ap.add_argument("--map", type=Path, default=None,
                    help="the processor whose VENUE_MAPS mapping to draw on "
                         "top (or a JSON file holding the same list)")
    ap.add_argument("--floor", type=int, default=0,
                    help="which floor of the mapping, 0-based (default 0)")
    ap.add_argument("--out", type=Path, default=None,
                    help="output PNG (default: <source name>_overlay.png in "
                         "the current directory)")
    args = ap.parse_args()

    floor = None
    if args.map:
        floors = _load_floors(args.map)
        if not isinstance(floors, list) or not 0 <= args.floor < len(floors):
            sys.exit(f"{args.map.name} has no floor {args.floor}")
        floor = _from_plan(floors[args.floor], args.source)
    page = args.page
    if page is None:
        plan = floor.get("plan") if floor else None
        page = plan.get("page", 1) if isinstance(plan, dict) else 1

    from PIL import ImageDraw
    img, scale = _load_source(args.source, page, args.scale)
    x0 = y0 = 0.0
    if args.crop:
        x0, y0, x1, y1 = args.crop
        img = img.crop((round(x0 * scale), round(y0 * scale),
                        round(x1 * scale), round(y1 * scale)))
    draw = ImageDraw.Draw(img, "RGBA")
    _draw_grid(draw, img.size, x0, y0, scale, args.grid)

    if floor:
        _draw_floor(draw, floor, x0, y0, scale)

    out = args.out or Path(f"{args.source.stem}_overlay.png")
    img.save(out)
    print(f"wrote {out}  ({img.width}x{img.height} px, {scale:g} px per unit)")


if __name__ == "__main__":
    main()
