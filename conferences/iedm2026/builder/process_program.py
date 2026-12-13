#!/usr/bin/env python3
# MIT License
#
# Copyright (c) 2026 David Burghoff <burghoff@utexas.edu>
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""process_program.py — parse the program book PDF into
conference_data.json.

Source (data/program.pdf, fetched by fetch_program.py): the
conference's program book. The parts the processor reads, in page order:

  * The welcome page — only for the conference's display name.
  * "Topics of Interest" — one heading per technical area, of the shape
    "<AREA NAME> (<CODE>)". Sessions name their area by code, so these
    headings supply the full name for the session's Track tag.
  * "Schedule-at-a-Glance" — a table (start - end | room | label) per day.
    Rows labelled "<n> | ...", "T<n> | ...", "SC<n> | ..." and "EP | ..."
    give every session's END time and room (the detail pages give only the
    start); the other rows (registration, breaks, exhibits, reception) are
    the program's non-technical events. Of those, registration, the
    exhibit hours and the breaks start off hidden in the app.
  * The day-by-day program. Every page carries a running header
    "<Weekday>, <Month> <D>, <YYYY> | <section>" (which dates the page) and
    a "Page n of N" footer; a large day banner opens each day. Within it:
      - "Tutorial <n>: <title>[, <speaker>, <affiliation>]" — one standalone
        lecture: an optional "<speaker>, <affiliation>" line, a bold
        "<start>– <end>" range, the room, "Chair: ...", and the abstract.
      - "Short Course <n>: <title>" — "<start>, <room>", "Organizer: ...",
        then lectures: a bold "<start> - <end>" range and a bold
        "SC<n>-<k> | <title>" whose tail ", <speaker>, <affiliation>" is set
        in the regular face, then the abstract.
      - "Session <n>: <CODE> | <title>" (or "Session <n>: <title>") —
        "<start>, <room>", "Co-Chairs: <name>, <aff> and <name>, <aff>", a
        description, then papers: a bold "<start>" line, a bold
        "<n>-<k> <title>[ (Invited)]", the author list with superscript
        affiliation markers, the numbered affiliations, and the abstract.
        The keynote session's papers carry "<start>, <room>" lines and a
        single "<speaker>, <position>, <company>" line instead.
      - The evening panel is a "Session <n>: Evening Panel | <title>" with
        a moderator, panelists and topics but no papers.

Fonts carry the structure: headings and paper titles are bold, running
headers are small, affiliation markers and sub/superscripts are smaller
still and vertically offset. No program content is hard-coded here; every
title, name and room comes out of the PDF at runtime. The one thing not read
from data/ is VENUE_MAPS, the curator's mapping of the venue, which carries
the venue's own names for its building, floors and rooms.

Run:  python process_program.py   (or let make_app.py run it).
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path


def log(msg: str) -> None:
    print(msg, flush=True)


# -----------------------------------------------------------------------------
# Configuration. Inputs live under data/; the JSON output stays in the script
# directory (where the downstream builder expects it).
# -----------------------------------------------------------------------------
SCRIPT_DIR = Path(__file__).resolve().parent
DATA_DIR = SCRIPT_DIR.parent / "data"
PROGRAM_PDF = DATA_DIR / "program.pdf"
OUTPUT_JSON = SCRIPT_DIR / "conference_data.json"

# Display name; derived at runtime from the book's welcome page when that
# page reads "... WELCOME TO <ACRONYM> <YEAR>", else this fallback.
CONFERENCE_NAME = "IEDM 2026"
# The time zone the program's times are in: the one the conference is held
# in. It goes out as "timezone", and tells the app what "now" is on a device
# whose clock is set to another zone.
CONFERENCE_TIMEZONE = "America/Los_Angeles"

# Optional curator credit (schema: {name, affiliation?, link?}). None omits
# the line entirely.
CURATOR = None

# Minutes a paper gets when nothing ends it (no successor, no session end).
DEFAULT_TALK_MINUTES = 25

# Only the types this program uses are registered (the app hides any type
# with no items). RGB triples are the standard taxonomy tokens.
SESSION_TYPES = [
    {"id": "blue", "label": "Technical",
     "fg": "#2563eb", "bg_light": "#e8efff", "bg_dark": "#1a233d"},
    {"id": "orange", "label": "Plenary",
     "fg": "#ea580c", "bg_light": "#ffedd5", "bg_dark": "#3b1d0a"},
    {"id": "fuchsia", "label": "Tutorial",
     "fg": "#c026d3", "bg_light": "#fae8ff", "bg_dark": "#3a0f3f"},
    {"id": "rose", "label": "Event",
     "fg": "#e11d48", "bg_light": "#ffe1e8", "bg_dark": "#38161f"},
]
TALK_TYPES = [
    {"id": "indigo", "label": "Invited",
     "fg": "#4f46e5", "bg_light": "#e6e4ff", "bg_dark": "#1d1a3d"},
    {"id": "sky", "label": "Contributed",
     "fg": "#0284c7", "bg_light": "#e0f2fe", "bg_dark": "#0c2a3d"},
    {"id": "orange", "label": "Plenary",
     "fg": "#ea580c", "bg_light": "#ffedd5", "bg_dark": "#3b1d0a"},
    {"id": "fuchsia", "label": "Tutorial",
     "fg": "#c026d3", "bg_light": "#fae8ff", "bg_dark": "#3a0f3f"},
]

# Generic genre labels for session-group codes that the topics pages do not
# define (they name program formats, not technical areas).
GENRE_CODES = {"FS": "Focus Session", "EP": "Evening Panel"}

# Room names appear abbreviated in the at-a-glance table; the detail pages
# spell them out. Format knowledge only (the venue's room nomenclature).
ROOM_EXPANSIONS = [
    (re.compile(r"^Cont\b\.?", re.I), "Continental"),
    (re.compile(r"^Grand\s+([A-Z])$", re.I), r"Grand Ballroom \1"),
]

# The venue map: the curator's mapping of the venue (scripts/docs/VENUE_MAPS.md),
# written out unchanged as "maps". Each floor is in the units of its own
# plan, and is drawn with north at the bottom, as the venue draws it.
#
# References:
#   https://www.oah.org/site/assets/documents/SF%20Union%20Square%20Hotel%20Map%20opt.pdf
#   https://www.archaeological.org/wp-content/uploads/2026/02/2026-AM-Program-LR.pdf
#
# Judgements a reviser should know about:
#   - The lounge the program uses is mapped as a room: the whole strip along
#     the east wall. The lounges south, west and north of the ballroom are
#     hallway, and with it they ring the ballroom: the north lounge runs on
#     past the ballroom to a passage that comes down from the west lounge.
#     The flat plans leave that run and that passage unlabelled.
#   - The speaker ready room is not one of the program's locations, so it is
#     marked "always". It is on the west side of that passage, and is mapped
#     in proportion to the ballroom beside it, since the flat plans do not
#     draw it.
#   - The room in the northwest is the block its plan outlines with dividers;
#     the open floor around it, which the plan labels as its foyer, is hallway.
#   - The plans draw the bank of elevators beside the escalators as a
#     cluster of cars set at angles; four of them are mapped.
#   - The escalators, the stair round them and those elevator cars run
#     through both floors, and the two plans draw them a few units apart. The
#     upper floor's are the lower floor's carried up, so that they stay where
#     they are from one floor to the next.
#   - Those escalators carry the arrows between the two floors ("to"); the
#     stair round them leads the same way and is left unmarked. The upper
#     floor is the one with the large ballroom, and the venue's diagram draws
#     the run climbing towards the south, so the arrow points south on the
#     lower floor and north on the upper one.
#   - The other escalators lead down to the lobby, which is not mapped, so
#     they have no arrow.
#   - The short flights either side of the restrooms are the steps between the
#     corridor and the foyer below it.
#   - The two floors are at different scales. The upper one runs the whole
#     depth of the building, so the "align" points are the two ends of the
#     building's west wall (the north one squared off) and one car of
#     elevator bank 2.
VENUE_MAPS = [
    {"building": "Hilton San Francisco Union Square",
     "building_short": ["Hilton SF Union Square", "Hilton"],
     "floor": "Ballroom Level",
     "floor_short": ["Ballroom", "B"],
     "align": {"southwest corner": [562, 167.5],
               "northwest corner": [562, 490.3],
               "elevator 2": [514.6, 423.5]},
     "areas": [
        {"kind": "hall", "points": [[118.3, 167.5], [296.6, 167.5], [296.6,
         302], [353, 302], [353, 284], [445.4, 284], [445.4, 302], [540, 302],
         [540, 315], [472, 315], [472, 351], [533.3, 351], [533.3, 358.3],
         [541, 367], [544.6, 376], [544.6, 385], [541, 394], [534.6, 401.7],
         [534.6, 411.3], [532, 411.3], [532, 462], [353, 462], [353, 351],
         [333, 351], [333, 317.6], [269.2, 317.6], [269.2, 192], [247.5, 192],
         [247.5, 233.3], [236.7, 233.3], [236.7, 192], [118.3, 192]], "holes":
         [[[370.4, 315], [457, 315], [457, 351], [370.4, 351]], [[363, 380.6],
         [452, 380.6], [452, 447], [363, 447]]]},
        {"kind": "hall", "points": [[118.3, 465], [269.2, 465], [269.2,
         317.6], [279, 317.6], [279, 490.3], [118.3, 490.3]]},
        {"kind": "room", "name": "East Lounge", "points": [[65.8, 167.5],
         [118.3, 167.5], [118.3, 490.3], [65.8, 490.3]]},
        {"kind": "room", "name": "Speaker Ready", "always": True, "points":
         [[279, 317.6], [296.6, 317.6], [296.6, 389], [279, 389]]},
        {"kind": "room", "name": "Continental 1", "points": [[169.2, 192],
         [198, 192], [198, 239.5], [169.2, 239.5]]},
        {"kind": "room", "name": "Continental 2", "points": [[144.3, 192],
         [169.2, 192], [169.2, 239.5], [144.3, 239.5]]},
        {"kind": "room", "name": "Continental 3", "points": [[118.3, 192],
         [144.3, 192], [144.3, 239.5], [118.3, 239.5]]},
        {"kind": "room", "name": "Continental 4", "points": [[118.3, 239.5],
         [212.8, 239.5], [212.8, 301.8], [118.3, 301.8]]},
        {"kind": "room", "name": "Continental 5", "points": [[118.3, 301.8],
         [212.8, 301.8], [212.8, 358.7], [118.3, 358.7]]},
        {"kind": "room", "name": "Continental 6", "points": [[118.3, 358.7],
         [212.8, 358.7], [212.8, 416.3], [118.3, 416.3]]},
        {"kind": "room", "name": "Continental 7", "points": [[118.3, 416.3],
         [145.5, 416.3], [145.5, 465], [118.3, 465]]},
        {"kind": "room", "name": "Continental 8", "points": [[145.5, 416.3],
         [171.2, 416.3], [171.2, 465], [145.5, 465]]},
        {"kind": "room", "name": "Continental 9", "points": [[171.2, 416.3],
         [198, 416.3], [198, 465], [171.2, 465]]},
        {"kind": "room", "name": "Imperial A", "points": [[353, 179.4], [403,
         179.4], [403, 284], [353, 284]]},
        {"kind": "room", "name": "Imperial B", "points": [[403, 179.4],
         [445.4, 179.4], [445.4, 284], [403, 284]]},
        {"kind": "room", "name": "Yosemite", "points": [[363, 380.6], [452,
         380.6], [452, 447], [363, 447]]},
        {"kind": "restroom", "points": [[209.7, 192], [236.7, 192], [236.7,
         201.5], [227.5, 201.5], [227.5, 233.3], [209.7, 233.3]]},
        {"kind": "restroom", "points": [[370.4, 326], [412, 326], [412, 351],
         [370.4, 351]]},
        {"kind": "restroom", "points": [[412, 326], [457, 326], [457, 351],
         [412, 351]]},
        {"kind": "elevator", "points": [[227.5, 201.5], [236.7, 201.5],
         [236.7, 212.5], [227.5, 212.5]]},
        {"kind": "elevator", "points": [[227.5, 212.5], [236.7, 212.5],
         [236.7, 223], [227.5, 223]]},
        {"kind": "elevator", "points": [[227.5, 223], [236.7, 223], [236.7,
         233.3], [227.5, 233.3]]},
        {"kind": "elevator", "points": [[247.5, 201.5], [258.3, 201.5],
         [258.3, 212.5], [247.5, 212.5]]},
        {"kind": "elevator", "points": [[247.5, 212.5], [258.3, 212.5],
         [258.3, 223], [247.5, 223]]},
        {"kind": "elevator", "points": [[247.5, 223], [258.3, 223], [258.3,
         233.3], [247.5, 233.3]]},
        {"kind": "elevator", "points": [[479, 315], [490, 315], [490, 324.6],
         [479, 324.6]]},
        {"kind": "elevator", "points": [[490, 315], [500.6, 315], [500.6,
         324.6], [490, 324.6]]},
        {"kind": "elevator", "points": [[500.6, 315], [511, 315], [511,
         324.6], [500.6, 324.6]]},
        {"kind": "elevator", "points": [[511, 315], [521, 315], [521, 324.6],
         [511, 324.6]]},
        {"kind": "elevator", "points": [[521, 315], [531, 315], [531, 324.6],
         [521, 324.6]]},
        {"kind": "elevator", "points": [[531, 315], [540, 315], [540, 324.6],
         [531, 324.6]]},
        {"kind": "elevator", "points": [[511, 419.6], [518.2, 419.6], [518.2,
         427.5], [511, 427.5]]},
        {"kind": "elevator", "points": [[504.8, 422.7], [510, 427.5], [503.5,
         434], [498.8, 429]]},
        {"kind": "elevator", "points": [[495.2, 434.6], [503.5, 434.6],
         [503.5, 443], [495.2, 443]]},
        {"kind": "elevator", "points": [[517.9, 438.8], [525, 444.6], [520,
         450.8], [513.3, 443.3]]},
        {"kind": "escalator", "points": [[66, 250], [73.7, 250], [73.7,
         270.3], [66, 270.3]]},
        {"kind": "escalator", "points": [[66, 402.5], [73.7, 402.5], [73.7,
         423], [66, 423]]},
        {"kind": "escalator", "points": [[389.4, 284.6], [427.4, 284.6],
         [427.4, 297.6], [389.4, 297.6]]},
        {"kind": "escalator", "points": [[507.7, 373.3], [516.8, 373.3],
         [516.8, 397], [507.7, 397]],
         "to": {"Grand Ballroom Level": [518, 360]}},
        {"kind": "escalator", "points": [[520, 373.3], [529.3, 373.3], [529.3,
         397], [520, 397]],
         "to": {"Grand Ballroom Level": [518, 360]}},
        {"kind": "stairs", "points": [[80.8, 168], [95, 168], [95, 196.3],
         [80.8, 196.3]]},
        {"kind": "stairs", "points": [[80.8, 461.7], [95, 461.7], [95, 490.3],
         [80.8, 490.3]]},
        {"kind": "stairs", "points": [[277.4, 168], [292, 168], [292, 196],
         [277.4, 196]]},
        {"kind": "stairs", "points": [[357, 316.6], [370.4, 316.6], [370.4,
         339.4], [357, 339.4]]},
        {"kind": "stairs", "points": [[457, 316], [472, 316], [472, 326],
         [457, 326]]},
        {"kind": "stairs", "points": [[533.3, 358.3], [541, 367], [544.6,
         376], [544.6, 385], [541, 394], [534.6, 401.7], [534.6, 394], [538.5,
         386], [538.5, 375], [533.3, 366]]},
    ]},
    {"building": "Hilton San Francisco Union Square",
     "floor": "Grand Ballroom Level",
     "floor_short": ["Grand Ballroom", "GB"],
     "align": {"southwest corner": [438.6, 167.4],
               "northwest corner": [438.6, 583.6],
               "elevator 2": [377.5, 497.5]},
     "areas": [
        {"kind": "hall", "points": [[323.6, 378.6], [367, 378.6], [367, 406],
         [401.6, 406], [401.6, 413.4], [411.5, 424.6], [416.2, 436.2], [416.2,
         447.8], [411.5, 459.4], [403.3, 469.4], [403.3, 525], [399.4, 525],
         [399.4, 550], [323.6, 550]]},
        {"kind": "room", "name": "Grand Ballroom B", "points": [[162.6,
         167.4], [323.6, 167.4], [323.6, 446.4], [162.6, 446.4]]},
        {"kind": "room", "name": "Grand Ballroom A", "points": [[162.6,
         446.4], [323.6, 446.4], [323.6, 583.6], [162.6, 583.6]]},
        {"kind": "elevator", "points": [[372.8, 492.4], [382.1, 492.4],
         [382.1, 502.6], [372.8, 502.6]]},
        {"kind": "elevator", "points": [[364.8, 496.4], [371.6, 502.6],
         [363.2, 511], [357.1, 504.6]]},
        {"kind": "elevator", "points": [[352.5, 511.8], [363.2, 511.8],
         [363.2, 522.6], [352.5, 522.6]]},
        {"kind": "elevator", "points": [[381.7, 517.2], [390.9, 524.7],
         [384.4, 532.7], [375.8, 523]]},
        {"kind": "escalator", "points": [[368.6, 432.7], [380.3, 432.7],
         [380.3, 463.3], [368.6, 463.3]],
         "to": {"Ballroom Level": [382, 478]}},
        {"kind": "escalator", "points": [[384.4, 432.7], [396.4, 432.7],
         [396.4, 463.3], [384.4, 463.3]],
         "to": {"Ballroom Level": [382, 478]}},
        {"kind": "stairs", "points": [[401.6, 413.4], [411.5, 424.6], [416.2,
         436.2], [416.2, 447.8], [411.5, 459.4], [403.3, 469.4], [403.3,
         459.4], [408.3, 449.1], [408.3, 434.9], [401.6, 423.3]]},
    ]},
]


def _bootstrap_pdfplumber() -> None:
    try:
        import pdfplumber  # noqa: F401
    except ImportError:
        log("[setup] Installing pdfplumber…")
        subprocess.check_call(
            [sys.executable, "-m", "pip", "install", "--quiet",
             "pdfplumber>=0.10"])


# =============================================================================
# Text grammar (format only — no program content).
# =============================================================================
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
            "Saturday", "Sunday"]
_WD = "|".join(WEEKDAYS)
_TIME = r"\d{1,2}:\d{2}\s*[AP]M"
TIME_RE = re.compile(_TIME, re.I)
TIME_LINE_RE = re.compile(r"^(%s)$" % _TIME, re.I)
TIME_RANGE_RE = re.compile(r"^(%s)\s*[-–—]\s*(%s)$" % (_TIME, _TIME), re.I)
START_ROOM_RE = re.compile(r"^(%s)\s*,\s*(.+)$" % _TIME, re.I)
DATE_RE = re.compile(
    r"(%s)\s*,\s*([A-Z][a-z]+)\s+(\d{1,2})\s*,\s*(\d{4})" % _WD)
SESSION_HEAD_RE = re.compile(r"^Session\s+(\d+)\s*:\s*(.+)$", re.I)
TUTORIAL_HEAD_RE = re.compile(r"^Tutorial\s+(\d+)\s*:\s*(.+)$", re.I)
COURSE_HEAD_RE = re.compile(r"^Short\s+Course\s+(\d+)\s*:\s*(.+)$", re.I)
HEADINGS = (("tutorial", TUTORIAL_HEAD_RE), ("course", COURSE_HEAD_RE),
            ("session", SESSION_HEAD_RE))
TALK_CODE_RE = re.compile(r"^((?:SC)?\d+-\d+)\s*\|?\s*(.*)$", re.I)
CHAIR_RE = re.compile(
    r"^(Co-Chairs?|Chairs?|Organizers?|Moderators?)\s*:\s*(.+)$", re.I)
INVITED_RE = re.compile(r"\s*\(\s*Invited\s*\)\s*$", re.I)
FOOTER_RE = re.compile(r"^Page\s+\d+\s+of\s+\d+$", re.I)
GLANCE_RE = re.compile(r"^Schedule-at-a-Glance", re.I)
TOPICS_RE = re.compile(r"^Topics\s+of\s+Interest", re.I)
TOPIC_HEAD_RE = re.compile(r"^([A-Z][A-Za-z&/,\- ]+?)\s*\(([A-Z]{2,5})\)$")
GLANCE_CODE_RE = re.compile(r"^(T\d+|SC\d+|EP|\d+)\s*\|\s*(.*)$", re.I)
GROUP_PREFIX_RE = re.compile(r"^([A-Z]{2,5}|Evening\s+Panel)\s*\|\s*(.+)$",
                             re.I)
PAREN_TAIL_RE = re.compile(r"^(.*?)\s*\((.+)\)\s*$")
# Events that only take up room in the schedule, by their whole title: the
# hours of the registration desk and of the exhibition, and the breaks, among
# the exhibitors or not. They start off hidden in the app. An event with
# something to go to (a reception, a panel) does not.
HIDDEN_EVENT_RE = re.compile(
    r"^(registration|exhibits?(\s+open)?|"
    r"(coffee\s+|refreshment\s+)?break(\s+with\s+exhibitors)?|"
    r"(lunch|dinner|breakfast)\s+\(?on\s+your\s+own\)?)$", re.I)
TAG_RE = re.compile(r"</?su[bp]>")
PUA_RE = re.compile(r"[-]")       # bullet glyphs from symbol fonts

SUPERSCRIPT_MAP = str.maketrans("0123456789+-=()", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾")
SUBSCRIPT_MAP = str.maketrans("0123456789+-=()aehijklmnoprstuvx",
                              "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ")

# Vocabulary harvested from the PDF itself (filled in by main() before any
# page is parsed): every word that appears whole somewhere in the book, and
# every hyphenated compound that appears intact on one line. A line-end
# split is resolved against these first — the book usually spells the same
# word unbroken elsewhere — and only then against the rules below.
DOC_WORDS: set[str] = set()
DOC_HYPHENATED: set[str] = set()

# Generic English compound-forming words: a line-end hyphen next to one of
# these is a real hyphen and is kept.
COMPOUND_PREFIXES = {
    "back", "bi", "chip", "co", "cross", "deep", "double", "dual", "field", "first",
    "full", "gate", "half", "high", "in", "large", "long", "low", "mid",
    "multi", "near", "non", "one", "open", "self", "single", "small",
    "solid", "sub", "thin", "three", "time", "two", "ultra", "wide",
}
COMPOUND_SUFFIXES = {
    "assisted", "aware", "based", "compatible", "controlled", "dependent",
    "dimensional", "doped", "driven", "efficient", "enhanced", "free",
    "gated", "independent", "induced", "integrated", "level", "like",
    "limited", "mode", "on", "only", "scale", "specific", "stacked", "type",
}


def norm_space(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def harvest_vocabulary(pages) -> None:
    for page in pages:
        for w in page.extract_words(x_tolerance=1.5, y_tolerance=3):
            for tok in re.findall(r"[A-Za-zÀ-ɏ]+(?:-[A-Za-zÀ-ɏ]+)*",
                                  w["text"]):
                if "-" in tok:
                    DOC_HYPHENATED.add(tok.lower())
                    for part in tok.split("-"):
                        DOC_WORDS.add(part.lower())
                else:
                    DOC_WORDS.add(tok.lower())


def join_hyphenated(before: str, after: str) -> str:
    """Decide how "<before>-" at a line end continues with "<after>":
    closed up (typesetter's hyphenation) or with the hyphen kept."""
    m = re.search(r"([A-Za-z0-9À-ɏ]+)$", before)
    n = re.match(r"^([A-Za-z0-9À-ɏ]+)", after)
    if not m or not n:
        return before + "-" + after
    a, b = m.group(1), n.group(1)
    joined, hyphen = (a + b).lower(), (a + "-" + b).lower()
    if joined in DOC_WORDS and hyphen not in DOC_HYPHENATED:
        keep = False                                  # a split word
    elif hyphen in DOC_HYPHENATED:
        keep = True                                   # a known compound
    elif len(a) == 1 or a.isdigit() or b.isdigit():   # X-ray, 2-level
        keep = True
    elif a[0].isupper() and b[0].isupper():           # Bose-/Einstein, STT-/MRAM
        keep = True
    elif a[0].islower() and b[0].isupper():           # non-/Hermitian
        keep = True
    elif a.lower() in DOC_WORDS and b.lower() in DOC_WORDS \
            and len(a) > 2 and len(b) > 2:            # two real words: compound
        keep = True
    elif a.lower() in COMPOUND_PREFIXES or b.lower() in COMPOUND_SUFFIXES:
        keep = True
    else:
        keep = False                                  # a syllable break
    return before + ("-" if keep else "") + after


def parse_clock(t: str) -> datetime:
    return datetime.strptime(norm_space(t).upper().replace(" ", ""), "%I:%M%p")


def iso(d: date, t: datetime) -> str:
    return f"{d.isoformat()}T{t.strftime('%H:%M')}:00"


def add_minutes(ts: str, minutes: int) -> str:
    dt = datetime.fromisoformat(ts) + timedelta(minutes=minutes)
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def parse_date(text: str) -> date | None:
    m = DATE_RE.search(text)
    if not m:
        return None
    try:
        return datetime.strptime(
            f"{m.group(2)} {m.group(3)} {m.group(4)}", "%B %d %Y").date()
    except ValueError:
        return None


# =============================================================================
# Word model.
# =============================================================================
class W:
    """One PDF word with its role-bearing attributes."""
    __slots__ = ("text", "x0", "x1", "top", "bottom", "size", "bold",
                 "serif", "sup", "sub")

    def __init__(self, w: dict):
        self.text = w["text"]
        self.x0, self.x1 = float(w["x0"]), float(w["x1"])
        self.top, self.bottom = float(w["top"]), float(w["bottom"])
        self.size = float(w.get("size") or 0)
        f = (w.get("fontname") or "").lower()
        self.bold = "bold" in f
        self.serif = "serif" in f
        self.sup = False
        self.sub = False

    @property
    def yc(self) -> float:
        return (self.top + self.bottom) / 2

    @property
    def script(self) -> bool:
        return self.sup or self.sub

    @property
    def lettered(self) -> bool:
        """A word with letters or digits (not a bare symbol or mark)."""
        return bool(re.search(r"[A-Za-z0-9]", self.text))

    def __repr__(self) -> str:  # debugging aid
        return f"W({self.text!r},x={self.x0:.0f},t={self.top:.0f})"


def page_words(page) -> list[W]:
    """Extract the page's words with raised/lowered small words marked as
    super/subscripts (affiliation markers, chemical formulae, symbols)."""
    raw = page.extract_words(x_tolerance=1.5, y_tolerance=3,
                             keep_blank_chars=False,
                             extra_attrs=["fontname", "size"])
    words = [W(w) for w in raw]
    words.sort(key=lambda w: (round(w.yc / 5), w.x0))
    for w in words:
        if w.size <= 0:
            continue
        nb = [v for v in words
              if v is not w and abs(v.yc - w.yc) < 8
              and v.x0 - w.x1 < 2.5 and w.x0 - v.x1 < 2.5]
        if not nb:
            continue
        ref = max(v.size for v in nb)
        if w.size <= 0.82 * ref:
            # The small word's vertical centre sits above (superscript) or
            # below (subscript) its neighbours' centres.
            if any(v.yc - w.yc > 1.0 for v in nb):
                w.sup = True
            elif any(w.yc - v.yc > 1.0 for v in nb):
                w.sub = True
    return words


def cluster_lines(words: list[W], tol: float = 3.0) -> list[list[W]]:
    """Group words into visual lines: full-size words anchor the lines,
    sub/superscripts attach to the nearest one."""
    lines: list[list[W]] = []
    small = [w for w in words if w.script]
    for w in sorted((w for w in words if not w.script),
                    key=lambda w: (w.yc, w.x0)):
        if lines and w.yc - lines[-1][0].yc <= tol:
            lines[-1].append(w)
        else:
            lines.append([w])
    for w in small:
        if not lines:
            lines.append([w])
            continue
        best = min(lines, key=lambda ln: abs(ln[0].yc - w.yc))
        if abs(best[0].yc - w.yc) < 8:
            best.append(w)
        else:
            lines.append([w])
    lines.sort(key=lambda ln: ln[0].yc)
    for ln in lines:
        ln.sort(key=lambda w: w.x0)
    return lines


def _script_text(text: str, kind: str, mode: str) -> str:
    """Render one sub/superscript word: as <sub>/<sup> markup ("html"), or
    as Unicode glyphs where they exist and a plain caret/underscore form
    otherwise ("text", for titles, which render as plain text)."""
    if mode == "html":
        return f"<{kind}>{text}</{kind}>"
    table = SUPERSCRIPT_MAP if kind == "sup" else SUBSCRIPT_MAP
    conv = text.translate(table)
    if not any(c.isascii() and c.isalnum() for c in conv):
        return conv
    if kind == "sup":
        return "™" if text.upper() == "TM" else text
    return "_" + text


def render(words: list[W], mode: str = "text") -> str:
    """Join words in reading order into text, re-joining line breaks and
    closing up typesetter hyphenation. mode: "text" or "html"."""
    out = ""
    prev: W | None = None
    for w in words:
        if w.sup:
            text = _script_text(w.text, "sup", mode)
        elif w.sub:
            text = _script_text(w.text, "sub", mode)
        else:
            text = w.text
        if prev is None:
            out = text
        elif w.yc - prev.yc > 5:                         # new line
            if out.endswith("-") and not w.sup:
                out = join_hyphenated(out[:-1], text)
            elif out.endswith(("–", "—")):
                out += text
            else:
                out += " " + text
        else:                                           # same line
            gap = w.x0 - prev.x1
            # A script glues to the word it modifies; a full-size word after
            # a script needs the usual space to count as a new word.
            tight = 2.0 if w.script else 1.2 if prev.script else 1.0
            out += text if gap < tight else " " + text
        prev = w
    # Markup from consecutive script words of one kind reads better merged.
    out = re.sub(r"</sup>\s?<sup>", "", out)
    out = re.sub(r"</sub>\s?<sub>", "", out)
    out = re.sub(r"\s+([,;:])", r"\1", out)
    out = re.sub(r"\s+\.(?![.\w])", ".", out)
    out = PUA_RE.sub("•", out)
    return norm_space(out)


def owner_is_bold(w: W, line: list[W]) -> bool:
    """A sub/superscript, or a bare symbol (a glyph the bold face lacks is
    set in the regular face mid-title), belongs to the lettered full-size
    word it follows."""
    if not w.script and w.lettered:
        return w.bold
    left = [v for v in line if not v.script and v.lettered
            and v.x0 <= w.x0 + 0.5]
    return max(left, key=lambda v: v.x0).bold if left else w.bold


class Line:
    """One visual line of a program page, with its layout role."""
    __slots__ = ("words", "text", "html", "x0", "x1", "yc", "size", "bold",
                 "banner", "page", "gap")

    def __init__(self, words: list[W], page: int, gap: float | None,
                 banner: bool = False):
        self.words = words
        self.text = render(words, "text")
        self.html = render(words, "html")
        self.x0 = min(w.x0 for w in words)
        self.x1 = max(w.x1 for w in words)
        full = [w for w in words if not w.script] or words
        self.yc = full[0].yc
        self.size = max(w.size for w in full)
        lettered = [w for w in full if w.lettered] or full
        nb = sum(1 for w in lettered if w.bold)
        full = lettered
        self.bold = ("bold" if nb == len(full)
                     else "none" if nb == 0 else "mixed")
        self.banner = banner
        self.page = page
        self.gap = gap            # vertical distance from the previous line

    def part_words(self, bold: bool) -> list[W]:
        return [w for w in self.words if owner_is_bold(w, self.words) == bold]

    def part(self, bold: bool, mode: str = "text") -> str:
        """The line's bold (or regular) words only — a heading's title vs.
        the regular-face speaker tail set on the same line."""
        sel = self.part_words(bold)
        return render(sel, mode) if sel else ""


def page_lines(page, page_no: int) -> tuple[date | None, list[Line]]:
    """The page's running-header date and its body lines (header and
    footer stripped; day/section banners kept as markers)."""
    words = page_words(page)
    lines: list[Line] = []
    page_date: date | None = None
    prev_yc: float | None = None
    for ln in cluster_lines(words):
        full = [w for w in ln if not w.script] or ln
        size = max(w.size for w in full)
        text = render(ln, "text")
        if size < 9.5:                                   # running header
            d = parse_date(text)
            if d and page_date is None:
                page_date = d
            continue
        if any(w.serif for w in full) and FOOTER_RE.match(text):
            continue
        if all(w.script for w in ln) and lines:
            # A sub/superscript the line clustering could not attach:
            # it belongs to the preceding line.
            lines[-1] = Line(lines[-1].words + ln, page_no, lines[-1].gap,
                             banner=lines[-1].banner)
            continue
        yc = full[0].yc
        if not any(w.lettered for w in full) and prev_yc is not None \
                and yc - prev_yc < 6:
            continue        # stray marks hugging the line above (symbol font)
        gap = None if prev_yc is None else yc - prev_yc
        prev_yc = yc
        lines.append(Line(ln, page_no, gap, banner=size >= 13.5))
    return page_date, lines


# =============================================================================
# Program model.
# =============================================================================
class Program:
    def __init__(self) -> None:
        self.sessions: list[dict] = []
        self.aff_pool: set[str] = set()
        self.by_code: dict[str, dict] = {}      # at-a-glance code -> session

    def new_session(self, kind: str, title: str, code: str, day: date | None,
                    color: str) -> dict:
        s = {
            "code": code,
            "title": title,
            "color": color,
            "kind": kind,                       # internal; dropped on output
            "day": day,                         # internal; dropped on output
            "tags": [],
            "start_ts": None, "end_ts": None,
            "location": None,
            "presider": None, "presider_aff": None,
            "details": [],                      # paragraphs; joined on output
            "talks": [],
        }
        self.sessions.append(s)
        return s

    def new_talk(self, s: dict, code: str, title: str, color: str) -> dict:
        t = {
            "code": code,
            "title": title,
            "color": color,
            "start_ts": None, "end_ts": None,
            "speaker": None, "first_author": None, "last_author": None,
            "authors": [], "institutions": [],
            "abstract": [],                     # paragraphs; joined on output
        }
        s["talks"].append(t)
        return t


def expand_room(room: str) -> str:
    room = norm_space(room)
    for rx, rep in ROOM_EXPANSIONS:
        room = rx.sub(rep, room)
    return room


def split_people(text: str) -> tuple[str, str]:
    """"<name>, <aff> and <name>, <aff>" -> ("name; name", "aff; aff").

    A segment without a comma is not a person but the tail of the previous
    affiliation (an institution named "<A> and <B>")."""
    parts = re.split(r"\s+and\s+", norm_space(text))
    people: list[tuple[str, str]] = []
    for p in parts:
        p = p.strip().rstrip(";,")
        paren = re.match(r"^([^(,]+?)\s*\(([^)]+)\)$", p)
        if "," in p:
            name, aff = p.split(",", 1)
            people.append((name.strip(), aff.strip()))
        elif paren:                       # "<name> (<affiliation>)"
            people.append((paren.group(1).strip(), paren.group(2).strip()))
        elif people:
            people[-1] = (people[-1][0], f"{people[-1][1]} and {p}")
        elif p:
            people.append((p, ""))
    return ("; ".join(n for n, _ in people),
            "; ".join(a for _, a in people))


def parse_markers(tok: str) -> list[int]:
    nums = []
    for m in re.finditer(r"<sup>([^<]*)</sup>", tok):
        for d in re.findall(r"\d+", m.group(1)):
            n = int(d)
            if n not in nums:
                nums.append(n)
    return nums


def strip_tags(s: str) -> str:
    return norm_space(TAG_RE.sub("", s))


PROSE_RE = re.compile(
    r"(?<![\w'’-])(the|a|an|to|we|is|are|this|that|which|by|from|with|using|"
    r"our|its|has|have|was|were|be|been|as|into|than|these|here|paper|study|"
    r"work)(?![\w'’-])")


def prose_like(ln: Line) -> bool:
    """Running text (an abstract line) as opposed to a name or affiliation
    list: it carries sentence punctuation or everyday function words."""
    text = strip_tags(re.sub(r"<su[bp]>.*?</su[bp]>", "", ln.html))
    if re.search(r"[a-z]\.\s+[A-Z]", text):
        return True
    return bool(PROSE_RE.search(text))


def split_paper_body(lines: list[Line]) -> tuple[list[Line], list[Line],
                                                 list[Line]]:
    """A paper's body -> (author lines, affiliation lines, abstract lines).

    Author lines are comma lists of names; with several affiliations the
    affiliation list starts with a superscript marker and may wrap (its
    continuation lines carry further markers or are short); with a single
    affiliation there are no markers and it is the line after the authors.
    The abstract is prose and follows."""
    i, n = 0, len(lines)

    def abstract_start(k: int) -> bool:
        # The abstract usually opens after a paragraph gap; when the layout
        # has none it is recognised by reading as prose.
        ln = lines[k]
        return (k > 0 and ln.gap is not None and ln.gap > 15.5) \
            or prose_like(ln)

    authors: list[Line] = []
    while i < n and not lines[i].html.startswith("<sup>") \
            and not abstract_start(i):
        authors.append(lines[i])
        i += 1
    affs: list[Line] = []
    if i < n and lines[i].html.startswith("<sup>"):
        affs.append(lines[i])
        i += 1
        while i < n and not abstract_start(i)                 and (re.search(r"<sup>[0-9]", lines[i].html)
                     or lines[i].x1 < 450):
            affs.append(lines[i])
            i += 1
    elif len(authors) >= 2:
        # Names wrap; the last, short name line ends the list and the
        # affiliation stands on the line after it. Anything beyond that is
        # the abstract (a layout without the paragraph gap).
        j = next((k for k, ln in enumerate(authors) if ln.x1 < 450),
                 len(authors) - 2)
        a = j + 1 if j + 1 < len(authors) and authors[j + 1].x1 < 450 else j
        rest = authors[a + 1:]
        affs = [authors[a]]
        authors = authors[:a]
        # A single affiliation that wrapped: its first part ended the
        # author block without a comma and reads as an institution.
        if authors and "," not in authors[-1].text \
                and re.search(r"\b(University|Institute|Laboratory|Department|"
                              r"School|College|Center|Centre|Corporation|"
                              r"Company|Inc|Ltd)\b", authors[-1].text) \
                and not re.search(r"[A-Z][a-z]+\s[A-Z][a-z]+$",
                                  authors[-1].text):
            affs.insert(0, authors.pop())
        return authors, affs, rest + lines[i:]
    return authors, affs, lines[i:]


def paragraphs(lines: list[Line], mode: str = "html") -> list[str]:
    """Join lines into paragraphs, splitting where the vertical gap opens
    (a page break is not a split)."""
    out: list[str] = []
    cur: list[W] = []
    for ln in lines:
        if cur and ln.gap is not None and ln.gap > 15.5:
            out.append(render(cur, mode))
            cur = []
        cur += ln.words
    if cur:
        out.append(render(cur, mode))
    return [p for p in out if p]


def parse_author_block(author_lines: list[Line], aff_lines: list[Line],
                       t: dict, prog: Program) -> None:
    """Author lines (names with superscript affiliation markers) and the
    numbered affiliation lines -> authors / institutions."""
    author_html = " ".join(ln.html for ln in author_lines)
    aff_html = " ".join(ln.html for ln in aff_lines)
    author_html = re.sub(r"-\s(?=[a-z])", "", author_html)   # line-end hyphen

    institutions: list[dict] = []
    if aff_html:
        if "<sup>" in aff_html:
            for piece in re.split(r",?\s*(?=<sup>)", aff_html):
                m = re.match(r"^<sup>(\d+)</sup>\s*(.*)$", piece.strip())
                if not m:
                    continue
                name = strip_tags(m.group(2)).rstrip(",")
                if name:
                    institutions.append({"n": int(m.group(1)), "name": name})
        else:
            name = strip_tags(aff_html)
            if name:
                institutions.append({"n": 1, "name": name})
    known = {i["n"] for i in institutions}

    authors: list[dict] = []
    for tok in re.split(r",\s*(?![^<]*</sup>)", author_html):
        tok = tok.strip()
        if not tok:
            continue
        name = strip_tags(re.sub(r"<sup>.*?</sup>", "", tok)).strip(" ,;")
        if not name:
            continue
        insts = [n for n in parse_markers(tok) if n in known]
        if not insts and len(known) == 1:
            insts = sorted(known)
        authors.append({"name": name, "insts": insts})

    t["authors"] = authors
    t["institutions"] = institutions
    if authors:
        t["speaker"] = authors[0]["name"]
        t["first_author"] = authors[0]["name"]
        t["last_author"] = authors[-1]["name"]
    for i in institutions:
        prog.aff_pool.add(i["name"])


def set_single_speaker(t: dict, text: str, prog: Program) -> None:
    """"<name>, <affiliation>" (or "<name>, <position>, <company>": the
    company is the last part) for lectures with one speaker. A pair of
    speakers "<A> & <B>, <aff>" shares the affiliation."""
    text = norm_space(text).strip(" ,")
    parts = [p.strip() for p in text.split(",") if p.strip()]
    if not parts:
        return
    names = [n.strip() for n in re.split(r"\s*&\s*|\s+and\s+", parts[0])
             if n.strip()]
    aff = parts[-1] if len(parts) > 1 else ""
    t["authors"] = [{"name": n, "insts": [1] if aff else []} for n in names]
    t["institutions"] = [{"n": 1, "name": aff}] if aff else []
    t["speaker"] = names[0]
    t["first_author"] = names[0]
    t["last_author"] = names[-1]
    if aff:
        prog.aff_pool.add(aff)


def split_tutorial_heading(title: str) -> tuple[str, str]:
    """"<title>, <speaker>, <aff>" -> (title, "speaker, aff") when the
    heading carries the speaker; a heading whose speaker sits on the next
    line is returned whole."""
    parts = [p.strip() for p in title.split(",")]
    if len(parts) >= 3 and len(parts[-1]) <= 40 and len(parts[-2]) <= 40 \
            and not re.search(r"\b(and|of|for|the)\b", parts[-2], re.I):
        return ", ".join(parts[:-2]), f"{parts[-2]}, {parts[-1]}"
    return title, ""


def gather_bold(lines: list[Line], i: int, stop_at_code: bool
                ) -> tuple[str, str, int]:
    """Join line i's bold words with those of the bold lines that continue
    it (a wrapped heading or paper title). Returns (bold text, the
    regular-face tail set on those lines, index of the first line after).
    Continuation lines are blanked so the main loop skips them."""
    words: list[W] = []
    tail: list[str] = []
    j = i
    while j < len(lines):
        ln = lines[j]
        if j > i:
            if ln.bold not in ("bold", "mixed") or ln.banner \
                    or TIME_LINE_RE.match(ln.text) \
                    or TIME_RANGE_RE.match(ln.text) \
                    or (stop_at_code and TALK_CODE_RE.match(ln.text)) \
                    or any(rx.match(ln.text) for _, rx in HEADINGS):
                break
        words += ln.part_words(True)
        if ln.bold == "mixed":
            tl = ln.part(False)
            if re.search(r"[A-Za-z]{2}", tl):
                tail.append(tl)
        if j > i:
            ln.text = ""
        j += 1
    return render(words, "text"), norm_space(" ".join(tail)), j


# =============================================================================
# The at-a-glance table and the topics list.
# =============================================================================
def parse_glance(pages, page_nos: list[int]) -> list[dict]:
    """Rows of the schedule table: {weekday, start, end, room, label}."""
    rows: list[dict] = []
    weekday = None
    carry: list[tuple[str, str]] = []
    for pn in page_nos:
        table = pages[pn].extract_table() or []
        for raw in table:
            cells = [norm_space(c or "") for c in raw]
            if not any(cells):
                continue
            time_text = " ".join(cells[:3])
            ranges = re.findall(r"(%s)\s*[-–—]\s*(%s)" % (_TIME, _TIME),
                                time_text, re.I)
            label = cells[4] if len(cells) > 4 else ""
            room = cells[3] if len(cells) > 3 else ""
            if not ranges and not room and not label:
                head = cells[0]
                wd = head.split()[0].title() if head else ""
                if wd in WEEKDAYS:
                    weekday = wd
                continue
            if ranges:
                start, end = ranges[0]
                carry = ranges[1:]
            elif carry:
                start, end = carry.pop(0)
            else:
                continue
            if not label and room:         # a group row ("Technical Sessions")
                label, room = room, ""
            if not label:
                continue
            rows.append({"weekday": weekday, "start": start, "end": end,
                         "room": room, "label": label})
    return rows


def parse_topics(pages, page_nos: list[int]) -> dict[str, str]:
    """"<AREA NAME> (<CODE>)" headings -> {CODE: "Area Name"}."""
    topics: dict[str, str] = {}
    small = {"and", "of", "for", "the", "in", "on"}
    for pn in page_nos:
        for ln in (pages[pn].extract_text(x_tolerance=1.5, y_tolerance=3)
                   or "").splitlines():
            m = TOPIC_HEAD_RE.match(norm_space(ln))
            if not m:
                continue
            name = " ".join(w.lower() if w.lower() in small else w.capitalize()
                            for w in m.group(1).split())
            name = name[0].upper() + name[1:]
            topics[m.group(2)] = name
    return topics


# =============================================================================
# The day-by-day program.
# =============================================================================
def parse_program(pages, page_nos: list[int], prog: Program,
                  topics: dict[str, str]) -> None:
    s: dict | None = None        # current session
    t: dict | None = None        # current talk
    phase = "none"               # none | session | talk-head | talk-body
    pending_start: str | None = None
    pending_end: str | None = None
    tail = ""                    # regular-face speaker text awaiting a talk
    body: list[Line] = []        # the current talk's regular lines
    para: list[Line] = []        # lines of the session paragraph being collected
    para_kind = ""               # "" | details
    day: date | None = None
    tutorial_title = ""

    def flush_para() -> None:
        nonlocal para
        if not para:
            return
        if para_kind == "details" and s is not None:
            s["details"].extend(paragraphs(para))
        para = []

    def finish_talk() -> None:
        nonlocal t, tail, body
        flush_para()
        if t is not None:
            rest = body
            if s["kind"] == "technical":
                a_lines, f_lines, rest = split_paper_body(body)
                parse_author_block(a_lines, f_lines, t, prog)
            elif s["kind"] == "keynote":
                # "<speaker>, <position>, <company>" (may wrap), then prose.
                k = 0
                while k < len(body) and not prose_like(body[k]) \
                        and not (k and body[k].gap is not None
                                 and body[k].gap > 15.5):
                    tail = norm_space(tail + " " + body[k].text)
                    k += 1
                rest = body[k:]
            if tail:
                set_single_speaker(t, tail, prog)
            t["abstract"] = paragraphs(rest)
            tail = ""
        body = []
        t = None

    def start_talk(code: str, title: str) -> dict:
        nonlocal t
        finish_talk()
        invited = bool(INVITED_RE.search(title))
        title = INVITED_RE.sub("", title).strip(" ,")
        if s["kind"] == "keynote":
            color = "orange"
        elif s["kind"] in ("tutorial", "course"):
            color = "fuchsia"
        else:
            color = "indigo" if invited else "sky"
        t = prog.new_talk(s, code, title, color)
        if pending_start:
            t["start_ts"] = iso(day, parse_clock(pending_start))
        if pending_end:
            t["end_ts"] = iso(day, parse_clock(pending_end))
        return t

    for pn in page_nos:
        page_date, lines = page_lines(pages[pn], pn)
        if page_date:
            day = page_date
        for i, ln in enumerate(lines):
            text = ln.text
            if not text:
                continue                      # consumed continuation line
            if ln.banner:                     # a day banner: section break
                finish_talk()
                flush_para()
                phase = "none"
                continue
            new_para = ln.gap is not None and ln.gap > 15.5
            centred = ln.x0 > 120 and ln.x1 < 500

            # ---- headings: a new session ------------------------------------
            head = None
            if ln.bold in ("bold", "mixed") and ln.x0 < 60:
                probe = ln.part(True) if ln.bold == "mixed" else text
                for kind, rx in HEADINGS:
                    if rx.match(probe):
                        head = kind
                        break
            if head:
                finish_talk()
                flush_para()
                bold_text, tail, _ = gather_bold(lines, i, stop_at_code=True)
                m = dict(HEADINGS)[head].match(bold_text)
                num, title = m.group(1), norm_space(m.group(2)).strip(" ,")
                if head == "session":
                    group = None
                    gm = GROUP_PREFIX_RE.match(title)
                    if gm:
                        group, title = gm.group(1), norm_space(gm.group(2))
                    gcode = (group or "").upper()
                    if gcode == "EP" or gcode == "EVENING PANEL":
                        skind, color, fmt = "panel", "rose", "Evening Panel"
                    elif re.search(r"\bkeynote", title, re.I):
                        skind, color, fmt = "keynote", "orange", "Keynote Session"
                    else:
                        skind, color, fmt = "technical", "blue", "Technical Session"
                    s = prog.new_session(skind, title, num, day, color)
                    s["tags"].append({"key": "Format", "value": fmt})
                    if group and skind == "technical":
                        full = topics.get(gcode) or GENRE_CODES.get(gcode)
                        s["tags"].append({"key": "Track", "value":
                                          f"{full} ({gcode})" if full else gcode})
                    prog.by_code[num] = s
                elif head == "tutorial":
                    if not tail:
                        title, tail = split_tutorial_heading(title)
                    s = prog.new_session("tutorial", title, f"T{num}", day,
                                         "fuchsia")
                    s["tags"].append({"key": "Format", "value": "Tutorial"})
                    prog.by_code[f"T{num}"] = s
                    tutorial_title = title
                else:
                    s = prog.new_session("course", title, f"SC{num}", day,
                                         "fuchsia")
                    s["tags"].append({"key": "Format", "value": "Short Course"})
                    prog.by_code[f"SC{num}"] = s
                    tail = ""
                phase = "session"
                para_kind = ""
                pending_start = pending_end = None
                continue
            if s is None or phase == "none":
                continue                      # front matter / section intros

            # ---- time lines ---------------------------------------------------
            m = TIME_RANGE_RE.match(text)
            if m and ln.bold == "bold":
                flush_para()
                pending_start, pending_end = m.group(1), m.group(2)
                if s["kind"] == "tutorial":
                    # The tutorial is one lecture: session == talk.
                    t = start_talk(s["code"], tutorial_title)
                    s["start_ts"], s["end_ts"] = t["start_ts"], t["end_ts"]
                    phase = "talk-body"
                else:
                    phase = "talk-head"
                continue
            m = START_ROOM_RE.match(text)
            if m or (TIME_LINE_RE.match(text) and ln.bold == "bold"):
                m = m or TIME_LINE_RE.match(text)
                flush_para()
                room = m.group(2) if m.re is START_ROOM_RE else None
                if s["start_ts"] is None:
                    s["start_ts"] = iso(day, parse_clock(m.group(1)))
                    if room:
                        s["location"] = expand_room(room)
                    phase = "session"
                else:
                    pending_start, pending_end = m.group(1), None
                    phase = "talk-head"
                continue

            # ---- the paper / lecture title ------------------------------------
            if phase == "talk-head" and ln.bold in ("bold", "mixed"):
                probe = ln.part(True) if ln.bold == "mixed" else text
                if TALK_CODE_RE.match(probe):
                    bold_text, tl, _ = gather_bold(lines, i, stop_at_code=False)
                    m = TALK_CODE_RE.match(bold_text)
                    t = start_talk(m.group(1).upper(), m.group(2))
                    tail = tl
                    phase = "talk-body"
                    continue
            if centred and ln.bold == "bold":
                continue                      # a section banner ("Keynote Papers")

            # ---- regular lines --------------------------------------------------
            if phase == "talk-body" and tail.endswith(",") and ln.bold == "none" \
                    and not body:
                tail = norm_space(tail + " " + text)     # speaker tail wraps
                continue
            m = CHAIR_RE.match(text)
            if m and phase in ("session", "talk-body"):
                flush_para()
                para_kind = ""
                chair_text = m.group(2)
                # A chair line that fills its width may wrap onto a short line.
                if ln.x1 > 500 and i + 1 < len(lines) \
                        and lines[i + 1].bold == "none" \
                        and lines[i + 1].x1 < 450 \
                        and not CHAIR_RE.match(lines[i + 1].text) \
                        and not TIME_RE.search(lines[i + 1].text):
                    chair_text = norm_space(chair_text + " " + lines[i + 1].text)
                    lines[i + 1].text = ""
                names, affs = split_people(chair_text)
                if names:
                    s["presider"] = (s["presider"] + "; " + names
                                     if s["presider"] else names)
                    s["presider_aff"] = (s["presider_aff"] + "; " + affs
                                         if s["presider_aff"] else affs)
                    for a in affs.split(";"):
                        if a.strip():
                            prog.aff_pool.add(a.strip())
                continue
            if phase == "session":
                if s["kind"] == "tutorial" and not tail and ln.bold == "none" \
                        and not para and len(text) < 90 and "," in text \
                        and not text.endswith("."):
                    tail = text                  # "<speaker>, <affiliation>"
                    continue
                if new_para:
                    flush_para()
                para_kind = "details"
                para.append(ln)
                continue
            if phase == "talk-body":
                if s["kind"] == "tutorial" and s["location"] is None \
                        and ln.bold == "none" and len(text) < 40 and not body \
                        and "," not in text:
                    s["location"] = expand_room(text)
                    continue
                body.append(ln)
                continue
    finish_talk()
    flush_para()


# =============================================================================
# Assembly.
# =============================================================================
def derive_conference_name(pages) -> str:
    for pg in pages[:4]:
        txt = pg.extract_text() or ""
        m = re.search(r"WELCOME\s+TO\s+([A-Z]{2,10}\s+\d{4})", txt)
        if m:
            return norm_space(m.group(1))
    return CONFERENCE_NAME


def main() -> None:
    _bootstrap_pdfplumber()
    import pdfplumber

    if not PROGRAM_PDF.exists():
        log(f"[process] ERROR: {PROGRAM_PDF} is missing; run the downloader.")
        raise SystemExit(1)

    with pdfplumber.open(str(PROGRAM_PDF)) as pdf:
        pages = pdf.pages
        name = derive_conference_name(pages)
        log(f"[process] {name}: {len(pages)} pages")
        harvest_vocabulary(pages)

        # Classify pages by their first lines.
        first_lines: list[list[str]] = []
        for pg in pages:
            txt = pg.extract_text(x_tolerance=1.5, y_tolerance=3) or ""
            first_lines.append([norm_space(l) for l in txt.splitlines()[:3]])
        program_pages = [i for i, fl in enumerate(first_lines)
                         if fl and parse_date(fl[0]) and "|" in fl[0]]
        if not program_pages:
            log("[process] ERROR: no program pages found (running headers "
                "of the shape '<Weekday>, <Month> <D>, <YYYY> | ...').")
            raise SystemExit(1)
        first_prog = program_pages[0]
        glance_start = next((i for i, fl in enumerate(first_lines)
                             if any(GLANCE_RE.match(l) for l in fl)), None)
        topics_start = next((i for i, fl in enumerate(first_lines)
                             if any(TOPICS_RE.match(l) for l in fl)), None)
        glance_pages = (list(range(glance_start, first_prog))
                        if glance_start is not None else [])
        topics_pages = (list(range(topics_start, glance_start or first_prog))
                        if topics_start is not None else [])

        topics = parse_topics(pages, topics_pages)
        log(f"[process] topics: {len(topics)} areas")
        glance = parse_glance(pages, glance_pages)
        log(f"[process] at-a-glance: {len(glance)} rows")

        prog = Program()
        parse_program(pages, program_pages, prog, topics)

    # Weekday -> date, from the program pages' running headers.
    day_of: dict[str, date] = {}
    for s in prog.sessions:
        if s["day"]:
            day_of.setdefault(WEEKDAYS[s["day"].weekday()], s["day"])

    # Session end times and rooms from the at-a-glance table; the other
    # rows become Event sessions.
    for row in glance:
        d = day_of.get(row["weekday"] or "")
        if d is None:
            continue
        m = GLANCE_CODE_RE.match(row["label"])
        if m:
            code = m.group(1).upper()
            s = prog.by_code.get(code)
            if s is None and code == "EP":
                s = next((x for x in prog.sessions if x["kind"] == "panel"), None)
            if s is None:
                continue
            if s["end_ts"] is None:
                s["end_ts"] = iso(d, parse_clock(row["end"]))
            if s["start_ts"] is None:
                s["start_ts"] = iso(d, parse_clock(row["start"]))
            if row["room"]:
                room = expand_room(row["room"])
                if s["location"] and s["location"] != room:
                    log(f"[process] note: {code} room differs: program page "
                        f"{s['location']!r}, at-a-glance {room!r} (using the "
                        f"table)")
                s["location"] = room
            continue
        if re.match(r"^Technical Sessions$", row["label"], re.I):
            continue
        title, note = row["label"], ""
        pm = PAREN_TAIL_RE.match(title)
        if pm:
            title, note = pm.group(1), pm.group(2)
        e = prog.new_session("event", norm_space(title), "", d, "rose")
        e["tags"].append({"key": "Format", "value": "Event"})
        if HIDDEN_EVENT_RE.match(e["title"]):
            e["hidden"] = True
        e["start_ts"] = iso(d, parse_clock(row["start"]))
        e["end_ts"] = iso(d, parse_clock(row["end"]))
        if row["room"]:
            e["location"] = expand_room(row["room"])
        if note:
            e["details"].append(note)

    # Talk end times: the next paper's start, else the session's end.
    for s in prog.sessions:
        kids = s["talks"]
        for k, t in enumerate(kids):
            if t["end_ts"]:
                continue
            nxt = kids[k + 1]["start_ts"] if k + 1 < len(kids) else None
            if nxt and t["start_ts"] and nxt > t["start_ts"]:
                t["end_ts"] = nxt
            elif s["end_ts"] and t["start_ts"] and s["end_ts"] > t["start_ts"]:
                t["end_ts"] = s["end_ts"]
            elif t["start_ts"]:
                t["end_ts"] = add_minutes(t["start_ts"], DEFAULT_TALK_MINUTES)
        if s["start_ts"] and s["end_ts"] is None and kids:
            last = max((t["end_ts"] for t in kids if t["end_ts"]), default=None)
            s["end_ts"] = last or add_minutes(s["start_ts"], 60)

    # Output.
    talks = [t for s in prog.sessions for t in s["talks"]]
    sessions_out = []
    for s in prog.sessions:
        o = {k: v for k, v in s.items() if k not in ("kind", "day")}
        o["details"] = "\n\n".join(p for p in s["details"] if p)
        o["talks"] = []
        for t in s["talks"]:
            ot = dict(t)
            ot["abstract"] = "\n\n".join(p for p in t["abstract"] if p)
            o["talks"].append({k: v for k, v in ot.items()
                               if v not in (None, "", []) or k == "code"})
        sessions_out.append({k: v for k, v in o.items()
                             if v not in (None, "", [])
                             or k in ("code", "talks")})

    data = {
        "conference_name": name,
        "timezone": CONFERENCE_TIMEZONE,
        "sessions": sessions_out,
        "session_types": SESSION_TYPES,
        "talk_types": TALK_TYPES,
        "affiliation_sources": sorted(prog.aff_pool),
    }
    if CURATOR:
        data["curator"] = CURATOR
    if VENUE_MAPS:
        data["maps"] = VENUE_MAPS
    OUTPUT_JSON.write_text(
        json.dumps(data, indent=2, ensure_ascii=False),
        encoding="utf-8")
    kinds: dict[str, int] = {}
    for s in prog.sessions:
        kinds[s["kind"]] = kinds.get(s["kind"], 0) + 1
    log(f"[process] wrote {OUTPUT_JSON.name}: {len(sessions_out)} sessions "
        f"{kinds}, {len(talks)} talks, "
        f"{len(prog.aff_pool)} affiliation strings")
    missing = [t["code"] for t in talks if not t.get("authors")]
    if missing:
        log(f"[process] WARNING: {len(missing)} talks without authors: "
            f"{missing[:12]}")
    undated = [s["code"] or s["title"][:20] for s in prog.sessions
               if not s["start_ts"] or not s["end_ts"]]
    if undated:
        log(f"[process] WARNING: {len(undated)} sessions without full times: "
            f"{undated[:12]}")


if __name__ == "__main__":
    main()
