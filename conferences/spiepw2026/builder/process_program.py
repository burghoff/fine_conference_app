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

"""process_program.py — PARSE ONLY (no network).

Reads the single "Technical Program" PDF for the conference from data/ and
emits conference_data.json (the source-agnostic schema in
scripts/docs/CONFERENCE_JSON.md) for the shared builder.

SOURCE FORMAT
-------------
The PDF lays out, per sub-conference (a 5-digit conference number), a header
block followed by a sequence of sessions and talks. Every line type is
recognizable by SHAPE, never by its content. The schematic below uses entirely
INVENTED placeholders — no real program titles, names, or affiliations appear
in this source file (see scripts/AGENTS.md: program content is copyrighted and
must stay in data/, not in tracked code, even in comments):

  CONFERENCE NNNNN                         <- new sub-conference (all caps, alone)
  <Conference Title> YYYY                  <- sub-conference title (1+ lines)
  D - D Month YYYY | <Room N (Venue, Level)>  <- sub-conference dates + room
  Conference Chair(s): <Name>, <Aff> (<Country>); ...
  Program Committee: <Name>, <Aff> (<Country>); ...
  <Weekday> D Month YYYY                   <- day separator
  SESSION N: <SESSION TITLE>               <- session title (UPPERCASE, 1+ lines)
  D Month YYYY • H:MM AM - H:MM AM | <Room N (Venue, Level)>
  Session Chair(s): <Name>, <Aff> (<Country>); ...
  NNNNN-N • H:MM AM - H:MM AM              <- talk: paper number + time span
  <Talk Title> (Invited Paper)             <- talk title (1+ lines, opt. marker)
  Author(s): <Name>, <Aff> (<Country>); <Name>, <Aff> (<Country>)

Poster sessions use a "POSTERS-<DAY>", "POSTER SESSION" or "<SYMPOSIUM> POSTER
SESSION - <DAY>" header instead of "SESSION N:". Plenary /
hot-topics sessions use special UPPERCASE headers (e.g. "<SYMPOSIUM> HOT TOPICS",
"<SYMPOSIUM> PLENARY"). Coffee/Lunch breaks appear as inline non-talk lines and
are skipped. A talk line that ends "(CANCELLED)" is a withdrawn talk and is
left out with its title and authors. An "ON-DEMAND POSTERS" block, whether or
not it carries a date line of its own (room "On-Demand Only"), is online-only
and is left out as well. A header "GO TO ROOM N FOR THE <SESSION>" is a notice
that a sub-conference joins a session printed elsewhere, not a session. The running page header "Conference NNNNN" (title case) and the
footer "N of M <Symposium> Generated: ..." are stripped; the footer is also how
each sub-conference's symposium is identified.

Plenary and hot-topics SESSIONS are reprinted inside many sub-conference sections
(a hot-topics talk whose number belongs to one sub-conference is reprinted under
others), so talks are de-duplicated globally by paper number and sessions by
(title, start, location); session membership is unioned across reprints.

TYPE TAXONOMY (see scripts/AGENTS.md)
-------------------------------------
Sessions -> Technical (blue) | Plenary (orange) | Poster (teal) | Event (rose).
Talks    -> Invited (indigo) | Contributed (sky) | Plenary (orange) |
            Poster (teal) | Tutorial (fuchsia).
"(Invited Paper)" -> Invited; "(Plenary/Keynote Presentation)" -> Plenary;
"(Tutorial Presentation)" -> Tutorial; poster-session talks -> Poster; else
Contributed.

No content (titles, names, affiliations) is hardcoded here; everything is read
from the PDF at runtime. The only embedded strings are FORMAT descriptors
(regex shapes, the conference display name, generic type labels).
The one thing not read from data/ is VENUE_MAPS, the curator's mapping of the
venue, which carries the venue's own names for its buildings, floors and
rooms.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
DATA_DIR = SCRIPT_DIR.parent / "data"
INPUT_PDF = DATA_DIR / "PW26-Technical-Program.pdf"
OUTPUT_JSON = SCRIPT_DIR / "conference_data.json"

# The single obvious top-level constant the curator may want to review/edit.
CONFERENCE_NAME = "Photonics West 2026"
# The time zone the program's times are in: the one the conference is held
# in. It goes out as "timezone", and tells the app what "now" is on a device
# whose clock is set to another zone.
CONFERENCE_TIMEZONE = "America/Los_Angeles"

# Acronyms in the program's ALL-CAPS session titles that its normally-cased
# text never spells out, so the builder cannot learn how they are written and
# would Capitalize them like ordinary words. UPPERCASE -> as written.
TITLE_ACRONYMS = {
    "LASE": "LASE", "OPTO": "OPTO", "BIOS": "BiOS", "LAMOM": "LAMOM",
    "NTE": "NTE", "MR": "MR", "LDS": "LDs", "FLC": "FLC", "SIM": "SIM",
    "PV": "PV", "TMDCS": "TMDCs", "BSC": "BSC", "VIS": "VIS",
}

# Optional curator credit shown at the bottom of the app's About section.
# Set to a {"name", "affiliation"?, "link"?} dict to show one; None omits it.
CURATOR = None

# The venue map: the curator's mapping of the venue (scripts/docs/VENUE_MAPS.md),
# written out unchanged as "maps". A floor names a plan and gives a point
# ("at") for each area the plan draws, and the builder takes the outline from
# the plan; its coordinates are points of that page. Every floor is turned the
# way its building's street-level plan is drawn; for the first building that
# puts Howard Street at the top.
#
# References:
#   https://moscone.com/floorplans/moscone-north-south-lobby-level-floor-plan
#   https://moscone.com/floorplans/moscone-south-upper-mezzanine-level-floor-plan
#   https://moscone.com/floorplans/moscone-south-level-2-floor-plan
#   https://moscone.com/floorplans/moscone-south-level-3-floor-plan
#   https://moscone.com/floorplans/moscone-west-level-2-floor-plan
#   https://moscone.com/floorplans/moscone-west-level-3-floor-plan
#   the venue diagrams at the front of the program book in data/
#
# Judgements a reviser should know about:
#   - The first building's lobby and upper mezzanine share one page, drawn at
#     a slant. "straighten" gives three corners of the upper mezzanine's block
#     of ten rooms as that page draws it, and the block's true size; the
#     same entry squares the lobby, which is drawn to the same slant.
#   - An area keeps an outline of its own ("points") where the plan does not
#     draw it, draws it joined to its neighbours, or draws less of it than
#     there is: the elevator cars, the halls around the ballroom, and some
#     restrooms, stairs and escalators.
#   - A "close" line stands for a wall the plan leaves out: across the mouth
#     of a bridge, where a label interrupts a dividing wall, across the
#     ways into the service core at the east end of the first building's two
#     upper levels, which is not hallway, across the gap a label leaves in
#     the wall of the second building's elevator core, and across the end of
#     the service strip along the north wall of its third level. The
#     "ignore" points are on captions and their leader lines, and on the
#     stands and seating drawn on the second building's second level.
#   - A pair of escalators drawn as one hatched box is one area. Each of the
#     two blocks in the middle of the lobby, escalators with stairs beside
#     them, is one area as well.
#   - In the second building the core north of the lobby holds both the
#     passenger elevators, at its north-east corner, and restrooms. The plan
#     in data/ draws it as one box, so both are mapped by hand from the
#     venue's own plan, as are the restrooms at the building's south-west
#     corner, which the plan stops short of. The cars in the core to the
#     south are freight elevators and are not mapped. That building's two
#     floors take the same outlines for the core, the stairs, the escalators
#     and those restrooms, one above the other.
#   - The second building's rooms are mapped as the plan in data/ draws them
#     for this conference: the plenary stage is one room, and so is each of
#     the two rooms in use on the second level.
#   - The lobby-level room blocks and the upper mezzanine's ballroom are
#     mapped as the venue's movable walls divide them. In the ballroom those
#     walls leave a corridor down the middle, wider at its two ends, where
#     the rooms are narrower.
#   - The halls around the ballroom are the ways the venue keeps clear: one
#     along each side, one across its far end, and a passage from the foyer
#     past the restrooms. The passage has a few steps, which are not mapped.
#   - Each elevator bank has four cars. The two on its south side are the
#     passenger cars and are the ones mapped; the two to the north are for
#     staff.
#   - The passenger cars open on their south side into a small lobby of
#     their own, which is the way from the cars to the hall: through doors
#     in its side on the upper floors, and straight onto the main floor at
#     the lobby level. The plan in data/ draws that lobby walled
#     off, or not at all, on some floors; it is mapped there as hall, with
#     an outline of its own, so that no bank stands apart from the hall.
#   - The floors' plans draw the cars of a bank at slightly different sizes.
#     Each car has one outline here, the middle of those, on every floor.
#   - The "align" points are the middles of those two banks, which run through
#     all four floors of the first building. The second building's two floors
#     are lined up by its elevators and its escalators.
#   - The lower mezzanine holds no room of this program and is not mapped.
#     The stairs down to it at the lobby's west end are, without an arrow.
#   - A restroom is signed where the plan's symbols or the fixtures drawn in
#     it say whose it is, and left unsigned otherwise.
#   - The numbered rooms the program does not use are mapped, marked
#     "always", where they stand next to ones it does.
#   - The plan in data/ does not draw the poster hall. Its outline is the
#     curator's, of roughly the floor it took up, in the middle of the second
#     building's second level.
#   - The hotel room that the program uses for two events is not mapped.
#   - An arrow ("to") is given to the stairs and escalators that join two
#     floors of the map, pointing the way a person travels on them. At the
#     first building's east end each row of escalators meets two floors on
#     the second level, and its arrow is for the one a person can board for
#     there, one row down to the lobby and the other up to the third level.
#     The arrows at that end all point east, on every floor, so that they
#     read alike from one floor to the next. At the west end the escalators to
#     the third level start beyond the foot of those from the mezzanine. The
#     stairs beside a marked escalator have no arrow, nor do the escalators
#     to the exhibit level, nor those of the second building, whose plan
#     does not say which way each runs.
VENUE_MAPS = [
    {"building": "Moscone South", "floor": "Lobby Level",
     "floor_short": ["Lobby"],
     "plan": {"file": "PW26-Technical-Program.pdf", "page": 5, "lines": True},
     "straighten": {"corners": [[346.9, 259.9], [421.9, 233.6],
                                [496.5, 355.5]],
                    "size": [173.4, 247.7]},
     "align": {"west elevators": [194.1, 567],
               "east elevators": [391.6, 509.6]},
     "areas": [
        {"kind": "hall", "at": [275.7, 522]},
        {"kind": "hall",
         "points": [[192.9, 573.5], [201.4, 570.6], [205.3, 577.2],
                    [196.9, 580]]},
        {"kind": "hall",
         "points": [[390, 515.8], [398.9, 512.7], [403.8, 520.5],
                    [391.7, 524.7], [389.9, 521.6], [392.7, 520.8]]},
        {"kind": "room", "name": "101", "at": [240.7, 563.2]},
        {"kind": "room", "name": "102", "at": [256.8, 557.6]},
        {"kind": "room", "name": "103", "at": [272, 552.2]},
        {"kind": "room", "name": "104", "at": [339, 528.7]},
        {"kind": "room", "name": "105", "at": [356, 522.8]},
        {"kind": "escalator", "at": [289.4, 547]},
        {"kind": "escalator", "at": [317.9, 537]},
        {"kind": "escalator", "at": [229.7, 568.4],
         "to": {"Upper Mezzanine": [245.2, 591.2]}},
        {"kind": "escalator", "at": [366.8, 519.5],
         "to": {"Upper Mezzanine": [382.7, 543]}},
        {"kind": "escalator", "to": {"Level 2": [399.3, 468.2]},
         "points": [[369.6, 474.9], [388.9, 468.1], [390.7, 471.2],
                    [371.4, 477.9]]},
        {"kind": "escalator", "to": {"Level 2": [399.3, 468.2]},
         "points": [[371.4, 477.9], [390.7, 471.2], [392.5, 474.1],
                    [373.2, 480.9]]},
        {"kind": "stairs", "at": [376.9, 513.2]},
        {"kind": "elevator",
         "points": [[190.5, 569.6], [194.7, 568.1], [197.1, 572.1],
                    [192.9, 573.5]]},
        {"kind": "elevator",
         "points": [[194.7, 568.1], [199, 566.6], [201.4, 570.6],
                    [197.1, 572.1]]},
        {"kind": "elevator",
         "points": [[387.8, 512.1], [392.1, 510.5], [394.4, 514.3],
                    [390, 515.8]]},
        {"kind": "elevator",
         "points": [[392.1, 510.5], [396.6, 509], [398.9, 512.7],
                    [394.4, 514.3]]},
        {"kind": "restroom", "who": "women",
         "points": [[212, 596.4], [227.1, 591.1], [235, 604.1], [220, 609.4]]},
        {"kind": "restroom", "who": "men",
         "points": [[227.1, 591.1], [240.1, 586.6], [248, 599.5],
                    [235, 604.1]]},
        {"kind": "restroom", "who": "men",
         "points": [[344.2, 550.1], [350.1, 548], [358, 561], [352.1, 563]]},
        {"kind": "restroom", "who": "women", "at": [358.2, 553]},
        {"kind": "entrance", "at": [205.7, 526.1]},
        {"kind": "entrance", "at": [242, 513.4]},
        {"kind": "entrance", "at": [280.7, 499.8]},
        {"kind": "entrance", "at": [319.3, 486.3]},
        {"kind": "entrance", "at": [306.1, 580]},
        {"kind": "entrance", "at": [343.5, 566.8]},
        {"kind": "entrance", "at": [383.4, 552.8]},
        {"kind": "stairs", "at": [197.6, 589.6]},
    ]},
    {"building": "Moscone South", "floor": "Upper Mezzanine",
     "floor_short": ["Upper Mezz."],
     "plan": {"file": "PW26-Technical-Program.pdf",
              "page": 5,
              "lines": True,
              "ignore": [[425.3, 230], [410, 283], [442.8, 275], [500, 268.8],
                         [500, 311.6], [475.1, 330]]},
     "straighten": {"corners": [[346.9, 259.9], [421.9, 233.6],
                                [496.5, 355.5]],
                    "size": [173.4, 247.7]},
     "align": {"west elevators": [193.1, 220.9],
               "east elevators": [396.1, 161.4]},
     "areas": [
        {"kind": "hall",
         "points": [[187.8, 200], [198.9, 196.1], [221.1, 232.4],
                    [236.1, 227.1], [239.5, 232.6], [292.2, 214.1],
                    [286.7, 205.1], [327, 191], [332.5, 200], [372.9, 185.8],
                    [370.1, 181.2], [386.8, 175.3], [389.6, 180],
                    [398.3, 176.9], [393, 168.3], [401.8, 165.2],
                    [412.4, 182.5], [363.8, 199.6], [379.2, 224.8],
                    [381.8, 223.9], [394, 243.9], [369.2, 252.6],
                    [357, 232.6], [364.7, 229.9], [349.3, 204.6],
                    [218.7, 250.4]]},
        {"kind": "hall",
         "points": [[374.3, 250.8], [395.1, 243.5], [409.9, 267.7],
                    [403.8, 269.8], [448.6, 342.9], [454.6, 340.8],
                    [469.4, 364.9], [448.6, 372.2], [433.9, 348.1],
                    [439.9, 346], [395.1, 272.8], [389.1, 274.9]]},
        {"kind": "hall",
         "points": [[346.9, 275.8], [354.9, 272.9], [421.4, 381.7],
                    [413.4, 384.5]]},
        {"kind": "hall",
         "points": [[413.4, 384.5], [503.6, 352.9], [507.6, 359.5],
                    [417.4, 391.1]]},
        {"kind": "hall",
         "points": [[395.3, 188.5], [398.8, 187.3], [414.7, 213.3],
                    [417.5, 212.3], [503.6, 352.9], [496.5, 355.4],
                    [421.5, 232.9], [422.3, 232.7]]},
        {"kind": "hall",
         "points": [[388.6, 235], [406.8, 228.6], [409.6, 233.3],
                    [420.4, 229.5], [422.3, 232.7], [408.5, 237.5],
                    [405.7, 232.9], [390.6, 238.2]]},
        {"kind": "hall",
         "points": [[191.8, 227.4], [200.5, 224.4], [201.5, 224.7],
                    [203, 224.2], [204.8, 227.2], [203.3, 227.7],
                    [204.7, 230], [195.3, 233.2]]},
        {"kind": "room", "name": "151", "at": [368.1, 267.6]},
        {"kind": "room", "name": "152", "at": [416, 250.8]},
        {"kind": "room", "name": "153", "at": [386, 290.8]},
        {"kind": "room", "name": "154", "at": [427.8, 276.1]},
        {"kind": "room", "name": "155", "at": [400.9, 315.3]},
        {"kind": "room", "name": "156", "at": [442.8, 300.6]},
        {"kind": "room", "name": "157", "at": [415.9, 339.7]},
        {"kind": "room", "name": "158", "at": [457.7, 325]},
        {"kind": "room", "name": "159", "at": [427.7, 364.9]},
        {"kind": "room", "name": "160", "at": [486, 348]},
        {"kind": "restroom",
         "points": [[383, 225], [411.4, 215], [420.3, 229.5], [409.6, 233.3],
                    [406.8, 228.6], [389, 234.8]]},
        {"kind": "escalator", "to": {"Lobby Level": [225.4, 214.2]},
         "points": [[228.6, 223.4], [230.5, 222.7], [233.7, 227.9],
                    [231.8, 228.6]]},
        {"kind": "escalator", "to": {"Lobby Level": [225.4, 214.2]},
         "points": [[230.5, 222.7], [232.5, 222], [235.7, 227.2],
                    [233.7, 227.9]]},
        {"kind": "escalator", "to": {"Lobby Level": [364, 165.6]},
         "points": [[366.3, 173.7], [368.5, 173], [372.9, 180.2],
                    [370.8, 181]]},
        {"kind": "escalator", "to": {"Lobby Level": [364, 165.6]},
         "points": [[368.5, 173], [370.5, 172.2], [375, 179.5],
                    [372.9, 180.2]]},
        {"kind": "escalator", "to": {"Level 2": [200.8, 205]},
         "points": [[203, 212.8], [205.2, 212.1], [209.8, 219.7],
                    [207.7, 220.4]]},
        {"kind": "escalator", "to": {"Level 2": [200.8, 205]},
         "points": [[205.2, 212.1], [207.3, 211.3], [212, 218.9],
                    [209.8, 219.7]]},
        {"kind": "stairs",
         "points": [[210.7, 211.1], [212.8, 210.4], [225.4, 230.9],
                    [223.3, 231.6]]},
        {"kind": "stairs",
         "points": [[371, 161.3], [375.2, 159.8], [385.1, 175.9],
                    [380.8, 177.4]]},
        {"kind": "elevator",
         "points": [[189.3, 223.3], [193.6, 221.9], [196, 225.9],
                    [191.8, 227.4]]},
        {"kind": "elevator",
         "points": [[193.6, 221.9], [198, 220.3], [200.5, 224.4],
                    [196, 225.9]]},
        {"kind": "elevator",
         "points": [[392.4, 164.2], [396.8, 162.6], [399.1, 166.5],
                    [394.7, 168]]},
        {"kind": "elevator",
         "points": [[396.8, 162.6], [401.4, 161], [403.8, 164.9],
                    [399.1, 166.5]]},
    ]},
    {"building": "Moscone South", "floor": "Level 2",
     "floor_short": ["L2"],
     "plan": {"file": "PW26-Technical-Program.pdf",
              "page": 6,
              "lines": True,
              "close": [[[252.5, 146.5], [278.5, 146.5]],
                        [[184.8, 216], [367, 216]],
                        [[430.9, 282.5], [458.3, 282.5]],
                        [[516.3, 201.4], [523.2, 201.4]],
                        [[490.4, 250.4], [490.4, 264.3]]]},
     "align": {"west elevators": [95.9, 225.1],
               "east elevators": [472.4, 241.7]},
     "areas": [
        {"kind": "hall", "at": [462.2, 182.2]},
        {"kind": "hall",
         "points": [[458.3, 250], [490.4, 250], [490.4, 264.3],
                    [458.3, 264.3]]},
        {"kind": "hall",
         "points": [[85.9, 233.7], [104.5, 233.7], [104.5, 235.7],
                    [108.5, 235.7], [108.5, 241], [104.5, 241],
                    [104.5, 243.1], [85.9, 243.1]]},
        {"kind": "room", "name": "201", "at": [154.3, 192.1]},
        {"kind": "room", "name": "202", "at": [188.4, 192.1]},
        {"kind": "room", "name": "203", "at": [226.6, 192.1]},
        {"kind": "room", "name": "204", "at": [264.8, 192.1]},
        {"kind": "room", "name": "205", "at": [302.7, 192.1]},
        {"kind": "room", "name": "206", "at": [340.5, 192.1]},
        {"kind": "room", "name": "207", "at": [378.3, 192.1]},
        {"kind": "room", "name": "208", "at": [423.1, 192.1]},
        {"kind": "room", "name": "210", "at": [188.4, 240.5]},
        {"kind": "room", "name": "211", "at": [226.6, 240.5]},
        {"kind": "room", "name": "212", "at": [264.8, 240.5]},
        {"kind": "room", "name": "213", "at": [302.7, 240.5]},
        {"kind": "room", "name": "214", "at": [340.5, 240.5]},
        {"kind": "room", "name": "215", "at": [378.3, 240.5]},
        {"kind": "room", "name": "209", "always": True, "at": [154.3, 240.5]},
        {"kind": "room", "name": "216", "at": [423.1, 240.5]},
        {"kind": "escalator", "at": [122, 210.7],
         "to": {"Upper Mezzanine": [124.3, 245.2]}},
        {"kind": "escalator", "at": [122.2, 246.7],
         "to": {"Level 3": [124.3, 227.5]}},
        {"kind": "escalator", "to": {"Lobby Level": [518.3, 175]},
         "points": [[464.4, 170.5], [509.4, 170.5], [509.4, 174.9],
                    [464.4, 174.9]]},
        {"kind": "escalator", "to": {"Lobby Level": [518.3, 175]},
         "points": [[464.4, 174.9], [509.4, 174.9], [509.4, 179.3],
                    [464.4, 179.3]]},
        {"kind": "escalator", "to": {"Level 3": [518.3, 185.6]},
         "points": [[464.4, 181.3], [509.4, 181.3], [509.4, 185.7],
                    [464.4, 185.7]]},
        {"kind": "escalator", "to": {"Level 3": [518.3, 185.6]},
         "points": [[464.4, 185.7], [509.4, 185.7], [509.4, 190.1],
                    [464.4, 190.1]]},
        {"kind": "elevator",
         "points": [[87.6, 226.9], [95.7, 226.9], [95.7, 233.7],
                    [87.6, 233.7]]},
        {"kind": "elevator",
         "points": [[95.7, 226.9], [104.3, 226.9], [104.3, 233.7],
                    [95.7, 233.7]]},
        {"kind": "elevator",
         "points": [[463.7, 243.5], [472.2, 243.5], [472.2, 250],
                    [463.7, 250]]},
        {"kind": "elevator",
         "points": [[472.2, 243.5], [481.1, 243.5], [481.1, 250],
                    [472.2, 250]]},
        {"kind": "restroom", "who": "women", "at": [82, 174]},
        {"kind": "restroom", "who": "men", "at": [82, 191]},
        {"kind": "restroom", "who": "men", "at": [485, 226]},
        {"kind": "restroom", "who": "women", "at": [505, 209]},
        {"kind": "restroom", "at": [219, 286]},
        {"kind": "restroom", "at": [300, 286]},
    ]},
    {"building": "Moscone South", "floor": "Level 3",
     "floor_short": ["L3"],
     "plan": {"file": "PW26-Technical-Program.pdf",
              "page": 6,
              "lines": True,
              "close": [[[430.2, 511.9], [458.3, 511.9]],
                        [[516.6, 434.6], [524.3, 434.6]],
                        [[490.4, 483.4], [490.4, 496.7]]]},
     "align": {"west elevators": [95.4, 459],
               "east elevators": [472.3, 476.3]},
     "areas": [
        {"kind": "hall", "at": [300, 400]},
        {"kind": "room", "name": "301", "at": [154, 443.6]},
        {"kind": "room", "name": "302", "at": [188.1, 443.6]},
        {"kind": "room", "name": "303", "at": [226, 443.6]},
        {"kind": "room", "name": "304", "at": [270, 443.6]},
        {"kind": "room", "name": "305", "at": [339.1, 427.1]},
        {"kind": "room", "name": "306", "at": [365.1, 435.9]},
        {"kind": "room", "name": "307", "at": [390.4, 435.9]},
        {"kind": "room", "name": "308", "at": [420.3, 435.9]},
        {"kind": "room", "name": "311", "at": [339.1, 486.6]},
        {"kind": "room", "name": "309", "always": True, "at": [339.1, 449.6]},
        {"kind": "room", "name": "310", "always": True, "at": [339.1, 467.2]},
        {"kind": "room", "name": "312", "at": [365.1, 477.8]},
        {"kind": "room", "name": "313", "at": [390.4, 477.8]},
        {"kind": "room", "name": "314", "at": [420.3, 477.8]},
        {"kind": "escalator", "at": [121.6, 449.2],
         "to": {"Level 2": [123.9, 481.4]}},
        {"kind": "escalator", "at": [487.6, 403.5],
         "to": {"Level 2": [517.3, 405.7]}},
        {"kind": "escalator", "at": [485.5, 416.7]},
        {"kind": "elevator",
         "points": [[87.1, 460.8], [95.2, 460.8], [95.2, 467.9],
                    [87.1, 467.9]]},
        {"kind": "elevator",
         "points": [[95.2, 460.8], [103.7, 460.8], [103.7, 467.9],
                    [95.2, 467.9]]},
        {"kind": "elevator",
         "points": [[463.6, 478.1], [472.1, 478.1], [472.1, 484.9],
                    [463.6, 484.9]]},
        {"kind": "elevator",
         "points": [[472.1, 478.1], [481, 478.1], [481, 484.9],
                    [472.1, 484.9]]},
        {"kind": "restroom", "at": [84, 400]},
        {"kind": "restroom", "at": [293, 425]},
        {"kind": "restroom", "who": "men",
         "points": [[482, 437.5], [494.4, 437.5], [494.4, 458.2],
                    [482, 458.2]]},
        {"kind": "restroom", "who": "women",
         "points": [[494.4, 437.5], [516.8, 437.5], [516.8, 450.9],
                    [494.4, 450.9]]},
    ]},
    {"building": "Moscone West", "floor": "Level 2",
     "floor_short": ["L2"],
     "plan": {"file": "PW26-Technical-Program.pdf",
              "page": 8,
              "lines": True,
              "close": [[[286.6, 299.6], [286.6, 319]]],
              "ignore": [[239.1, 385.1], [202.1, 383.4], [232.8, 316],
                         [170.3, 385.1], [275, 375.4], [275, 393.9],
                         [350, 357]]},
     "align": {"elevators": [283.4, 310.7],
               "escalators": [326.4, 390.5]},
     "areas": [
        {"kind": "hall", "at": [300, 345]},
        {"kind": "room", "name": "2010", "at": [104, 328]},
        {"kind": "room", "name": "2008", "at": [160, 328]},
        {"kind": "room", "name": "Poster Hall",
         "points": [[118, 345], [215, 345], [215, 431], [118, 431]]},
        {"kind": "escalator",
         "points": [[320.2, 369.7], [323, 369.7], [323, 411.3],
                    [320.2, 411.3]]},
        {"kind": "escalator",
         "points": [[323.5, 369.7], [326, 369.7], [326, 411.3],
                    [323.5, 411.3]]},
        {"kind": "escalator",
         "points": [[326.8, 369.7], [329.5, 369.7], [329.5, 411.3],
                    [326.8, 411.3]]},
        {"kind": "escalator",
         "points": [[330.1, 369.7], [332.5, 369.7], [332.5, 411.3],
                    [330.1, 411.3]]},
        {"kind": "stairs",
         "points": [[303.4, 284.3], [315.5, 284.3], [315.5, 301.6],
                    [303.4, 301.6]]},
        {"kind": "elevator",
         "points": [[280.8, 303.5], [286, 303.5], [286, 310.6],
                    [280.8, 310.6]]},
        {"kind": "elevator",
         "points": [[280.8, 310.6], [286, 310.6], [286, 317.8],
                    [280.8, 317.8]]},
        {"kind": "restroom",
         "points": [[263.3, 309.6], [280.8, 309.6], [280.8, 334.5],
                    [263.3, 334.5]]},
        {"kind": "restroom",
         "points": [[68.7, 406.7], [94.8, 406.7], [94.8, 431.3],
                    [68.7, 431.3]]},
    ]},
    {"building": "Moscone West", "floor": "Level 3",
     "floor_short": ["L3"],
     "plan": {"file": "PW26-Technical-Program.pdf",
              "page": 8,
              "lines": True,
              "close": [[[86.8, 73.3], [98.4, 73.3]],
                        [[286.6, 73], [286.6, 92.4]]],
              "ignore": [[343.8, 115.7]]},
     "align": {"elevators": [283.4, 84.1],
               "escalators": [326.4, 163.9]},
     "areas": [
        {"kind": "hall", "at": [300, 120]},
        {"kind": "room", "name": "Plenary Stage", "at": [152, 95]},
        {"kind": "room", "name": "3004", "at": [200.5, 80]},
        {"kind": "room", "name": "3002", "at": [225, 80]},
        {"kind": "room", "name": "3000", "at": [249, 80]},
        {"kind": "room", "name": "3003", "at": [225, 140]},
        {"kind": "room", "name": "3001", "at": [251, 140]},
        {"kind": "room", "name": "3024", "at": [128, 175]},
        {"kind": "room", "name": "3022", "at": [152, 175]},
        {"kind": "room", "name": "3020", "at": [176, 175]},
        {"kind": "room", "name": "3018", "at": [200.5, 175]},
        {"kind": "room", "name": "3016", "at": [225, 175]},
        {"kind": "room", "name": "3014", "at": [249, 175]},
        {"kind": "room", "name": "3012", "always": True, "at": [107, 85]},
        {"kind": "room", "name": "3005", "always": True, "at": [200.5, 140]},
        {"kind": "escalator",
         "points": [[320.2, 143.1], [323, 143.1], [323, 184.7],
                    [320.2, 184.7]]},
        {"kind": "escalator",
         "points": [[323.5, 143.1], [326, 143.1], [326, 184.7],
                    [323.5, 184.7]]},
        {"kind": "escalator",
         "points": [[326.8, 143.1], [329.5, 143.1], [329.5, 184.7],
                    [326.8, 184.7]]},
        {"kind": "escalator",
         "points": [[330.1, 143.1], [332.5, 143.1], [332.5, 184.7],
                    [330.1, 184.7]]},
        {"kind": "stairs",
         "points": [[303.4, 57.7], [315.5, 57.7], [315.5, 75],
                    [303.4, 75]]},
        {"kind": "elevator",
         "points": [[280.8, 76.9], [286, 76.9], [286, 84],
                    [280.8, 84]]},
        {"kind": "elevator",
         "points": [[280.8, 84], [286, 84], [286, 91.2],
                    [280.8, 91.2]]},
        {"kind": "restroom",
         "points": [[263.3, 83], [280.8, 83], [280.8, 107.9],
                    [263.3, 107.9]]},
        {"kind": "restroom",
         "points": [[68.7, 180.1], [94.8, 180.1], [94.8, 204.7],
                    [68.7, 204.7]]},
    ]},
]

# ---------------------------------------------------------------- color palette
# id == color token == Types-panel filter id. RGB per scripts/AGENTS.md.
COLOR_PALETTE = {
    "blue":    {"fg": "#2563eb", "bg_light": "#e8efff", "bg_dark": "#1a233d"},
    "orange":  {"fg": "#ea580c", "bg_light": "#ffedd5", "bg_dark": "#3b1d0a"},
    "teal":    {"fg": "#0d9488", "bg_light": "#d6f3ef", "bg_dark": "#102b27"},
    "fuchsia": {"fg": "#c026d3", "bg_light": "#fae8ff", "bg_dark": "#3a0f3f"},
    "rose":    {"fg": "#e11d48", "bg_light": "#ffe1e8", "bg_dark": "#38161f"},
    "indigo":  {"fg": "#4f46e5", "bg_light": "#e6e4ff", "bg_dark": "#1d1a3d"},
    "sky":     {"fg": "#0284c7", "bg_light": "#e0f2fe", "bg_dark": "#0c2a3d"},
}
SESSION_TYPES = [
    {"id": "blue", "label": "Technical"},
    {"id": "orange", "label": "Plenary"},
    {"id": "teal", "label": "Poster"},
    {"id": "rose", "label": "Event"},
]
TALK_TYPES = [
    {"id": "indigo", "label": "Invited"},
    {"id": "sky", "label": "Contributed"},
    {"id": "orange", "label": "Plenary"},
    {"id": "teal", "label": "Poster"},
    {"id": "fuchsia", "label": "Tutorial"},
]


def _with_rgb(types: list[dict]) -> list[dict]:
    return [{**t, **COLOR_PALETTE.get(t["id"], {})} for t in types]


# ---------------------------------------------------------------- pdf bootstrap
def _bootstrap_pdfplumber() -> None:
    try:
        import pdfplumber  # noqa: F401
    except ImportError:
        print("[setup] Installing pdfplumber…")
        subprocess.check_call([sys.executable, "-m", "pip", "install",
                               "--quiet", "pdfplumber>=0.10"])


# ---------------------------------------------------------------- line shapes
MONTHS = {m: i for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July", "August",
     "September", "October", "November", "December"], start=1)}

NEW_CONF = re.compile(r"^CONFERENCE (\d{4,5})$")
RUN_HEADER = re.compile(r"^Conference (\d{4,5})$")
FOOTER = re.compile(
    r"\d+ of \d+ (BiOS|LASE|OPTO|Quantum West|AR \| VR \| MR) Generated")
PAGENUM = re.compile(r"^\d{1,3}$")

# conference-level date+room line, e.g. "25 - 26 January 2026 | Moscone South..."
CONF_DTR = re.compile(r"^\d{1,2}(?:\s*-\s*\d{1,2})? (\w+) 2026 \|\s*(.+)$")
# session-level date • time-time | room
SESSION_DTR = re.compile(
    r"^(\d{1,2}) (\w+) 2026 • (\d{1,2}:\d{2}\s*[AP]M)\s*-\s*"
    r"(\d{1,2}:\d{2}\s*[AP]M)\s*\|\s*(.+)$")
# a session header line that itself carries the date/time on the SAME line,
# e.g. "POSTERS-WEDNESDAY 29 January 2026 • 6:00 PM -8:00 PM | Moscone West..."
HEADER_WITH_DTR = re.compile(
    r"^(.*?)\s+(\d{1,2}) (\w+) 2026 • (\d{1,2}:\d{2}\s*[AP]M)\s*-\s*"
    r"(\d{1,2}:\d{2}\s*[AP]M)\s*\|\s*(.+)$")
DAY = re.compile(r"^(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday) "
                 r"\d{1,2} \w+ 2026$")
TALK = re.compile(r"^(\d{4,5}-\w+)\s+•\s+(\d{1,2}:\d{2}\s*[AP]M)\s*-\s*"
                  r"(\d{1,2}:\d{2}\s*[AP]M)\s*$")
# A withdrawn talk: the talk line with "(CANCELLED)" after its time span.
TALK_CANCELLED = re.compile(
    r"^\d{4,5}-\w+\s+•\s+.*\(CANCELL?ED\)\s*$", re.IGNORECASE)
# A break/meal announcement line, e.g. "Coffee Break 10:30 AM - 11:00 AM" or
# "Lunch/<Symposium> Exhibition Break 11:55 AM - 1:30 PM" (the symposium varies).
BREAK = re.compile(
    r"^(?:(?:Coffee|Lunch|Morning|Afternoon|Networking|Tea|Refreshment)\b.*?"
    r"\bBreak\b|Break\b)", re.IGNORECASE)
# The same announcement when it runs onto the end of an author/affiliation line
# in the PDF layout; used to trim it off so it doesn't pollute an affiliation.
BREAK_TAIL = re.compile(
    r"\s+(?:Coffee|Lunch|Morning|Afternoon|Networking|Tea|Refreshment)\b[\w/ &]*?"
    r"\bBreak\b.*$", re.IGNORECASE)
MARKETING = re.compile(r"^(See full details and updates|spie\.org/pw|"
                       r"This program is current as of|Add events to MySchedule|"
                       r"OPEN TO ALL)", re.IGNORECASE)
# "ON-DEMAND POSTERS" — a no-time online-only poster section (its header is NOT
# followed by a date/time/room line). These are excluded entirely.
ON_DEMAND = re.compile(r"on.?demand\s+posters", re.IGNORECASE)
# The "room" such a section's date line names, when it has one.
ON_DEMAND_ROOM = re.compile(r"^on.?demand\b", re.IGNORECASE)
# A notice printed where a sub-conference joins a session held (and printed)
# elsewhere: "GO TO ROOM <N> FOR THE <SESSION>". It is laid out like a session
# header with a date line, but is not a session of its own.
POINTER = re.compile(r"^GO TO ROOM\b", re.IGNORECASE)
# A poster session's header.
POSTER_HEADER = re.compile(r"^POSTER|\bPOSTER SESSION\b", re.IGNORECASE)
# "(Hot Topic)" / "(Hot Topics)" run onto the end of a title, before the
# presentation-type marker. The session it is in already says so.
HOT_TOPIC = re.compile(r"\s*\(Hot Topics?\)\s*$")

# talk-title trailing markers -> talk type token
MARKERS = [
    (re.compile(r"\(Invited Paper\)\s*$"), "indigo"),
    (re.compile(r"\((?:Plenary|Keynote) Presentation\)\s*$"), "orange"),
    (re.compile(r"\(Tutorial Presentation\)\s*$"), "fuchsia"),
]


# ---------------------------------------------------------------- author parser
# Words that mark a comma-segment as belonging to an institution (not a person).
# NOTE: deliberately excludes the dotted legal-entity suffixes "S.L."/"S.A."/
# "B.V."/"N.V."/"S.r.l", because those collide with personal middle initials
# (e.g. "Anderson S.L. Gomes") and would misread a name as an institution. Real
# "<Company>, S.L. (Country)" affiliations are still handled by SUFFIX + the
# trailing-country PAREN, so dropping them here loses no institution detection.
INST_KW = re.compile(
    r"\b(Univ|Universit|Institut|Institute|College|Laborator|Lab\.|Ctr\.|Center|"
    r"Centre|Hospital|School|Dept|Department|Faculty|Academ|Foundation|Agency|"
    r"Nazionale|National|Office|Research|Sciences?|Technolog|Politecnico|"
    r"Klinik|Clinic|Hochschule|Zentrum|Consiglio|Consejo|GmbH|Ltd|Inc\.|Corp|"
    r"LLC|Company|Therapeutics|"
    r"Photonics|Optics|Systems|Technologies|CNRS|CEA|NASA|NIST|NTT|IBM|AIST|"
    r"Optronics|Aerospace|Semiconductor|Microsystems|"
    # Non-English institution-type words (generic vocabulary, not program
    # content): Italian "Istituto", Spanish "Universidad", French "Ecole"/
    # "École"/"Recherche"/"Photonique", etc.
    r"Istituto|Universidad|Ecole|École|Recherche|Photonique)", re.IGNORECASE)

# A STRICTER institution keyword set for deciding that a *name* segment is
# actually an institution (the interleaved-affiliation guard in parse_people).
# It contains only distinctive multi-letter institution words — NO acronyms or
# substring-prone tokens — so it never trips on a real surname (the broad
# INST_KW above matches e.g. 'Aist' via 'AIST' and 'Corpuz' via 'Corp', which is
# fine for structural splitting but would wrongly discard those authors here).
_INST_NAME_KW = re.compile(
    r"\b(?:Universit|Universidad|Institut|Istituto|Laborator|Laboratoire|"
    r"Lab\.|Ctr\.|Politecnico|Hochschule|Ecole|École|Recherche|Photonique|"
    r"Nanoscienze|Nanotecnolog)\b", re.IGNORECASE)
# A BARE legal-entity suffix segment: the suffix token alone, optionally trailed
# by its country marker and nothing else ("S.L. (Spain)", "Inc. (United States)",
# "GmbH"). Anchored to end so it does NOT match a company whose NAME merely
# starts with such a token ("AG Consulting (Japan)") — otherwise the preceding
# author name would be bound into the institution.
SUFFIX = re.compile(r"^(LLC|Inc\.?|Ltd\.?|Co\.?|Corp\.?|S\.L\.|S\.A\.|S\.r\.l\.?|"
                    r"GmbH|AG|B\.V\.|N\.V\.|LLP|Pty\.?|Oy|SpA|S\.p\.A\.|KG|K\.K\.|"
                    r"Plc\.?|PLC)\s*(?:\([^)]*\))?\s*$", re.IGNORECASE)
PAREN = re.compile(r"\([^()]*\)\s*$")  # trailing (...) closes an institution
# A country marker: "(United States)", "(Korea, Republic of)", "(China)" — a
# parenthesis whose content starts with a capital then a LOWERCASE letter. The
# lowercase requirement rejects all-caps acronym parens like "(FSOC)"/"(SLM)"
# that occur inside prose, so this distinguishes an affiliation line from a
# descriptive paragraph and an end-of-affiliation from a parenthetical aside.
HAS_COUNTRY = re.compile(r"\([A-Z][a-z][^)]*\)")


def _norm(s: str) -> str:
    """Collapse whitespace and re-join a surname hyphen-split across a line
    wrap (e.g. "Foo- Bar" -> "Foo-Bar")."""
    s = re.sub(r"(\w)-\s+(\w)", r"\1-\2", s)
    return re.sub(r"\s+", " ", s).strip()


# Country names as affiliations print them in parentheses. Other things come
# in parentheses too (a nickname, the city in a company's name, an acronym),
# and only a country ends an affiliation.
COUNTRIES = frozenset("""
Albania|Algeria|Argentina|Armenia|Australia|Austria|Azerbaijan|Bahrain|
Bangladesh|Belarus|Belgium|Bolivia|Bosnia and Herzegovina|Botswana|Brazil|
Brunei|Bulgaria|Cambodia|Cameroon|Canada|Chile|China|Colombia|Costa Rica|
Croatia|Cuba|Cyprus|Czech Republic|Czechia|Denmark|Dominican Republic|Ecuador|
Egypt|El Salvador|Estonia|Ethiopia|Finland|France|Georgia|Germany|Ghana|
Gibraltar|Greece|Guatemala|Honduras|Hong Kong, China|Hungary|Iceland|India|
Indonesia|Iran|Iran, Islamic Republic of|Iraq|Ireland|Israel|Italy|Jamaica|
Japan|Jordan|Kazakhstan|Kenya|Korea|Korea, Republic of|Kosovo|
Kosovo, Republic of|Kuwait|Latvia|Lebanon|Libya|Liechtenstein|Lithuania|
Luxembourg|Macao, China|Malaysia|Malta|Mauritius|Mexico|Moldova|Monaco|
Mongolia|Montenegro|Morocco|Myanmar|Namibia|Nepal|Netherlands|New Zealand|
Nicaragua|Nigeria|North Macedonia|Norway|Oman|Pakistan|Panama|Paraguay|Peru|
Philippines|Poland|Portugal|Puerto Rico|Qatar|Romania|Russia|
Russian Federation|Rwanda|Saudi Arabia|Senegal|Serbia|Singapore|Slovakia|
Slovenia|South Africa|Spain|Sri Lanka|Sudan|Sweden|Switzerland|Syria|Taiwan|
Tanzania|Thailand|Tunisia|Turkey|Türkiye|Uganda|Ukraine|United Arab Emirates|
United Kingdom|United States|Uruguay|Uzbekistan|Venezuela|Viet Nam|Vietnam|
Yemen|Zambia|Zimbabwe
""".replace("\n", "").split("|"))

# What can stand between an institution's name and its country and is neither:
# a state or province, the country over again, a legal form, "part of <X>".
_REGIONS = frozenset("""
AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT
NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC
AB BC MB NB NL NS ON PE QC SK USA U.S.A. US U.S. UK U.K.
""".split())
_TAIL_OPENER = re.compile(
    r"(?:part of|a division of|a subsidiary of|a member of|member of|"
    r"an? \w+ company|s\.r\.o\.|a\.s\.|d\.o\.o\.|z\.s\.p\.o\.)(?:\s|$)")
# Words that mark an institution and that INST_KW, which ignores case and word
# endings, is better off without.
_INST_WORD = re.compile(r"\b(?:Labs|Healthcare|INP)\b")


def _is_tail(seg: str) -> bool:
    """A comma-segment that only finishes off the institution before it:
    "(Country)" alone, "<ST> (Country)", "<Country> (Country)", "A.C.
    (Country)", "part of <X> (Country)"."""
    m = PAREN.search(seg)
    head = (seg[:m.start()] if m else seg).strip().rstrip(",").strip()
    if m and not head:
        return True
    country = m.group(0).strip().strip("()").strip() if m else ""
    if head in _REGIONS and country in ("United States", "Canada",
                                        "United Kingdom"):
        return True
    if country and head in (country, country.split(",")[0]):
        return True
    if _TAIL_OPENER.match(head):
        return True
    return bool(re.fullmatch(r"(?:[A-Za-z]\.){2,}", head))


# A number standing on its own in a comma-segment: a street number, a
# postcode, a unit number ("<N> <Street>", "<Town> <NNNNN>", "UMR <NNNN>",
# "Plot#<N>"). A digit run onto the end of a word (a stray footnote mark on a
# name) does not count.
ADDRESS = re.compile(r"(?:^|\s)\d+[.,]?(?:\s|$)|#\d")


def _is_inst_ish(seg: str) -> bool:
    """A comma-segment that clearly belongs to an institution, not a person:
    carries an institution keyword, ends in 'lab', is part of a postal
    address, or is a lone token (an acronym or one-word company name)."""
    if INST_KW.search(seg) or re.search(r"lab$", seg, re.IGNORECASE):
        return True
    if ADDRESS.search(seg) or _INST_WORD.search(seg):
        return True
    return len(seg.split()) == 1


def _parse_group(group: str) -> tuple[list[str], list[str]]:
    """One ';'-separated author group -> (author names, institution strings).

    Layout is "name1, name2, ..., inst1, inst2, ..." where each institution
    ends with a "(Country)" segment and may span internal commas. We find where
    the names stop and the institutions begin, then split the institution tail
    at each "(Country)"."""
    # Protect commas INSIDE parentheses (e.g. "(Korea, Republic of)") so the
    # comma-split below doesn't tear a country marker in half, then restore them.
    protected = re.sub(r"\(([^()]*)\)",
                        lambda m: "(" + m.group(1).replace(",", "\x00") + ")", group)
    segs = [s.replace("\x00", ",").strip()
            for s in protected.split(",") if s.strip()]
    if not segs:
        return [], []
    paren_idx = [i for i, s in enumerate(segs) if PAREN.search(s)]
    if not paren_idx:
        # No country marker: cut at the first institution keyword, else names.
        for i, s in enumerate(segs):
            if INST_KW.search(s):
                return (segs[:i], [", ".join(segs[i:])])
        return segs, []
    p0 = paren_idx[0]
    start = p0

    def bind_tail(start: int) -> int:
        """`segs[start]` only finishes off an institution ("<Company>, <ST>
        (Country)", "<Company>, part of <X> (Country)"): take in the segment
        before it."""
        if _is_tail(segs[start]) and start >= 2:
            start -= 1
        return start

    start = bind_tail(start)
    # Pull preceding institution-ish segments (a keyword-bearing tail such as a
    # "Univ. of <Place>" head, or a lab name) into the institution.
    while start - 1 >= 0 and _is_inst_ish(segs[start - 1]):
        start -= 1
    # A bare company-suffix head ("LLC", "Inc.", "S.L.") binds the one segment
    # before it (e.g. "<Company>, LLC" / "<Company>, S.L.").
    if SUFFIX.match(segs[start]) and start - 1 >= 0:
        start -= 1
        start = bind_tail(start)
    # A long affiliation ("<Dept>, <Programme>, <Univ>, <Street>, <Town>
    # (Country)") has parts that look like nothing in particular. Names come
    # first in a group, so once a part names an institution or an address,
    # everything after it belongs to the affiliation too.
    for i in range(1, start):
        if (INST_KW.search(segs[i]) or ADDRESS.search(segs[i])
                or _INST_WORD.search(segs[i])):
            start = i
            break
    # An acronym on its own just before the institution ("<Name>, <LAB>,
    # <Agency>, <School> (Country)") is its first part, not a person.
    while start >= 2 and re.fullmatch(r"[A-Z0-9][A-Z0-9&.\-]{2,}",
                                      segs[start - 1]):
        start -= 1
    names = segs[:start]
    insts, cur = [], []
    for s in segs[start:]:
        cur.append(s)
        if PAREN.search(s):
            insts.append(", ".join(cur))
            cur = []
    if cur:
        insts.append(", ".join(cur))
    return names, insts


# Lowercase function/prose words that never appear as a (capitalized) person
# name token; their presence marks a sentence fragment. Name particles (de, van,
# von, della, di, da, la, le, du, dos, bin, al, …) are deliberately excluded.
_PROSE_WORDS = {
    "the", "and", "are", "was", "were", "will", "with", "this", "that", "these",
    "those", "from", "have", "has", "had", "their", "your", "our", "its", "been",
    "which", "who", "can", "could", "would", "should", "may", "might", "must",
    "not", "please", "come", "view", "enjoy", "ask", "attend", "join", "invited",
    "questions", "they", "you", "we", "at", "to", "of", "for", "in", "on", "by",
    "as", "is", "be", "or", "an", "a", "about", "into", "how", "where", "while",
    "during", "each", "all", "use", "used", "using", "present", "provide",
}


def parse_people(block: str) -> list[tuple[str, list[str]]]:
    """Parse an "Author(s):"/"Chair(s):" person block into ordered
    (name, [affiliation strings]) pairs. Each author inherits every institution
    listed in its ';'-group."""
    # Co-chairs/committee members are sometimes printed one per line with no
    # ';' between them, so the lines arrive space-joined: "...(United States)
    # Jane Doe, ...". Re-insert the ';' where a country marker is immediately
    # followed by a new capitalized name, so each becomes its own group.
    # A new person after a country marker: either "(Country) Firstname Last…" or
    # an initial-led "(Country) T. Joshua Pfefer". The initial alternative is
    # needed because a name beginning with an initial (period) would otherwise
    # not match the plain-word pattern and the author would merge into the
    # affiliation. Company suffixes ("Co.", "Inc.") stay protected: they have no
    # space-or-comma right after the first word and no initial pattern.
    # Only after a country: "<Given> (<Nickname>) <Family>, ..." and
    # "<Company> (<City>) Co., Ltd." carry on past their parenthesis.
    block = re.sub(
        r"(\(([A-Z][a-z][^)]*)\))\s+"
        r"(?=(?:[A-ZÀ-Þ]\.\s*)+[A-ZÀ-Þ]|[A-ZÀ-Þ][A-Za-zà-ÿ'’-]+[-\s,])",
        lambda m: m.group(1) + ("; " if m.group(2) in COUNTRIES else " "),
        block)
    out: list[tuple[str, list[str]]] = []
    for g in block.split(";"):
        g = _norm(g)
        if not g:
            continue
        names, insts = _parse_group(g)
        # Affiliations are sometimes interleaved among the author names rather
        # than listed all-at-end, so the names/institutions split above can
        # leave an institution sitting in `names`. Any "name" segment carrying
        # an institution keyword is not a person — move it to the affiliation
        # list so it never becomes an author (or the bubble byline).
        kept = []
        for n in names:
            (insts.append(n) if _INST_NAME_KW.search(n) else kept.append(n))
        names = kept
        # Drop affiliations that are too long to be a real institution name —
        # these are descriptive prose that leaked past the upstream guards.
        insts = [i for i in insts if len(i) <= 160]
        names = [_norm(n) for n in names if _norm(n)]
        if not names:
            # Group with only an institution and no parseable name: keep its
            # affiliation (the author name was simply unparseable here).
            if insts:
                out.append(("", insts))
            continue
        for n in names:
            # A "name" carrying a lowercase prose word (e.g. "the", "are",
            # "invited") or far too many tokens is a sentence fragment, not a
            # person — skip it. The check is case-sensitive so capitalized real
            # names ("Will", "An", "Le") are never mistaken for prose.
            if len(n.split()) > 6 or any(
                    w.strip(".,;:()") in _PROSE_WORDS for w in n.split()):
                continue
            out.append((n, insts))
    return out


# ---------------------------------------------------------------- time helpers
def _to_iso(year: int, month: int, day: int, hhmm: str) -> str:
    m = re.match(r"(\d{1,2}):(\d{2})\s*([AP])M", hhmm.strip(), re.IGNORECASE)
    h, mn, ap = int(m.group(1)), int(m.group(2)), m.group(3).upper()
    if ap == "P" and h != 12:
        h += 12
    if ap == "A" and h == 12:
        h = 0
    return f"{year:04d}-{month:02d}-{day:02d}T{h:02d}:{mn:02d}:00"



# Compact building abbreviations for the short location shown on bubbles.
_BLDG_SHORT = {
    "Moscone South": "MS", "Moscone West": "MW", "Moscone North": "MN",
    "Marriott Marquis": "Marriott",
}


def _short_level(lvl: str) -> str:
    """Compact a floor descriptor: 'Level 2'->'L2', 'Lobby Level'->'Lobby',
    'Upper Mezzanine'->'U Mezz', 'Lower Mezzanine'->'L Mezz'."""
    s = lvl.strip()
    m = re.match(r"(?i)^level\s+(\d+)$", s)
    if m:
        return f"L{m.group(1)}"
    if re.match(r"(?i)^lobby(\s+level)?$", s):
        return "Lobby"
    if re.match(r"(?i)^lower\s+mezz", s):
        return "L Mezz"
    if re.match(r"(?i)^upper\s+mezz", s):
        return "U Mezz"
    if re.match(r"(?i)^exhibit(ion)?\s+level$", s):
        return "Exhibit"
    return s


def _short_location(loc: str) -> str:
    """Build the compact bubble location. The program writes a room as
    "<space> (<building>, <level>)", and one in a hotel as
    "<hotel>, <space> (<level>)":
        'Room 151 (Moscone South, Upper Mezzanine)' -> 'MS 151 (U Mezz)'
        'Room 3014 (Moscone West, Level 3)'         -> 'MW 3014 (L3)'
        'Room 101 (Moscone South, Lobby Level)'     -> 'MS 101 (Lobby)'
        'Poster Hall (Moscone West, Level 2)'       -> 'MW Poster Hall (L2)'
    Returns '' when there's nothing to shorten."""
    m = re.match(r"^(.*?)\s*\(([^()]*)\)\s*$", loc or "")
    if not m:
        return ""
    main, inner = m.group(1).strip(), m.group(2).strip()
    bldg, _, lvl = inner.partition(",")
    if lvl.strip() and bldg.strip() in _BLDG_SHORT and main:
        space = re.sub(r"(?i)^room\s+", "", main)      # "Room 151" -> "151"
        return f"{_BLDG_SHORT[bldg.strip()]} {space} ({_short_level(lvl)})"
    segs = [s.strip() for s in main.split(",") if s.strip()]
    if len(segs) >= 2:
        bshort = _BLDG_SHORT.get(segs[0], segs[0])
        return f"{bshort}, {', '.join(segs[1:])} ({_short_level(inner)})"
    return ""


def _clean_location(loc: str) -> str:
    """Tidy a room/location string. The source PDF occasionally mis-prints one
    (e.g. "Room 155 (Moscone South, Upper Mezzanine))" with a doubled ')');
    collapse repeated parentheses and balance a stray trailing ')'."""
    loc = _norm(loc)
    loc = re.sub(r"\){2,}", ")", loc)
    loc = re.sub(r"\({2,}", "(", loc)
    while loc.count(")") > loc.count("("):
        loc = re.sub(r"\s*\)\s*$", "", loc)
    return loc.strip()


def _paren_open(buf: list[str]) -> bool:
    """True when the accumulated buffer has an unclosed '(' — i.e. an
    affiliation's country marker wrapped across a line ("... (United" / "States)")
    and the closing fragment is still to come. Used so a wrapped-country tail
    line isn't mistaken for a prose paragraph and dropped."""
    j = " ".join(buf)
    return j.count("(") > j.count(")")


def _headerish(line: str) -> bool:
    """True for an UPPERCASE session-title line (or a wrapped continuation of
    one). The source renders every session title in uppercase, while talk
    titles, author lines, and affiliations are mixed case."""
    letters = [c for c in line if c.isalpha()]
    if len(letters) < 3:
        return False
    upper = sum(1 for c in letters if c.isupper())
    return upper / len(letters) >= 0.85


# ---------------------------------------------------------------- main parse
class Parser:
    def __init__(self) -> None:
        self.sessions: dict[str, dict] = {}     # key -> session dict
        self.session_order: list[str] = []
        self.talks: dict[str, dict] = {}        # paper number -> talk dict
        self.aff_sources: set[str] = set()

        self.conf_num = ""
        self.conf_title = ""
        self.symposium = ""
        self.cur_session_key: str | None = None
        self.cur_session_date: tuple[int, int] | None = None  # (month, day)

        self.mode = "idle"
        self.conf_title_buf: list[str] = []
        self.header_buf: list[str] = []
        self.chair_buf: list[str] = []          # session chair, accumulating
        self.title_buf: list[str] = []          # talk title, accumulating
        self.author_buf: list[str] = []         # talk authors, accumulating
        self.meta_buf: list[str] = []           # conf chair/committee, accumulating
        self.cur_talk: dict | None = None
        self.skip_ondemand = False     # inside an excluded "ON-DEMAND POSTERS" block

    # -- finalizers -----------------------------------------------------------
    def _finalize_talk(self) -> None:
        if self.cur_talk is None:
            return
        t = self.cur_talk
        title = BREAK_TAIL.sub("", _norm(" ".join(self.title_buf)))
        color = t["_session_color_default"]  # poster->teal, plenary->orange...
        for rx, tok in MARKERS:
            if rx.search(title):
                title = rx.sub("", title).strip()
                if t["_in_poster"]:
                    color = "teal"           # a poster stays a poster
                else:
                    color = tok
                break
        else:
            if not t["_in_poster"] and t["_session_color_default"] == "orange":
                color = "orange"             # plenary-session talk
            elif not t["_in_poster"]:
                color = "sky"                # contributed
        title = HOT_TOPIC.sub("", title)
        t["title"] = title
        t["color"] = color

        # authors / institutions
        block = BREAK_TAIL.sub("", _norm(" ".join(self.author_buf)))
        people = parse_people(block) if block else []
        institutions: list[dict] = []
        inst_num: dict[str, int] = {}
        authors_out: list[dict] = []
        names_only: list[str] = []
        for name, insts in people:
            nums = []
            for raw in insts:
                self.aff_sources.add(raw)
                if raw not in inst_num:
                    inst_num[raw] = len(inst_num) + 1
                    institutions.append({"n": inst_num[raw], "name": raw})
                nums.append(inst_num[raw])
            if name:
                authors_out.append({"name": name, "insts": nums})
                names_only.append(name)
        if authors_out:
            t["authors"] = authors_out
            t["institutions"] = institutions
            t["speaker"] = names_only[0]
            t["speaker_pos"] = 0
            t["first_author"] = names_only[0]
            t["last_author"] = names_only[-1]

        sess = t["_session"]
        for k in list(t):
            if k.startswith("_"):
                del t[k]
        # de-dup by paper number; keep first occurrence + its session
        num = t["number"]
        if num not in self.talks:
            self.talks[num] = t
            if num not in sess["_talk_nums"]:
                sess["_talk_nums"].add(num)
                sess["talks"].append(t)
        self.cur_talk = None
        self.title_buf = []
        self.author_buf = []

    def _flush_meta(self) -> None:
        """Parse the accumulated conference Chair(s)/Program Committee block as a
        whole (it wraps across many lines) and harvest its affiliations for the
        shortener. Parsing the full block — rather than each physical line —
        avoids splitting an institution mid-name into fragments like 'Inc.'."""
        if not self.meta_buf:
            return
        for _name, insts in parse_people(_norm(" ".join(self.meta_buf))):
            for raw in insts:
                self.aff_sources.add(raw)
        self.meta_buf = []

    def _finalize_chair(self) -> None:
        if not self.chair_buf or self.cur_session_key is None:
            self.chair_buf = []
            return
        block = BREAK_TAIL.sub("", _norm(" ".join(self.chair_buf)))
        people = parse_people(block)
        sess = self.sessions[self.cur_session_key]
        names, affs = [], []
        for name, insts in people:
            if not name:
                continue
            names.append(name)
            affs.append(insts[0] if insts else "")
            for raw in insts:
                self.aff_sources.add(raw)
        if names:
            sess["presider"] = "; ".join(names)
            if any(affs):
                sess["presider_aff"] = "; ".join(affs)
        self.chair_buf = []

    # -- session creation -----------------------------------------------------
    def _open_session(self, title: str, month: int, day: int,
                      start: str, end: str, location: str) -> None:
        location = _clean_location(location)
        title = _norm(title)
        is_poster = bool(POSTER_HEADER.search(title))
        # strip a leading "SESSION N:" label from the displayed title; the final
        # display casing is applied in run() once acronyms have been learned.
        m = re.match(r"^SESSION\s+\w+:\s*(.+)$", title, re.IGNORECASE)
        disp_raw = _norm(m.group(1).strip() if m else title)
        start_ts = _to_iso(2026, month, day, start)
        end_ts = _to_iso(2026, month, day, end)
        # Within a conference, a session is keyed by its (normalized title, time,
        # room). Cross-conference reprints (plenary / hot-topics / joint / focus
        # sessions printed in EVERY participating conference's pages) are merged
        # afterwards in run() by their normalized title — keying on disp_raw here
        # (whitespace-folded) rather than the raw wrapped header makes that merge
        # robust to the different line wrapping each reprint uses.
        key = f"{self.conf_num}|{disp_raw}|{start_ts}|{location.lower()}"
        self.cur_session_date = (month, day)
        if key not in self.sessions:
            sess = {
                "title": disp_raw,        # display casing applied in run()
                "color": "blue",          # finalized later by _type_session
                "start_ts": start_ts,
                "end_ts": end_ts,
                "location": location,
                # Compact form for bubbles; the builder shows this in lists and
                # the full `location` in detail views. Omitted when it wouldn't
                # actually be shorter.
                **({"short_location": _short_location(location)}
                   if _short_location(location) else {}),
                "talks": [],
                "tags": self._session_tags(is_poster),
                "_talk_nums": set(),
                "_merged_away": False,
                "_is_poster": is_poster,
                "_disp_raw": disp_raw,
                "_raw_title": title.upper(),
            }
            self.sessions[key] = sess
            self.session_order.append(key)
        self.cur_session_key = key

    def _session_tags(self, is_poster: bool) -> list[dict]:
        tags = []
        if self.symposium:
            tags.append({"key": "Symposium", "value": self.symposium})
        if self.conf_num:
            cname = f"{self.conf_num}"
            if self.conf_title:
                cname += f": {self.conf_title}"
            tags.append({"key": "Conference", "value": cname})
        return tags

    def _session_default_talk_color(self) -> str:
        sess = self.sessions.get(self.cur_session_key or "")
        if sess is None:
            return "sky"
        if sess["_is_poster"]:
            return "teal"
        t = sess["_raw_title"]
        if "PLENARY" in t or "HOT TOPIC" in t:
            return "orange"
        return "sky"

    def _skip_block(self) -> None:
        """Leave out what follows, up to the next conference, day or session:
        an online-only poster block, or the notice under a pointer header."""
        self.skip_ondemand = True
        self.cur_session_key = None
        self.header_buf = []
        self.mode = "idle"

    # -- line dispatch --------------------------------------------------------
    def feed_line(self, line: str) -> None:
        s = line.strip()
        if not s:
            return

        m = NEW_CONF.match(s)
        if m:
            self._finalize_talk()
            self._finalize_chair()
            self._flush_meta()
            self.conf_num = m.group(1)
            self.conf_title = ""
            self.cur_session_key = None
            self.skip_ondemand = False
            self.mode = "conf_title"
            self.conf_title_buf = []
            self.header_buf = []
            return

        if RUN_HEADER.match(s) or FOOTER.search(s) or MARKETING.match(s):
            return
        if PAGENUM.fullmatch(s):
            return

        if self.mode == "conf_title":
            cm = CONF_DTR.match(s)
            if cm:
                self.conf_title = _norm(" ".join(self.conf_title_buf))
                self.mode = "idle"
                return
            self.conf_title_buf.append(s)
            return

        # conference room/date line outside conf_title (ignore content)
        if CONF_DTR.match(s) and not SESSION_DTR.match(s):
            return

        mm = re.match(r"^(Conference\b[^:]*Chair\(s\):|Program Committee:)", s)
        if mm:
            self._finalize_talk()
            self.meta_buf.append(s[mm.end():].strip())
            self.mode = "conf_meta"
            return

        if DAY.match(s):
            self._finalize_talk()
            self._finalize_chair()
            self._flush_meta()
            self.skip_ondemand = False
            self.mode = "idle"
            self.header_buf = []
            return

        # session header that carries its own date/time on the same line
        hm = HEADER_WITH_DTR.match(s)
        if hm and (self.header_buf or _headerish(hm.group(1))):
            self._finalize_talk()
            self._finalize_chair()
            self._flush_meta()
            if ON_DEMAND_ROOM.match(_norm(hm.group(6))):
                self._skip_block()
                return
            title = _norm(" ".join(self.header_buf + [hm.group(1)]))
            self._open_session(title, MONTHS.get(hm.group(3), 1), int(hm.group(2)),
                               hm.group(4), hm.group(5), _norm(hm.group(6)))
            self.header_buf = []
            self.skip_ondemand = False
            self.mode = "in_session"
            return

        sm = SESSION_DTR.match(s)
        if sm:
            self._finalize_talk()
            self._finalize_chair()
            self._flush_meta()
            title = _norm(" ".join(self.header_buf))
            if ON_DEMAND_ROOM.match(_norm(sm.group(5))) or POINTER.match(title):
                self._skip_block()
                return
            if not title:
                title = "Session"
            self._open_session(title, MONTHS.get(sm.group(2), 1), int(sm.group(1)),
                               sm.group(3), sm.group(4), _norm(sm.group(5)))
            self.header_buf = []
            self.skip_ondemand = False
            self.mode = "in_session"
            return

        if s.startswith("Session Chair(s):"):
            self._finalize_talk()
            self.chair_buf = [s[len("Session Chair(s):"):].strip()]
            self.mode = "sess_chair"
            return

        if TALK_CANCELLED.match(s):
            self._finalize_talk()
            self._finalize_chair()
            self.mode = "cancelled_title"
            return

        tm = TALK.match(s)
        if tm and self.skip_ondemand:
            return                       # talk inside an excluded on-demand block
        if tm and self.cur_session_key is not None:
            self._finalize_talk()
            self._finalize_chair()
            num = tm.group(1)
            sess = self.sessions[self.cur_session_key]
            month, day = self.cur_session_date
            self.cur_talk = {
                "_session": sess,
                "number": num,
                "title": "",
                "color": "sky",
                "start_ts": _to_iso(2026, month, day, tm.group(2)),
                "end_ts": _to_iso(2026, month, day, tm.group(3)),
                "_in_poster": sess["_is_poster"],
                "_session_color_default": self._session_default_talk_color(),
            }
            self.title_buf = []
            self.author_buf = []
            self.mode = "talk_title"
            return

        if s.startswith("Author(s):"):
            if self.mode.startswith("cancelled"):
                self.mode = "cancelled_authors"
                return
            self.author_buf = [s[len("Author(s):"):].strip()]
            self.mode = "authors"
            return

        if BREAK.match(s):
            self._finalize_talk()
            self.header_buf = []
            if self.mode not in ("sess_chair",):
                self.mode = "in_session" if self.cur_session_key else "idle"
            return

        # An "ON-DEMAND POSTERS" header (no date/time line follows it) starts an
        # online-only poster block we exclude entirely: skip its talks until the
        # next real boundary (conference / day / session), which clears the flag.
        if _headerish(s) and ON_DEMAND.search(s):
            self._finalize_talk()
            self._finalize_chair()
            self.skip_ondemand = True
            self.header_buf = []
            self.mode = "in_session"
            return

        # ---- generic / continuation line --------------------------------
        if self.mode.startswith("cancelled"):
            # the withdrawn talk's title and authors, up to the next header
            if _headerish(s):
                self.header_buf = [s]
                self.mode = "collect_header"
            return
        if self.mode == "talk_title":
            self.title_buf.append(s)
            return
        if self.mode == "authors":
            if _headerish(s):
                self._finalize_talk()
                self.header_buf = [s]
                self.mode = "collect_header"
            else:
                self.author_buf.append(s)
            return
        if self.mode == "sess_chair":
            if _headerish(s):
                self._finalize_chair()
                self.header_buf = [s]
                self.mode = "collect_header"
            elif HAS_COUNTRY.search(s) or _paren_open(self.chair_buf):
                # genuine chair-list wrap (carries a country, or completes a
                # country marker that wrapped across the previous line)
                self.chair_buf.append(s)
            else:
                # a descriptive paragraph follows the chair line — end the chair
                # list here and ignore the prose so it can't pollute the presider
                self._finalize_chair()
                self.mode = "in_session"
            return
        if self.mode == "conf_meta":
            # committee / chair continuation: accumulate genuine list wraps; a
            # line with no affiliation country is prose -> stop accumulating.
            if _headerish(s):
                self._flush_meta()
                self.header_buf = [s]
                self.mode = "collect_header"
            elif HAS_COUNTRY.search(s) or _paren_open(self.meta_buf):
                self.meta_buf.append(s)
            else:
                self._flush_meta()
                self.mode = "idle"
            return
        # idle / in_session / collect_header
        if _headerish(s):
            self.header_buf.append(s)
            self.mode = "collect_header"
        else:
            # descriptive / marketing text: drop, and abandon a partial header
            if self.mode == "collect_header":
                self.header_buf = []
                self.mode = "in_session" if self.cur_session_key else "idle"

    # -- type finalization ----------------------------------------------------
    def _type_session(self, sess: dict) -> None:
        t = sess["_raw_title"]
        has_talks = bool(sess["talks"])
        fmt = "Oral"
        if sess["_is_poster"]:
            sess["color"] = "teal"
            fmt = "Poster"
        elif "PLENARY" in t or "HOT TOPIC" in t:
            sess["color"] = "orange"
            fmt = "Plenary"
        elif not has_talks:
            sess["color"] = "rose"
            fmt = "Event"
        else:
            sess["color"] = "blue"
            fmt = "Oral"
        sess["tags"].insert(0, {"key": "Format", "value": fmt})


def _union_session_talks(keep: dict, sess: dict) -> None:
    """Move sess's talks into keep (de-duplicated by paper number) and mark sess
    as merged away. Shared by the cross-sub-conference reprint merge and the
    co-located poster merge."""
    for t in sess["talks"]:
        num = t["number"]
        if num not in keep["_talk_nums"]:
            keep["_talk_nums"].add(num)
            keep["talks"].append(t)
    sess["_merged_away"] = True


def _combine_poster_tags(group: list[dict]) -> None:
    """Rebuild the surviving (first) poster session's tags by unioning each tag
    key's values across the whole co-located group, joined into a comma-separated
    list in first-seen order. Every sub-conference's poster session runs in one
    shared hall at one time, so the merged session credits all of them: the
    Conference tag becomes "<num: title>, <num: title>, ..." and Symposium likewise
    when the posters span symposia. De-duplication is by FULL value — sub-conference
    titles themselves contain commas, so a comma-split would corrupt them."""
    keep = group[0]
    values: dict[str, list[str]] = {}
    order: list[str] = []
    for sess in group:
        for t in sess["tags"]:
            k, v = t["key"], t["value"]
            if k not in values:
                values[k] = []
                order.append(k)
            if v not in values[k]:
                values[k].append(v)
    keep["tags"] = [{"key": k, "value": ", ".join(values[k])} for k in order]


def run(pdf_path: Path) -> dict:
    import pdfplumber
    p = Parser()
    with pdfplumber.open(str(pdf_path)) as pdf:
        started = False
        for page in pdf.pages:
            text = page.extract_text() or ""
            sym = None
            for ln in text.splitlines():
                fm = FOOTER.search(ln)
                if fm:
                    sym = fm.group(1)
            if sym:
                p.symposium = sym
            elif started:
                # A page inside the program without its footer is a
                # symposium's contents page or an advertisement.
                continue
            for raw in text.splitlines():
                if not started:
                    if NEW_CONF.match(raw.strip()):
                        started = True
                    else:
                        continue
                p.feed_line(raw)
    p._finalize_talk()
    p._finalize_chair()
    p._flush_meta()

    # Merge cross-sub-conference reprinted sessions. A special session (an evening
    # plenary, hot-topics, joint, or "focus" session) is printed in EACH
    # participating sub-conference's pages; because talks are de-duplicated globally
    # by paper number, each reprint holds a DIFFERENT subset of the talks (and
    # some reprints hold none). Collapse every group of sessions sharing the same
    # (normalized title, start, room) into one, unioning their talks. POSTER
    # sessions are handled by their own merge below.
    primary: dict[tuple, dict] = {}
    for key in p.session_order:
        sess = p.sessions[key]
        if sess["_is_poster"]:
            continue
        sig = (sess["_disp_raw"], sess["start_ts"], sess["location"].lower())
        keep = primary.get(sig)
        if keep is None:
            primary[sig] = sess
            continue
        _union_session_talks(keep, sess)

    # Poster sessions get a parallel merge. Every sub-conference's poster session
    # is scheduled into the SAME room at the SAME time — physically one big
    # poster hall — yet printed under its own sub-conference number. Collapse all
    # posters sharing (start, room) into one (ignoring the per-sub-conference title),
    # unioning their talks and combining the per-sub-conference Symposium/Conference
    # tags into comma-separated lists so the survivor credits every participating
    # sub-conference (see _combine_poster_tags). Distinct one-off poster events
    # (award talks, "poster pop", review sessions) sit at a unique time+room, so
    # they form singleton groups and pass through untouched.
    poster_groups: dict[tuple, list[dict]] = {}
    poster_order: list[tuple] = []
    for key in p.session_order:
        sess = p.sessions[key]
        if not sess["_is_poster"]:
            continue
        sig = (sess["start_ts"], sess["location"].lower())
        if sig not in poster_groups:
            poster_groups[sig] = []
            poster_order.append(sig)
        poster_groups[sig].append(sess)
    for sig in poster_order:
        group = poster_groups[sig]
        keep = group[0]
        for sess in group[1:]:
            _union_session_talks(keep, sess)
        _combine_poster_tags(group)
        # The sub-conferences do not all print the shared session under one
        # title; it takes the one most of them use (the first, on a tie).
        counts: dict[str, int] = {}
        for sess in group:
            counts[sess["_disp_raw"]] = counts.get(sess["_disp_raw"], 0) + 1
        best = max(counts, key=lambda k: counts[k])
        keep["_disp_raw"] = best
        keep["_raw_title"] = best.upper()

    sessions = []
    for key in p.session_order:
        sess = p.sessions[key]
        if sess["_merged_away"]:
            continue
        sess["talks"].sort(key=lambda t: t["start_ts"])
        raw = sess["_disp_raw"]
        sess["title"] = raw
        p._type_session(sess)
        for k in list(sess):
            if k.startswith("_"):
                del sess[k]
        sessions.append(sess)

    # Guard: drop any affiliation string that is empty or nothing but a country
    # and/or a bare company suffix ("Inc.", "LLC") — such fragments shorten to an
    # empty label and carry no institution. (Belt-and-suspenders; full-block
    # parsing above already avoids producing them.)
    def _meaningful(s: str) -> bool:
        core = re.sub(r"\([^)]*\)", "", s).strip().strip(",").strip()
        core = SUFFIX.sub("", core).strip().strip(",").strip("-").strip()
        return len(re.sub(r"[^A-Za-z]", "", core)) >= 2

    aff_sources = sorted(s for s in p.aff_sources if _meaningful(s))
    # Conference-code split: this conference assigns no human-facing session
    # codes, so leave each session `code` empty — the builder synthesizes a
    # friendly display code. Talks carry any
    # real per-talk code through from `number` (empty -> builder synthesizes
    # "<sessioncode>.<n>").
    for _s in sessions:
        _s["code"] = ""
        for _t in _s["talks"]:
            _t["code"] = (_t.get("number") or "").strip()
    out = {
        "conference_name": CONFERENCE_NAME,
        "timezone": CONFERENCE_TIMEZONE,
        "session_types": _with_rgb(SESSION_TYPES),
        "talk_types": _with_rgb(TALK_TYPES),
        "sessions": sessions,
        "affiliation_sources": aff_sources,
        "acronyms": TITLE_ACRONYMS,
    }
    if CURATOR and (CURATOR.get("name") or "").strip():
        out["curator"] = CURATOR
    if VENUE_MAPS:
        out["maps"] = VENUE_MAPS
    return out


def main() -> None:
    print("=" * 72)
    print("[config] conference program PROCESSOR")
    print(f"[config]   input PDF : {INPUT_PDF}")
    print(f"[config]   output    : {OUTPUT_JSON}")
    print("=" * 72)
    if not INPUT_PDF.exists():
        print(f"[fatal] input PDF not found: {INPUT_PDF}")
        print("[fatal] run fetch_program.py first.")
        sys.exit(1)

    _bootstrap_pdfplumber()
    data = run(INPUT_PDF)

    OUTPUT_JSON.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8")
    talks = [t for s in data["sessions"] for t in s["talks"]]
    ntalk_auth = sum(1 for t in talks if t.get("authors"))
    print(f"[ok] sessions: {len(data['sessions'])}")
    print(f"[ok] talks   : {len(talks)} "
          f"({ntalk_auth} with parsed authors)")
    print(f"[ok] affiliation sources: {len(data['affiliation_sources'])}")
    print(f"[ok] wrote {OUTPUT_JSON}")


if __name__ == "__main__":
    main()
