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

"""
process_program.py — PROCESS ONLY.

The "processor" half of the pipeline. It reads the program PDF the downloader
saved into data/ (no network, no browser) and emits the conference_data.json
that the shared builder consumes.

Source of record — data/program.pdf — is a typeset (TeX) landscape schedule,
one page per half-day plus a closing poster list. Its layout is regular, and
the parser leans on three things the PDF exposes for every word: its position,
its font (bold / italic / sans / regular) and its size. All shapes below are
FORMAT, not content:

  - A day header: a bold 12 pt centred line "<Weekday> <Morning|Evening>
    <Month> <D>, <YYYY>".
  - A time-led row: a left-margin "<H:MM>" followed by the row's text. Rows
    come in three flavours, told apart by the block they sit in:
      * standalone (before any session header): a bold event label, e.g.
        "<Event> [<room>]", "<Weekday>, <Mon.> <D>, <Event> at <room>", or
        "<Event> — <rooms>";
      * plenary (under a "Plenary Session [<room>] <Chair>, Chair" line): one
        full-width talk, "<Speaker>, <Affiliation>, “<Title>”";
      * parallel (under a four-column session header): one cell per column,
        each "<Speaker>, <Affiliation>, “<Title>”", wrapping onto further
        lines inside its column; an optional red "Abs" tag follows a title.
    A "— Break —" row is a break.
  - A parallel session header: a line of italic session titles (one per
    column, possibly wrapping), a sans-serif line of room names, and one or
    more "<Chair>, Chair" lines. Vertical rules separate the columns.
  - The poster page: a bold "List of Posters" title, then two columns of
    entries "<Presenter> <Affiliation>" (bold + italic) over a quoted title.

Fonts carry the roles: bold = speaker/presenter or event label, italic =
affiliation or session title, sans = room, regular = everything else. Line
breaks inside a cell are re-joined; a word split by a trailing hyphen is
re-joined by a small rule set (proper-noun compounds and common compound
prefixes/suffixes keep their hyphen, everything else closes up). Accents that
TeX draws as separate marks are folded back onto their letters, and small
raised digits are turned into superscripts.

Type mapping onto the standard taxonomy: every talk in a parallel column is a
solicited talk, so Invited (the whole meeting is invitation-only; there is no
Contributed tier); the plenary rows are Plenary sessions with Plenary talks;
the poster session and its posters are Poster; breakfasts, breaks, receptions
and dinners are Event. The breaks start off hidden in the app.

Nothing from the program (titles, names, affiliations, session titles, rooms)
is hardcoded here; it is all extracted from the saved PDF at runtime.

Output (next to this script):
    conference_data.json
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import unicodedata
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
PAGE_JSON = DATA_DIR / "program_page.json"
OUTPUT_JSON = SCRIPT_DIR / "conference_data.json"

# Display name shown as the page title and the "<name> Sessions/Talks"
# headings. Derived at runtime from the Program page's own heading when the
# downloader's page JSON is present; this is the fallback.
CONFERENCE_NAME = "PQE 2027"
# The time zone the program's times are in: the one the conference is held
# in. It goes out as "timezone", and tells the app what "now" is on a device
# whose clock is set to another zone.
CONFERENCE_TIMEZONE = "America/Denver"

# Optional curator credit (schema: {name, affiliation?, link?}). None omits the
# line entirely.
CURATOR = None

# Durations used only when a row has no successor to end it (the program lists
# start times only; plenaries are 30-minute slots, parallel talks 20-minute).
PLENARY_MINUTES = 30
PARALLEL_MINUTES = 20

# Only the types this program actually uses are registered; the app hides any
# type with no items. RGB triples are the standard taxonomy tokens.
SESSION_TYPES = [
    {"id": "blue", "label": "Technical",
     "fg": "#2563eb", "bg_light": "#e8efff", "bg_dark": "#1a233d"},
    {"id": "orange", "label": "Plenary",
     "fg": "#ea580c", "bg_light": "#ffedd5", "bg_dark": "#3b1d0a"},
    {"id": "teal", "label": "Poster",
     "fg": "#0d9488", "bg_light": "#d6f3ef", "bg_dark": "#102b27"},
    {"id": "rose", "label": "Event",
     "fg": "#e11d48", "bg_light": "#ffe1e8", "bg_dark": "#38161f"},
]
TALK_TYPES = [
    {"id": "indigo", "label": "Invited",
     "fg": "#4f46e5", "bg_light": "#e6e4ff", "bg_dark": "#1d1a3d"},
    {"id": "orange", "label": "Plenary",
     "fg": "#ea580c", "bg_light": "#ffedd5", "bg_dark": "#3b1d0a"},
    {"id": "teal", "label": "Poster",
     "fg": "#0d9488", "bg_light": "#d6f3ef", "bg_dark": "#102b27"},
]

# The venue map (scripts/docs/VENUE_MAPS.md), written out unchanged as "maps".
# The venue publishes its floor plan as a vector drawing, so no outline is
# kept here. Each floor names its page of the plan in data/, each area gives
# one point on that page (in points, x to the right and y down from the
# page's top-left corner), and the builder takes the outline the plan draws
# around that point. Rooms that point into one divisible hall are cut apart
# along the dividers the plan draws, which is why a section the program does
# not use is listed too. The builder links the rooms to the program's
# locations by name and drops the ones no location names. The two floors are
# drawn at slightly different sizes and places on their pages, so each gives
# the same three points under "align" (the middle of each bank of elevators
# and the east tip of the south rooms), and the builder lines them up.
# The stairs beside the west elevators and the escalators join the two floors
# and carry an arrow ("to"): the stairs climb towards the north-east, the
# escalators towards the south-west.
VENUE_MAPS = [
    {"building": "The Cliff Lodge", "floor": "Lower Level L1",
     "building_short": ["Cliff Lodge", "Cliff"],
     "floor_short": ["Lower L1"],
     "plan": {"file": "venue_floor_plan.pdf", "page": 2},
     "align": {"west elevators": [250.9, 344.0],
               "east elevators": [454.5, 199.2],
               "south rooms tip": [237.5, 364.1]},
     "areas": [
        {"kind": "hall", "at": [313, 252]},
        {"kind": "room", "name": "Ballroom 1", "at": [216, 252]},
        {"kind": "room", "name": "Ballroom 2", "at": [248, 222]},
        {"kind": "room", "name": "Ballroom 3", "at": [279, 190]},
        {"kind": "room", "name": "Golden Cliff", "at": [90, 351]},
        {"kind": "room", "name": "Magpie B", "at": [169, 361]},
        {"kind": "room", "name": "Magpie A", "at": [204, 361]},
        {"kind": "restroom", "who": "women", "at": [203, 316]},
        {"kind": "restroom", "who": "men", "at": [222, 316]},
        {"kind": "elevator", "at": [254, 341]},
        {"kind": "elevator", "at": [248, 347]},
        {"kind": "elevator", "at": [444, 198]},
        {"kind": "elevator", "at": [444, 207]},
        {"kind": "elevator", "at": [465, 189]},
        {"kind": "elevator", "at": [465, 199]},
        {"kind": "stairs", "at": [260, 348],
         "to": {"Lobby Level L": [276, 332]}},
        {"kind": "stairs", "at": [284, 257]},
        {"kind": "stairs", "at": [368, 269]},
        {"kind": "escalator", "at": [366, 306],
         "to": {"Lobby Level L": [345, 330]}},
        {"kind": "escalator", "at": [371, 311],
         "to": {"Lobby Level L": [345, 330]}},
        {"kind": "entrance", "name": "Main Entrance", "at": [420.6, 289.7]},
    ]},
    {"building": "The Cliff Lodge", "floor": "Lobby Level L",
     "floor_short": ["Lobby L"],
     "plan": {"file": "venue_floor_plan.pdf", "page": 3},
     "align": {"west elevators": [246.8, 375.1],
               "east elevators": [453.0, 226.5],
               "south rooms tip": [233.1, 395.1]},
     "areas": [
        {"kind": "hall", "at": [300, 300]},
        {"kind": "room", "name": "Wasatch A", "at": [205, 392]},
        {"kind": "room", "name": "Wasatch B", "at": [160, 392]},
        {"kind": "restroom", "who": "women", "at": [317, 266]},
        {"kind": "restroom", "who": "men", "at": [268, 326]},
        {"kind": "elevator", "at": [250, 372]},
        {"kind": "elevator", "at": [244, 378]},
        {"kind": "elevator", "at": [443, 225]},
        {"kind": "elevator", "at": [443, 234]},
        {"kind": "elevator", "at": [463, 217]},
        {"kind": "elevator", "at": [463, 226]},
        {"kind": "stairs", "at": [263, 372],
         "to": {"Lower Level L1": [247, 388]}},
        {"kind": "stairs", "at": [276, 284]},
        {"kind": "stairs", "at": [333, 390]},
        {"kind": "escalator", "at": [353, 343],
         "to": {"Lower Level L1": [380, 322]}},
        {"kind": "escalator", "at": [364, 347],
         "to": {"Lower Level L1": [380, 322]}},
    ]},
]

DATA_DIR.mkdir(parents=True, exist_ok=True)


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
_MONTH = r"[A-Z][a-z]{2,8}\.?"
TIME_RE = re.compile(r"^\d{1,2}:\d{2}$")
# "<Weekday> <Morning|Afternoon|Evening>[,] <Month> <D>, <YYYY>"
DAY_HEADER_RE = re.compile(
    r"^(%s)\s+(?:Morning|Afternoon|Evening)\s*,?\s+(%s)\s+(\d{1,2})\s*,\s*(\d{4})"
    % (_WD, _MONTH))
# "<Weekday>, <Mon.> <D>," leading an event line that names its own day.
EXPLICIT_DAY_RE = re.compile(
    r"^(%s)\s*,\s*(%s)\s+(\d{1,2})\s*,?\s*" % (_WD, _MONTH))
PLENARY_HEADER_RE = re.compile(
    r"Plenary\s+Session\s*(?:\[\s*([^\]]*?)\s*\])?\s*(.*)$", re.IGNORECASE)
CHAIR_RE = re.compile(r"^(.*?)\s*,?\s*Chairs?\s*$", re.IGNORECASE)
BREAK_RE = re.compile(r"^[—–-]*\s*Break\s*[—–-]*$", re.IGNORECASE)
VERSION_RE = re.compile(r"^ver\.", re.IGNORECASE)
POSTER_LIST_RE = re.compile(r"^List\s+of\s+Posters", re.IGNORECASE)
BRACKET_ROOM_RE = re.compile(r"\[\s*([^\]]+?)\s*\]")
QUOTE_OPEN = "“\"„"
QUOTE_CLOSE = "”\""
ABS_TAG_RE = re.compile(r"\s*\bAbs\b\.?\s*$")
ABS_GLUED_RE = re.compile(r"([”\"])\s*Abs\b")
SUPERSCRIPT_DIGITS = str.maketrans("0123456789+-=()", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾")

# TeX draws many accents as a separate mark glyph placed after its letter;
# the text layer therefore reads "<letter><mark>". Map each spacing mark to
# its combining form so the pair can be composed back into one character.
_U = unicodedata.lookup
_SPACING_ACCENTS = {
    _U("ACUTE ACCENT"): _U("COMBINING ACUTE ACCENT"),
    _U("GRAVE ACCENT"): _U("COMBINING GRAVE ACCENT"),
    _U("DIAERESIS"): _U("COMBINING DIAERESIS"),
    _U("CIRCUMFLEX ACCENT"): _U("COMBINING CIRCUMFLEX ACCENT"),
    _U("MODIFIER LETTER CIRCUMFLEX ACCENT"): _U("COMBINING CIRCUMFLEX ACCENT"),
    _U("SMALL TILDE"): _U("COMBINING TILDE"),
    _U("TILDE"): _U("COMBINING TILDE"),
    _U("CARON"): _U("COMBINING CARON"),
    _U("RING ABOVE"): _U("COMBINING RING ABOVE"),
    _U("CEDILLA"): _U("COMBINING CEDILLA"),
    _U("DOUBLE ACUTE ACCENT"): _U("COMBINING DOUBLE ACUTE ACCENT"),
    _U("MACRON"): _U("COMBINING MACRON"),
    _U("BREVE"): _U("COMBINING BREVE"),
    _U("DOT ABOVE"): _U("COMBINING DOT ABOVE"),
    _U("OGONEK"): _U("COMBINING OGONEK"),
}
_APOSTROPHE = _U("RIGHT SINGLE QUOTATION MARK")
SUBSCRIPT_DIGITS = str.maketrans("0123456789+-=()", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎")

# Generic English compound-forming words. When a line-end hyphen separates
# one of these from its neighbour, the hyphen is a real one and is kept;
# any other split is a typesetter's hyphenation and closes up.
COMPOUND_PREFIXES = {
    "atom", "black", "blue", "body", "bright", "broad", "cavity", "charge",
    "chip", "closed", "cold", "cross", "dark", "deep", "double", "dual",
    "electron", "energy", "far", "fast", "few", "fiber", "field", "first",
    "free", "frequency", "full", "gas", "half", "hard", "high", "hot",
    "large", "laser", "left", "light", "liquid", "long", "low", "many",
    "mass", "matter", "mid", "narrow", "near", "one", "open", "phase",
    "photon", "probe", "pulse", "pump", "quantum", "real", "red", "right",
    "scale", "second", "self", "shape", "short", "single", "size", "slow",
    "small", "soft", "solid", "spatial", "spectral", "spin", "state",
    "strong", "surface", "temporal", "thick", "thin", "third", "three",
    "time", "trapped", "two", "weak", "well", "white", "wide", "zero",
}
COMPOUND_SUFFIXES = {
    "assisted", "based", "body", "bound", "chip", "controlled", "cooled",
    "coupled", "cycle", "dependent", "dimensional", "dipole", "doped",
    "driven", "electron", "enhanced", "equivalent", "fiber", "field", "free",
    "gain", "independent", "induced", "infrared", "integrated", "inversion",
    "laser", "level", "like", "limited", "locked", "loss", "matched",
    "mediated", "noise", "optic", "optical", "optics", "particle", "phase",
    "photon", "plasmon", "power", "pulse", "pumped", "resolved", "scale",
    "selective", "sensitive", "shaped", "shifted", "specific", "speed",
    "spin", "state", "time", "trapped", "tuned", "type", "varying",
}


def norm_space(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def compose_accents(s: str) -> str:
    """Fold "<letter><spacing mark>" pairs back into accented letters.

    Only compositions that land in the ordinary Latin ranges are accepted; a
    mark that does not compose with its letter (an acute after a consonant,
    say) is the typesetter's apostrophe and becomes one.
    """
    out: list[str] = []
    for ch in s:
        comb = _SPACING_ACCENTS.get(ch)
        if comb and out and out[-1].isalpha():
            comp = unicodedata.normalize("NFC", out[-1] + comb)
            if len(comp) == 1 and 0xC0 <= ord(comp) < 0x180:
                out[-1] = comp
                continue
            if ch == _U("ACUTE ACCENT"):
                out.append(_APOSTROPHE)
                continue
        out.append(ch)
    return "".join(out)


# Vocabulary harvested from the PDF itself (filled in by main() before any
# page is parsed): every word that appears whole somewhere in the document,
# and every hyphenated compound that appears intact on one line. A line-end
# split is resolved against these first — the document usually spells the
# same word unbroken elsewhere — and only then against the rules below.
DOC_WORDS: set[str] = set()
DOC_HYPHENATED: set[str] = set()


def harvest_vocabulary(pages) -> None:
    for page in pages:
        for w in page.extract_words(x_tolerance=1.5, y_tolerance=3):
            text = compose_accents(w["text"])
            for tok in re.findall(r"[A-Za-zÀ-ɏ]+(?:-[A-Za-zÀ-ɏ]+)*",
                                  text):
                if "-" in tok:
                    DOC_HYPHENATED.add(tok.lower())
                    for part in tok.split("-"):
                        DOC_WORDS.add(part.lower())
                else:
                    DOC_WORDS.add(tok.lower())


def join_hyphenated(before: str, after: str) -> str:
    """Decide how "<before>-" at a line end continues with "<after>".

    Returns the joined text (either closed up or with the hyphen kept).
    """
    m = re.search(r"([A-Za-z0-9À-ɏ]+)$", before)
    n = re.match(r"^([A-Za-z0-9À-ɏ]+)", after)
    if not m or not n:
        return before + "-" + after
    a, b = m.group(1), n.group(1)
    keep = False
    if (a + b).lower() in DOC_WORDS and (a + "-" + b).lower() not in DOC_HYPHENATED:
        keep = False
    elif (a + "-" + b).lower() in DOC_HYPHENATED:
        keep = True
    elif len(a) == 1:                                 # X-ray, 2-level
        keep = True
    elif a.isupper() and b.isupper() and len(a) > 1:  # AT-/LAS -> ATLAS
        keep = False
    elif a[0].isupper() and b[0].isupper():           # Bose-/Einstein
        keep = True
    elif a[0].islower() and b[0].isupper():           # non-/Hermitian
        keep = True
    elif a.isdigit() or b.isdigit():
        keep = True
    elif a.lower() in COMPOUND_PREFIXES or b.lower() in COMPOUND_SUFFIXES:
        keep = True
    return before + ("-" if keep else "") + after


def parse_time(t: str) -> datetime:
    return datetime.strptime(t.strip(), "%H:%M")


def iso(d: date, t: datetime) -> str:
    return f"{d.isoformat()}T{t.strftime('%H:%M')}:00"


def add_minutes(ts: str, minutes: int) -> str:
    dt = datetime.fromisoformat(ts) + timedelta(minutes=minutes)
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def parse_month(name: str) -> int | None:
    name = name.rstrip(".")
    for fmt in ("%B", "%b"):
        try:
            return datetime.strptime(name, fmt).month
        except ValueError:
            pass
    return None


# =============================================================================
# Word model.
# =============================================================================
class W:
    """One PDF word with its role-bearing attributes."""
    __slots__ = ("text", "x0", "x1", "top", "bottom", "size", "role", "sup",
                 "sub")

    def __init__(self, w: dict):
        self.text = w["text"]
        self.x0, self.x1 = float(w["x0"]), float(w["x1"])
        self.top, self.bottom = float(w["top"]), float(w["bottom"])
        self.size = float(w.get("size") or 0)
        self.role = font_role(w.get("fontname") or "")
        self.sup = False
        self.sub = False

    @property
    def yc(self) -> float:
        """Vertical centre: the stable line coordinate even for sub/superscripts."""
        return (self.top + self.bottom) / 2

    def __repr__(self) -> str:  # debugging aid
        return f"W({self.text!r},{self.role},x={self.x0:.0f},t={self.top:.0f})"


def font_role(fontname: str) -> str:
    f = fontname.lower()
    if "ital" in f or "obli" in f or f.endswith("-it"):
        return "italic"
    if "medi" in f or "bold" in f:
        return "bold"
    if "san" in f or "helv" in f or "arial" in f:
        return "sans"
    return "regular"


def page_words(page) -> list[W]:
    """Extract the page's words, splitting at font/size changes, with accent
    marks re-attached and raised digits marked as superscripts."""
    raw = page.extract_words(x_tolerance=1.5, y_tolerance=3,
                             keep_blank_chars=False,
                             extra_attrs=["fontname", "size"])
    words = [W(w) for w in raw]

    # A bare accent mark split off as its own "word" (it sits above the
    # x-height, so the extractor may not keep it on the letter's line)
    # belongs to the word under it: find that host and drop the mark into
    # the host's text at the letter it covers.
    marks = [w for w in words if all(c in _SPACING_ACCENTS for c in w.text)]
    words = [w for w in words if w not in marks]
    for mk in marks:
        xc = (mk.x0 + mk.x1) / 2
        # (The extractor reports the font box, not the glyph box, so a mark
        # shares its line's vertical extent; horizontal overlap decides.)
        hosts = [w for w in words
                 if w.x0 - 1.5 <= xc <= w.x1 + 1.5
                 and abs(w.yc - mk.yc) < 8]
        if not hosts:
            words.append(mk)
            continue
        host = min(hosts, key=lambda w: abs(w.top - mk.bottom))
        n = len(host.text)
        est = int(round((xc - host.x0) / max(host.x1 - host.x0, 1e-6) * n))
        placed = False
        for idx in (est - 1, est, est - 2, est + 1):
            if 0 <= idx < n and host.text[idx].isalpha():
                if len(compose_accents(host.text[idx] + mk.text)) == 1:
                    host.text = (host.text[:idx + 1] + mk.text
                                 + host.text[idx + 1:])
                    placed = True
                    break
        if not placed:
            host.text += mk.text

    words.sort(key=lambda w: (round(w.yc / 5), w.x0))

    # Sub/superscripts: noticeably smaller than an adjacent word and
    # vertically offset from it (raised -> superscript, lowered -> subscript).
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
            if any(v.bottom - w.bottom > 1.2 for v in nb):
                w.sup = True
            elif any(w.bottom - v.bottom > 1.2 for v in nb):
                w.sub = True
    return words


def cluster_lines(words: list[W], tol: float = 3.0) -> list[list[W]]:
    """Group words into visual lines by vertical position.

    Full-size words anchor the lines (neighbouring lines can sit as little as
    four points apart where the layout staggers them, so the tolerance is
    tight); sub/superscripts, which are offset from their own line, are then
    attached to the nearest line.
    """
    lines: list[list[W]] = []
    small = [w for w in words if w.sup or w.sub]
    for w in sorted((w for w in words if not (w.sup or w.sub)),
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


def render_words(words: list[W]) -> str:
    """Join a run of words (already in reading order) into text, re-joining
    line breaks and closing up typesetter hyphenation."""
    out = ""
    prev: W | None = None
    for w in words:
        text = w.text
        if w.sup:
            text = text.translate(SUPERSCRIPT_DIGITS)
        elif w.sub:
            text = text.translate(SUBSCRIPT_DIGITS)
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
            tight = 2.0 if (w.sup or w.sub or prev.sup or prev.sub) else 1.0
            if gap < tight:
                out += text
            else:
                out += " " + text
        prev = w
    out = compose_accents(out)
    out = re.sub(r"\s+([,;:])", r"\1", out)
    out = re.sub(r"\s+\.(?![.\w])", ".", out)
    out = re.sub(r"\s*\+\s*", "+", out)
    # "A& M" -> "A&M": a stray space inside a letter-ampersand-letter token.
    out = re.sub(r"\b([A-Z])&\s+([A-Z])\b", r"\1&\2", out)
    return norm_space(out)


def line_text(line: list[W]) -> str:
    return render_words(line)


# =============================================================================
# Cell grammar: "<Speaker>, <Affiliation>, “<Title>” [Abs]".
# =============================================================================
def split_quoted(text: str) -> str:
    """Return the quoted title inside `text`, or the cleaned text itself."""
    text = ABS_GLUED_RE.sub(r"\1", text)
    text = ABS_TAG_RE.sub("", text)
    i = next((k for k, c in enumerate(text) if c in QUOTE_OPEN), -1)
    j = max(text.rfind(c) for c in QUOTE_CLOSE)
    if i >= 0 and j > i:
        return norm_space(text[i + 1:j])
    return norm_space(text.strip(" ,“”\""))


def parse_cell(words: list[W]) -> dict | None:
    """Parse one talk cell. Returns {speaker, aff, title} or None if the cell
    holds nothing (a bare "TBA" placeholder with no speaker or title)."""
    bold: list[W] = []
    ital: list[W] = []
    rest: list[W] = []
    seen_quote = False
    for w in words:
        if any(c in QUOTE_OPEN for c in w.text):
            seen_quote = True
        if w.role == "bold" and not seen_quote:
            bold.append(w)
        elif w.role == "italic" and not seen_quote:
            ital.append(w)
        else:
            rest.append(w)
    speaker = render_words(bold).strip(" ,")
    aff = render_words(ital).strip(" ,")
    title = split_quoted(render_words(rest))
    if not speaker and not aff and (not title or title.upper() == "TBA"):
        return None
    if not speaker and not title:
        return None
    return {"speaker": speaker, "aff": aff, "title": title}


# =============================================================================
# Page parsing.
# =============================================================================
def column_edges(page, words: list[W]) -> list[float]:
    """x positions of the vertical rules separating the parallel columns."""
    xs: list[float] = []
    for r in list(page.rects) + list(page.lines):
        w = float(r["x1"]) - float(r["x0"])
        h = float(r["bottom"]) - float(r["top"])
        if w < 2.5 and h > 40:
            xs.append((float(r["x0"]) + float(r["x1"])) / 2)
    xs = sorted(xs)
    edges: list[float] = []
    for x in xs:
        if not edges or x - edges[-1] > 20:
            edges.append(x)
    if len(edges) >= 3:
        return edges[:3] if len(edges) == 3 else edges
    # Fallback: split the text area into four equal columns.
    left = min((w.x0 for w in words if w.x0 > 55), default=60)
    right = max((w.x1 for w in words), default=float(page.width))
    step = (right - left) / 4
    return [left + step, left + 2 * step, left + 3 * step]


def col_of(x: float, edges: list[float]) -> int:
    for i, e in enumerate(edges):
        if x < e:
            return i
    return len(edges)


class Program:
    """Accumulates sessions/talks while the pages are walked."""

    def __init__(self) -> None:
        self.sessions: list[dict] = []
        self.aff_pool: set[str] = set()
        self.year: int | None = None
        self.n_plenary = 0
        self.poster_session: dict | None = None

    @property
    def talks(self) -> list[dict]:
        """Every talk, in program order (each lives in its session)."""
        return [t for s in self.sessions for t in s["talks"]]

    # -- helpers ---------------------------------------------------------
    def new_session(self, title: str, color: str, **kw) -> dict:
        sess = {"code": kw.pop("code", ""),
                "title": title, "color": color, "talks": []}
        sess.update({k: v for k, v in kw.items() if v})
        self.sessions.append(sess)
        return sess

    def add_talk(self, sess: dict, cell: dict, color: str,
                 start: str | None, end: str | None) -> dict:
        name = cell["speaker"] or "TBA"
        aff = cell["aff"]
        talk = {
            "code": "",
            "title": cell["title"] or "TBA",
            "color": color,
            "start_ts": start,
            "end_ts": end,
            "speaker": name,
            "speaker_pos": 0,
            "first_author": name,
            "last_author": name,
            "authors": [{"name": name, "insts": [1] if aff else []}],
        }
        if aff:
            talk["institutions"] = [{"n": 1, "name": aff}]
            self.aff_pool.add(aff)
        sess["talks"].append(talk)
        return talk

    def finish_session_times(self, sess: dict) -> None:
        kids = sess["talks"]
        starts = [t["start_ts"] for t in kids if t.get("start_ts")]
        ends = [t["end_ts"] for t in kids if t.get("end_ts")]
        if starts and not sess.get("start_ts"):
            sess["start_ts"] = min(starts)
        if ends and not sess.get("end_ts"):
            sess["end_ts"] = max(ends)


def parse_schedule_page(page, prog: Program, carry_day: date | None,
                        page_no: int) -> date | None:
    """Walk one schedule page. Returns the page's date (for carry-over)."""
    words = page_words(page)
    lines = cluster_lines(words)
    edges = column_edges(page, words)
    # Left text margin of each column (cell text is flush-left there).
    col_left: dict[int, float] = {}
    for w in words:
        if w.x0 < 58:
            continue
        c = col_of(w.x0, edges)
        col_left[c] = min(col_left.get(c, 1e9), w.x0)

    # The page's own day header (if any) dates every undated row on it.
    day = carry_day
    for ln in lines:
        txt = line_text(ln)
        m = DAY_HEADER_RE.match(txt)
        if m and all(w.size >= 11 for w in ln):
            month = parse_month(m.group(2))
            if month:
                day = date(int(m.group(4)), month, int(m.group(3)))
                prog.year = prog.year or day.year
            break
    if day is None:
        log(f"[warn] page {page_no}: no date found; rows will be undated.")

    # Row model: a list of (time_text, words, kind) built in order, where kind
    # is "event" | "plenary" | "parallel" | "break", plus header blocks.
    mode: str | None = None          # None | "plenary" | "header" | "parallel"
    plenary_sess: dict | None = None
    header: dict | None = None       # {"titles": {col: [W]}, "rooms": {...}, "chairs": {...}}
    block_sessions: dict[int, dict] = {}
    block_rows: list[dict] = []      # rows of the current parallel block
    rows: list[dict] = []            # every time-led row on the page, in order
    cur_row: dict | None = None

    def flush_parallel_block() -> None:
        nonlocal block_rows, block_sessions
        if not header and not block_rows:
            return
        # Build one session per column that has a title, room, or talks.
        cols = set()
        if header:
            cols |= set(header["titles"]) | set(header["rooms"]) | set(header["chairs"])
        for r in block_rows:
            cols |= set(r["cells"])
        for c in sorted(cols):
            title = render_words(header["titles"].get(c, [])) if header else ""
            room = render_words(header["rooms"].get(c, [])) if header else ""
            chair = ""
            if header and header["chairs"].get(c):
                ctext = render_words(header["chairs"][c])
                cm = CHAIR_RE.match(ctext)
                chair = (cm.group(1) if cm else ctext).strip(" ,")
            if chair.upper() == "TBA":
                chair = ""
            sess = prog.new_session(title or "TBA", "blue", location=room,
                                    presider=chair)
            block_sessions[c] = sess
        for i, r in enumerate(block_rows):
            nxt = block_rows[i + 1]["time"] if i + 1 < len(block_rows) else None
            for c, cell_words in sorted(r["cells"].items()):
                cell = parse_cell(cell_words)
                if not cell:
                    continue
                sess = block_sessions[c]
                start = iso(day, parse_time(r["time"])) if day else None
                if start:
                    end = (iso(day, parse_time(nxt)) if nxt
                           else add_minutes(start, PARALLEL_MINUTES))
                else:
                    end = None
                prog.add_talk(sess, cell, "indigo", start, end)
        for sess in block_sessions.values():
            prog.finish_session_times(sess)
            if not sess["talks"]:
                prog.sessions[:] = [s for s in prog.sessions if s is not sess]
        block_rows = []
        block_sessions = {}

    for ln in lines:
        txt = line_text(ln)
        if not txt:
            continue
        first = ln[0]
        is_time_led = TIME_RE.match(first.text) and first.x0 < 58
        if VERSION_RE.match(txt) and first.x0 > page.width * 0.6:
            continue
        if DAY_HEADER_RE.match(txt) and all(w.size >= 11 for w in ln):
            cur_row = None
            continue

        if is_time_led:
            time_text = first.text
            body = ln[1:]
            body_txt = render_words(body)
            if BREAK_RE.match(body_txt):
                if mode in ("parallel", "header"):
                    flush_parallel_block()
                    header = None
                mode = None
                rows.append({"time": time_text, "kind": "break",
                             "title": "Break"})
                cur_row = None
                continue
            if mode == "plenary" and plenary_sess is not None:
                cur_row = {"time": time_text, "kind": "plenary",
                           "words": list(body), "sess": plenary_sess}
                rows.append(cur_row)
                continue
            if mode in ("header", "parallel"):
                mode = "parallel"
                cells: dict[int, list[W]] = {}
                for w in body:
                    cells.setdefault(col_of(w.x0, edges), []).append(w)
                cur_row = {"time": time_text, "kind": "parallel",
                           "cells": cells}
                block_rows.append(cur_row)
                rows.append(cur_row)
                continue
            # Standalone event line.
            cur_row = {"time": time_text, "kind": "event",
                       "words": list(body)}
            rows.append(cur_row)
            continue

        # ---- non-time-led lines -------------------------------------------
        pm = PLENARY_HEADER_RE.search(txt)
        if pm and any(w.role == "italic" for w in ln):
            if mode in ("parallel", "header"):
                flush_parallel_block()
                header = None
            room = (pm.group(1) or "").strip()
            chair_txt = pm.group(2) or ""
            cm = CHAIR_RE.match(chair_txt.strip())
            chair = (cm.group(1) if cm else chair_txt).strip(" ,")
            if chair.upper() == "TBA":
                chair = ""
            prog.n_plenary += 1
            plenary_sess = prog.new_session(
                "Plenary Session", "orange", code=f"PL{prog.n_plenary}",
                location=room, presider=chair)
            mode = "plenary"
            cur_row = None
            continue

        roles = {w.role for w in ln}
        all_italic = roles == {"italic"}
        # Cell text is set flush against its column's left margin; a session
        # title is centred, so its first word sits clear of that margin.
        firsts: dict[int, W] = {}
        for w in ln:
            c = col_of(w.x0, edges)
            if c not in firsts or w.x0 < firsts[c].x0:
                firsts[c] = w
        centred = any(w.x0 > col_left.get(c, 0) + 6
                      for c, w in firsts.items())

        if mode == "plenary" and all_italic:
            # First line of a parallel-session header: the session titles.
            mode = "header"
            header = {"titles": {}, "rooms": {}, "chairs": {}}
            for w in ln:
                header["titles"].setdefault(col_of(w.x0, edges), []).append(w)
            cur_row = None
            continue
        if mode == "parallel" and all_italic and centred and cur_row is not None:
            # A new header directly after a block (no plenary in between).
            flush_parallel_block()
            mode = "header"
            header = {"titles": {}, "rooms": {}, "chairs": {}}
            for w in ln:
                header["titles"].setdefault(col_of(w.x0, edges), []).append(w)
            cur_row = None
            continue
        if mode == "header" and header is not None:
            for w in ln:
                c = col_of(w.x0, edges)
                if w.role == "italic" and not header["rooms"]:
                    header["titles"].setdefault(c, []).append(w)
                elif w.role == "sans":
                    header["rooms"].setdefault(c, []).append(w)
                elif w.role in ("regular", "bold"):
                    # "+" glyphs of a room name come from a math font.
                    if header["rooms"].get(c) and not header["chairs"].get(c) \
                            and w.text in "+&" :
                        header["rooms"][c].append(w)
                    else:
                        header["chairs"].setdefault(c, []).append(w)
                else:
                    header["titles"].setdefault(c, []).append(w)
            continue
        if mode == "parallel" and cur_row is not None:
            for w in ln:
                cur_row["cells"].setdefault(col_of(w.x0, edges), []).append(w)
            continue
        if mode == "plenary" and cur_row is not None and cur_row["kind"] == "plenary":
            cur_row["words"].extend(ln)
            continue
        if cur_row is not None and cur_row["kind"] == "event":
            cur_row["words"].extend(ln)
            continue
        log(f"[warn] page {page_no}: unplaced line: {txt[:70]!r}")

    if mode in ("parallel", "header"):
        flush_parallel_block()

    # Now realise the plenary rows and standalone events, in page order, with
    # end times taken from the next time-led row.
    times = [r["time"] for r in rows]
    for i, r in enumerate(rows):
        nxt = times[i + 1] if i + 1 < len(rows) else None
        if r["kind"] == "parallel":
            continue
        row_day = day
        if r["kind"] in ("event", "plenary"):
            txt = render_words(r["words"])
        else:
            txt = r["title"]
        em = EXPLICIT_DAY_RE.match(txt)
        if em and prog.year:
            month = parse_month(em.group(2))
            if month:
                row_day = date(prog.year, month, int(em.group(3)))
                txt = txt[em.end():]
        start = iso(row_day, parse_time(r["time"])) if row_day else None
        if r["kind"] == "plenary":
            cell = parse_cell(r["words"])
            if not cell:
                continue
            end = None
            if start:
                end = add_minutes(start, PLENARY_MINUTES)
                if nxt and row_day == day:
                    end = min(end, iso(row_day, parse_time(nxt)))
            prog.add_talk(r["sess"], cell, "orange", start, end)
            continue
        if r["kind"] == "break":
            end = iso(row_day, parse_time(nxt)) if (nxt and row_day) else None
            # A break only takes up room in the schedule, so it starts off
            # hidden in the app.
            prog.new_session("Break", "rose", start_ts=start, end_ts=end,
                             hidden=True)
            continue
        # Standalone event: "<label> [<room>]" / "<label> — <room>" /
        # "<label> at <room>".
        label, room = txt, ""
        bm = BRACKET_ROOM_RE.search(label)
        if bm:
            room = bm.group(1)
            label = (label[:bm.start()] + label[bm.end():]).strip()
        elif re.search(r"\s+[—–]\s+", label):
            label, room = re.split(r"\s+[—–]\s+", label, maxsplit=1)
        elif re.search(r"\bat\b", label):
            head, _, tail = label.rpartition(" at ")
            if head and tail and tail[:1].isupper():
                label, room = head, tail
        label = norm_space(label).strip(" ,.")
        room = norm_space(room or "").strip(" ,.")
        end = None
        if nxt and row_day == day and start:
            end = iso(row_day, parse_time(nxt))
        is_poster = bool(re.search(r"\bposter", label, re.IGNORECASE))
        sess = prog.new_session(label, "teal" if is_poster else "rose",
                                start_ts=start, end_ts=end, location=room)
        if is_poster and prog.poster_session is None:
            prog.poster_session = sess

    for s in prog.sessions:
        if s["color"] == "orange":
            prog.finish_session_times(s)
    return day


def parse_poster_page(page, prog: Program, page_no: int) -> None:
    words = page_words(page)
    mid = float(page.width) / 2
    sess = prog.poster_session
    if sess is None:
        sess = prog.new_session("Poster Session", "teal")
        prog.poster_session = sess
    n = 0
    for side in (0, 1):
        col = [w for w in words
               if (w.x0 < mid) == (side == 0)
               and not POSTER_LIST_RE.match(w.text)
               and not (w.size >= 11)]
        lines = cluster_lines(col)
        entries: list[list[list[W]]] = []
        for ln in lines:
            if line_text(ln) and VERSION_RE.match(line_text(ln)):
                continue
            if ln[0].role == "bold":
                entries.append([ln])
            elif entries:
                entries[-1].append(ln)
        for ent in entries:
            flat = [w for ln in ent for w in ln]
            cell = parse_cell(flat)
            if not cell:
                continue
            prog.add_talk(sess, cell, "teal", sess.get("start_ts"),
                          sess.get("end_ts"))
            n += 1
    log(f"[posters] page {page_no}: {n} posters -> {sess['title']!r}")


def derive_conference_name() -> str:
    """Read the Program page's heading ("<ACRONYM>-<YEAR> Program") from the
    downloader's page JSON when present; else fall back to the constant."""
    if PAGE_JSON.exists():
        try:
            txt = PAGE_JSON.read_text(encoding="utf-8", errors="replace")
            m = re.search(r">\s*([A-Z]{2,8})-(\d{4})\s+Program\s*<", txt)
            if m:
                return f"{m.group(1)} {m.group(2)}"
        except OSError:
            pass
    return CONFERENCE_NAME


# =============================================================================
# Main.
# =============================================================================
def main() -> None:
    log("=" * 72)
    log("[config] PROCESSOR starting up.")
    log(f"[config]   program : {PROGRAM_PDF}")
    log(f"[config]   output  : {OUTPUT_JSON}")
    log("=" * 72)

    _bootstrap_pdfplumber()
    import pdfplumber

    if not PROGRAM_PDF.exists():
        log(f"[fatal] Input not found: {PROGRAM_PDF}")
        log("[fatal] Run the downloader first (fetch_program.py).")
        sys.exit(1)

    prog = Program()
    with pdfplumber.open(str(PROGRAM_PDF)) as doc:
        harvest_vocabulary(doc.pages)
        log(f"[vocab] {len(DOC_WORDS)} words, {len(DOC_HYPHENATED)} "
            f"hyphenated compounds seen intact")
        # Pre-scan for the conference year so explicitly dated rows that
        # precede the first day header can be dated too.
        for page in doc.pages:
            txt = page.extract_text() or ""
            m = DAY_HEADER_RE.search(txt)
            if m:
                prog.year = int(m.group(4))
                break
        day: date | None = None
        for i, page in enumerate(doc.pages, 1):
            head = (page.extract_text() or "").lstrip()[:200]
            if POSTER_LIST_RE.match(head):
                parse_poster_page(page, prog, i)
                continue
            day = parse_schedule_page(page, prog, day, i)
            log(f"[page {i}] {day}: {len(prog.sessions)} sessions, "
                f"{len(prog.talks)} talks so far")

    # Posters inherit the poster session's times if it was dated after them.
    if prog.poster_session:
        ps = prog.poster_session
        for t in ps["talks"]:
            t["start_ts"] = ps.get("start_ts")
            t["end_ts"] = ps.get("end_ts")

    # Drop scratch/None fields the schema treats as optional.
    for item in prog.sessions + prog.talks:
        for k in [k for k, v in item.items() if v is None]:
            del item[k]

    data = {
        "conference_name": derive_conference_name(),
        "timezone": CONFERENCE_TIMEZONE,
        "sessions": prog.sessions,
        "session_types": SESSION_TYPES,
        "talk_types": TALK_TYPES,
        # Keep the program's "to be announced" placeholder in its usual
        # all-caps form through the builder's ALL-CAPS title recasing, and
        # give a molecule's formula its casing.
        "acronyms": {"TBA": "TBA", "KXE": "KXe"},
    }
    if CURATOR and CURATOR.get("name"):
        cur = {"name": CURATOR["name"]}
        if CURATOR.get("affiliation"):
            cur["affiliation"] = CURATOR["affiliation"]
        if CURATOR.get("link"):
            cur["link"] = CURATOR["link"]
        data["curator"] = cur
    if prog.aff_pool:
        data["affiliation_sources"] = sorted(prog.aff_pool)
    if VENUE_MAPS:
        data["maps"] = VENUE_MAPS

    OUTPUT_JSON.write_text(
        json.dumps(data, indent=2, ensure_ascii=False),
        encoding="utf-8")
    by_color: dict[str, int] = {}
    for s in prog.sessions:
        by_color[s["color"]] = by_color.get(s["color"], 0) + 1
    tcount: dict[str, int] = {}
    for t in prog.talks:
        tcount[t["color"]] = tcount.get(t["color"], 0) + 1
    log(f"[done] {len(prog.sessions)} sessions {by_color}; "
        f"{len(prog.talks)} talks {tcount}; "
        f"{len(prog.aff_pool)} affiliations -> {OUTPUT_JSON}")


if __name__ == "__main__":
    main()
