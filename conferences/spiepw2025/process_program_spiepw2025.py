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

"""process_program_spiepw2025.py — PARSE ONLY (no network).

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
  D - D Month YYYY | <Venue, Room ...>     <- sub-conference date range + room
  Conference Chair(s): <Name>, <Aff> (<Country>); ...
  Program Committee: <Name>, <Aff> (<Country>); ...
  <Weekday> D Month YYYY                   <- day separator
  SESSION N: <SESSION TITLE>               <- session title (UPPERCASE, 1+ lines)
  D Month YYYY • H:MM AM - H:MM AM | <Venue, Room>
  Session Chair(s): <Name>, <Aff> (<Country>); ...
  NNNNN-N • H:MM AM - H:MM AM              <- talk: paper number + time span
  <Talk Title> (Invited Paper)             <- talk title (1+ lines, opt. marker)
  Author(s): <Name>, <Aff> (<Country>); <Name>, <Aff> (<Country>)

Poster sessions use a "POSTERS-<DAY>" header instead of "SESSION N:". Plenary /
hot-topics sessions use special UPPERCASE headers (e.g. "<SYMPOSIUM> HOT TOPICS",
"<SYMPOSIUM> PLENARY"). Coffee/Lunch breaks appear as inline non-talk lines and
are skipped. The running page header "Conference NNNNN" (title case) and the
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
DATA_DIR = SCRIPT_DIR / "data"
INPUT_PDF = DATA_DIR / "PW25-Technical-Program.pdf"
OUTPUT_JSON = SCRIPT_DIR / "conference_data.json"

# The single obvious top-level constant the curator may want to review/edit.
CONFERENCE_NAME = "Photonics West 2025"

# Optional curator credit shown at the bottom of the app's About section.
# Set to a {"name", "affiliation"?, "link"?} dict to show one; None omits it.
CURATOR = None

# The venue map: the curator's mapping of the venue (scripts/docs/VENUE_MAPS.md),
# written out unchanged as "maps". Coordinates are points of the venue's floor
# plans. Every floor is turned the way its building's street-level plan is
# drawn; for the first building that puts Howard Street at the top.
#
# References:
#   https://moscone.com/floorplans/moscone-south-lower-mezzanine-floor-plan
#   https://moscone.com/floorplans/moscone-north-south-lobby-level-floor-plan
#   https://moscone.com/floorplans/moscone-south-upper-mezzanine-level-floor-plan
#   https://moscone.com/floorplans/moscone-south-level-2-floor-plan
#   https://moscone.com/floorplans/moscone-south-level-3-floor-plan
#   https://moscone.com/floorplans/moscone-west-level-2-floor-plan
#   the venue diagrams at the front of the program book in data/
#
# Judgements a reviser should know about:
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
#   - The floors' plans draw the cars of a bank at slightly different sizes.
#     Each car has one outline here, the middle of those, on every floor.
#   - The "align" points are the middles of those two banks, which run through
#     the four floors that have them. The lower mezzanine hangs on the lobby
#     level alone, by the stairs at the lobby's west end and the pair of
#     elevators beside them, which come down at its own east end. Those two
#     are close together: they place the lower mezzanine well, and its size
#     against the other floors agrees with the plans' scale bars.
#   - That pair of elevators has no passenger sign on the lobby plan. It is
#     mapped on both floors as the step-free way between them.
#   - A restroom is signed where the plan's symbols or the fixtures drawn in
#     it say whose it is, and left unsigned otherwise.
#   - One program location names two rooms of the second level joined across
#     the dividing wall; it is listed under both.
#   - The numbered rooms the program does not use are mapped, marked
#     "always", where they stand next to ones it does.
#   - The second building's lobby is bounded on its street side by a slanted
#     glass wall, mapped as three straight runs.
#   - The exhibit level and the hotel ballroom that the program uses for a
#     few events are not mapped.
#   - An arrow ("to") is given to the stairs and escalators that join two
#     floors of the map, pointing the way a person travels on them. At the
#     first building's east end each row of escalators meets two floors on
#     the second level, and its arrow is for the one a person can board for
#     there, one row down to the lobby and the other up to the third level.
#     The arrows at that end all point east, on every floor, so that they
#     read alike from one floor to the next. At the west end the escalators to
#     the third level start beyond the foot of those from the mezzanine. The
#     stairs beside a marked escalator have no arrow, nor do the escalators
#     to the exhibit level.
VENUE_MAPS = [
    {"building": "Moscone South", "floor": "Lower Mezzanine",
     "floor_short": ["Lower Mezz."],
     "align": {"west stairs": [709.7, 235.9],
               "west stair elevators": [765.7, 260.1]},
     "areas": [
        {"kind": "hall",
         "points": [[181.7, 250.3], [724, 250.3], [724, 236.7],
                    [757.3, 236.7], [757.3, 283.1], [706.4, 283.1],
                    [706.4, 452.8], [652.4, 452.8], [652.4, 276.3],
                    [469, 276.3], [469, 430], [441.5, 430], [441.5, 397.1],
                    [181.7, 397.1]],
         "holes": [[[200.3, 276.3], [441.5, 276.3], [441.5, 372.8],
                     [200.3, 372.8]]]},
        {"kind": "hall",
         "points": [[239, 127.8], [262.7, 127.8], [262.7, 113.2],
                    [289.1, 113.2], [289.1, 127.8], [265.6, 127.8],
                    [265.6, 146.4], [355.9, 146.4], [355.9, 113.2],
                    [390.2, 113.2], [390.2, 146.4], [404.8, 146.4],
                    [404.8, 250.3], [378.2, 250.3], [378.2, 166.3],
                    [265.6, 166.3], [265.6, 250.3], [239, 250.3]]},
        {"kind": "room", "name": "76",
         "points": [[200.3, 276.3], [267.5, 276.3], [267.5, 372.8],
                    [200.3, 372.8]]},
        {"kind": "room", "name": "70",
         "points": [[385, 276.3], [441.5, 276.3], [441.5, 372.8],
                    [385, 372.8]]},
        {"kind": "room", "name": "58",
         "points": [[469, 276.3], [522.7, 276.3], [522.7, 320.1],
                    [469, 320.1]]},
        {"kind": "room", "name": "54",
         "points": [[597.4, 276.3], [652.4, 276.3], [652.4, 320.1],
                    [597.4, 320.1]]},
        {"kind": "room", "name": "50",
         "points": [[560, 362.8], [652.4, 362.8], [652.4, 430], [560, 430]]},
        {"kind": "room", "name": "74", "always": True,
         "points": [[267.5, 276.3], [320.9, 276.3], [320.9, 372.8],
                    [267.5, 372.8]]},
        {"kind": "room", "name": "72", "always": True,
         "points": [[320.9, 276.3], [385, 276.3], [385, 372.8],
                    [320.9, 372.8]]},
        {"kind": "room", "name": "56", "always": True,
         "points": [[522.7, 276.3], [597.4, 276.3], [597.4, 362.8],
                    [522.7, 362.8]]},
        {"kind": "room", "name": "60", "always": True,
         "points": [[469, 320.1], [522.7, 320.1], [522.7, 362.8],
                    [469, 362.8]]},
        {"kind": "room", "name": "52", "always": True,
         "points": [[597.4, 320.1], [652.4, 320.1], [652.4, 362.8],
                    [597.4, 362.8]]},
        {"kind": "room", "name": "62", "always": True,
         "points": [[469, 362.8], [560, 362.8], [560, 430], [469, 430]]},
        {"kind": "stairs",
         "points": [[262.7, 77.7], [289.1, 77.7], [289.1, 113.2],
                    [262.7, 113.2]]},
        {"kind": "stairs",
         "points": [[355.9, 77.7], [390.2, 77.7], [390.2, 113.2],
                    [355.9, 113.2]]},
        {"kind": "stairs",
         "to": {"Lobby Level": [709.6, 200]},
         "points": [[698.6, 221.5], [720.7, 221.5], [720.7, 250.3],
                    [698.6, 250.3]]},
        {"kind": "elevator",
         "points": [[757.3, 234.9], [774.1, 234.9], [774.1, 260.1],
                    [757.3, 260.1]]},
        {"kind": "elevator",
         "points": [[757.3, 260.1], [774.1, 260.1], [774.1, 285.3],
                    [757.3, 285.3]]},
    ]},
    {"building": "Moscone South", "floor": "Lobby Level",
     "floor_short": ["Lobby"],
     "align": {"west stairs": [57, 492.1],
               "west stair elevators": [75.8, 500.4],
               "west elevators": [74.7, 455.9],
               "east elevators": [473.4, 473.9]},
     "areas": [
        {"kind": "hall",
         "points": [[113.8, 399.9], [527, 399.9], [527, 433.9],
                    [458.5, 433.9], [458.5, 482.6], [483.4, 482.6],
                    [483.4, 497.6], [462, 497.6], [462, 535.3],
                    [398.2, 535.3], [398.2, 518.5], [429.1, 518.5],
                    [429.1, 510.2], [318, 510.2], [318, 518.5],
                    [349.6, 518.5], [349.6, 535.3], [205, 535.3],
                    [205, 518.5], [269, 518.5], [269, 510.2], [62, 510.2],
                    [62, 484.3], [53, 484.3], [53, 476], [65.3, 476],
                    [65.3, 464.9], [86.5, 464.9], [86.5, 476], [113.8, 476]],
         "holes": [[[141.7, 452.3], [238.9, 452.3], [238.9, 497.6],
                     [141.7, 497.6]],
                   [[346.8, 452.3], [417.7, 452.3], [417.7, 497.6],
                     [346.8, 497.6]],
                   [[282.8, 454.5], [303.9, 454.5], [303.9, 498],
                     [282.8, 498]]]},
        {"kind": "room", "name": "101",
         "points": [[141.7, 452.3], [175.6, 452.3], [175.6, 497.6],
                    [141.7, 497.6]]},
        {"kind": "room", "name": "102",
         "points": [[175.6, 452.3], [208.4, 452.3], [208.4, 497.6],
                    [175.6, 497.6]]},
        {"kind": "room", "name": "103",
         "points": [[208.4, 452.3], [238.9, 452.3], [238.9, 497.6],
                    [208.4, 497.6]]},
        {"kind": "room", "name": "104",
         "points": [[346.8, 452.3], [379.6, 452.3], [379.6, 497.6],
                    [346.8, 497.6]]},
        {"kind": "room", "name": "105",
         "points": [[379.6, 452.3], [417.7, 452.3], [417.7, 497.6],
                    [379.6, 497.6]]},
        {"kind": "escalator",
         "points": [[256.6, 454.5], [261.4, 454.5], [261.4, 498],
                    [256.6, 498]]},
        {"kind": "escalator",
         "points": [[261.4, 454.5], [266.2, 454.5], [266.2, 498],
                    [261.4, 498]]},
        {"kind": "escalator",
         "points": [[266.2, 454.5], [271, 454.5], [271, 498], [266.2, 498]]},
        {"kind": "escalator",
         "points": [[316.2, 454.5], [320.6, 454.5], [320.6, 498],
                    [316.2, 498]]},
        {"kind": "escalator",
         "points": [[320.6, 454.5], [325.4, 454.5], [325.4, 498],
                    [320.6, 498]]},
        {"kind": "escalator",
         "points": [[325.4, 454.5], [330.2, 454.5], [330.2, 498],
                    [325.4, 498]]},
        {"kind": "stairs",
         "points": [[271, 454.5], [282.8, 454.5], [282.8, 498], [271, 498]]},
        {"kind": "stairs",
         "points": [[303.9, 454.5], [315.1, 454.5], [315.1, 498],
                    [303.9, 498]]},
        {"kind": "escalator",
         "to": {"Upper Mezzanine": [136.9, 520]},
         "points": [[131.6, 456], [136.9, 456], [136.9, 498.1],
                    [131.6, 498.1]]},
        {"kind": "escalator",
         "to": {"Upper Mezzanine": [136.9, 520]},
         "points": [[136.9, 456], [141.7, 456], [141.7, 498.1],
                    [136.9, 498.1]]},
        {"kind": "escalator",
         "to": {"Upper Mezzanine": [423, 520]},
         "points": [[417.7, 453], [423.2, 453], [423.2, 498.3],
                    [417.7, 498.3]]},
        {"kind": "escalator",
         "to": {"Upper Mezzanine": [423, 520]},
         "points": [[423.2, 453], [428, 453], [428, 498.3], [423.2, 498.3]]},
        {"kind": "escalator",
         "to": {"Level 2": [530, 415]},
         "points": [[472, 409.4], [512.2, 409.4], [512.2, 415], [472, 415]]},
        {"kind": "escalator",
         "to": {"Level 2": [530, 415]},
         "points": [[472, 415], [512.2, 415], [512.2, 420.4], [472, 420.4]]},
        {"kind": "stairs",
         "points": [[440, 458], [449, 458], [449, 485], [440, 485]]},
        {"kind": "elevator",
         "points": [[65.9, 457.9], [74.5, 457.9], [74.5, 465.2],
                    [65.9, 465.2]]},
        {"kind": "elevator",
         "points": [[74.5, 457.9], [83.5, 457.9], [83.5, 465.2],
                    [74.5, 465.2]]},
        {"kind": "elevator",
         "points": [[464.2, 475.6], [473.2, 475.6], [473.2, 482.5],
                    [464.2, 482.5]]},
        {"kind": "elevator",
         "points": [[473.2, 475.6], [482.6, 475.6], [482.6, 482.5],
                    [473.2, 482.5]]},
        {"kind": "restroom", "who": "women",
         "points": [[74.6, 510.2], [106, 510.2], [106, 534.1],
                    [74.6, 534.1]]},
        {"kind": "restroom", "who": "men",
         "points": [[106, 510.2], [133, 510.2], [133, 534.1], [106, 534.1]]},
        {"kind": "restroom", "who": "men",
         "points": [[349.6, 510.2], [362, 510.2], [362, 534.1],
                    [349.6, 534.1]]},
        {"kind": "restroom", "who": "women",
         "points": [[362, 510.2], [379.3, 510.2], [379.3, 534.1],
                    [362, 534.1]]},
        {"kind": "entrance", "at": [137.5, 399.9]},
        {"kind": "entrance", "at": [213, 399.9]},
        {"kind": "entrance", "at": [293.5, 399.9]},
        {"kind": "entrance", "at": [374, 399.9]},
        {"kind": "entrance", "at": [253, 535.3]},
        {"kind": "entrance", "at": [331, 535.3]},
        {"kind": "entrance", "at": [414, 535.3]},
        {"kind": "stairs",
         "to": {"Lower Mezzanine": [57, 520]},
         "points": [[53, 484.3], [61, 484.3], [61, 499.9], [53, 499.9]]},
        {"kind": "elevator",
         "points": [[73, 491.9], [78.6, 491.9], [78.6, 500.4], [73, 500.4]]},
        {"kind": "elevator",
         "points": [[73, 500.4], [78.6, 500.4], [78.6, 508.8], [73, 508.8]]},
    ]},
    {"building": "Moscone South", "floor": "Upper Mezzanine",
     "floor_short": ["Upper Mezz."],
     "align": {"west elevators": [84.4, 302.3],
               "east elevators": [540.1, 321.8]},
     "areas": [
        {"kind": "hall",
         "points": [[98.8, 264], [124.3, 264], [124.3, 338], [159.1, 338],
                    [159.1, 349.2], [281, 349.2], [281, 330.8],
                    [374, 330.8], [374, 349.2], [467.4, 349.2],
                    [467.4, 339.8], [506, 339.8], [506, 349.2],
                    [526, 349.2], [526, 331.7], [546.4, 331.7],
                    [546.4, 366.9], [434, 366.9], [434, 418.4],
                    [440, 418.4], [440, 459.2], [382.7, 459.2],
                    [382.7, 418.4], [400.5, 418.4], [400.5, 366.9],
                    [98.8, 366.9]]},
        {"kind": "hall",
         "points": [[394.4, 459.2], [442.4, 459.2], [442.4, 508.5],
                    [428.4, 508.5], [428.4, 657.8], [442.4, 657.8],
                    [442.4, 706.9], [394.4, 706.9], [394.4, 657.8],
                    [408.3, 657.8], [408.3, 508.5], [394.4, 508.5]]},
        {"kind": "hall",
         "points": [[313.1, 485], [331.7, 485], [331.7, 706.9],
                    [313.1, 706.9]]},
        {"kind": "hall",
         "points": [[313.1, 706.9], [521.5, 706.9], [521.5, 720.4],
                    [313.1, 720.4]]},
        {"kind": "hall",
         "points": [[506.8, 366.9], [515, 366.9], [515, 420], [521.5, 420],
                    [521.5, 706.9], [505.1, 706.9], [505.1, 457],
                    [506.8, 457]]},
        {"kind": "hall",
         "points": [[440, 441], [482, 441], [482, 450.6], [506.8, 450.6],
                    [506.8, 457], [475, 457], [475, 447.6], [440, 447.6]]},
        {"kind": "room", "name": "151",
         "points": [[331.7, 459.2], [394.4, 459.2], [394.4, 508.5],
                    [331.7, 508.5]]},
        {"kind": "room", "name": "152",
         "points": [[442.4, 459.2], [505.1, 459.2], [505.1, 508.5],
                    [442.4, 508.5]]},
        {"kind": "room", "name": "153",
         "points": [[331.7, 508.5], [408.3, 508.5], [408.3, 558.2],
                    [331.7, 558.2]]},
        {"kind": "room", "name": "154",
         "points": [[428.4, 508.5], [505.1, 508.5], [505.1, 558.2],
                    [428.4, 558.2]]},
        {"kind": "room", "name": "155",
         "points": [[331.7, 558.2], [408.3, 558.2], [408.3, 608.2],
                    [331.7, 608.2]]},
        {"kind": "room", "name": "156",
         "points": [[428.4, 558.2], [505.1, 558.2], [505.1, 608.2],
                    [428.4, 608.2]]},
        {"kind": "room", "name": "157",
         "points": [[331.7, 608.2], [408.3, 608.2], [408.3, 657.8],
                    [331.7, 657.8]]},
        {"kind": "room", "name": "158",
         "points": [[428.4, 608.2], [505.1, 608.2], [505.1, 657.8],
                    [428.4, 657.8]]},
        {"kind": "room", "name": "159",
         "points": [[331.7, 657.8], [394.4, 657.8], [394.4, 706.9],
                    [331.7, 706.9]]},
        {"kind": "room", "name": "160",
         "points": [[442.4, 657.8], [505.1, 657.8], [505.1, 706.9],
                    [442.4, 706.9]]},
        {"kind": "restroom",
         "points": [[441, 421], [506.7, 421], [506.7, 450.6], [482, 450.6],
                    [482, 441], [441, 441]]},
        {"kind": "escalator",
         "to": {"Lobby Level": [153.6, 310]},
         "points": [[149.1, 327.3], [153.6, 327.3], [153.6, 338],
                    [149.1, 338]]},
        {"kind": "escalator",
         "to": {"Lobby Level": [153.6, 310]},
         "points": [[153.6, 327.3], [158.2, 327.3], [158.2, 338],
                    [153.6, 338]]},
        {"kind": "escalator",
         "to": {"Lobby Level": [474, 310]},
         "points": [[469, 325], [473.9, 325], [473.9, 339.8], [469, 339.8]]},
        {"kind": "escalator",
         "to": {"Lobby Level": [474, 310]},
         "points": [[473.9, 325], [478.7, 325], [478.7, 339.8],
                    [473.9, 339.8]]},
        {"kind": "escalator",
         "to": {"Level 2": [117.7, 280]},
         "points": [[112.7, 294.5], [117.7, 294.5], [117.7, 310],
                    [112.7, 310]]},
        {"kind": "escalator",
         "to": {"Level 2": [117.7, 280]},
         "points": [[117.7, 294.5], [122.7, 294.5], [122.7, 310],
                    [117.7, 310]]},
        {"kind": "stairs",
         "points": [[129.4, 296.2], [134.2, 296.2], [134.2, 338],
                    [129.4, 338]]},
        {"kind": "stairs",
         "points": [[492.2, 306.9], [502.1, 306.9], [502.1, 339.8],
                    [492.2, 339.8]]},
        {"kind": "elevator",
         "points": [[74.4, 304.1], [84.2, 304.1], [84.2, 312.4],
                    [74.4, 312.4]]},
        {"kind": "elevator",
         "points": [[84.2, 304.1], [94.5, 304.1], [94.5, 312.4],
                    [84.2, 312.4]]},
        {"kind": "elevator",
         "points": [[529.6, 324.3], [539.8, 324.3], [539.8, 332.2],
                    [529.6, 332.2]]},
        {"kind": "elevator",
         "points": [[539.8, 324.3], [550.6, 324.3], [550.6, 332.2],
                    [539.8, 332.2]]},
    ]},
    {"building": "Moscone South", "floor": "Level 2",
     "floor_short": ["L2"],
     "align": {"west elevators": [41, 336],
               "east elevators": [677.4, 364.1]},
     "areas": [
        {"kind": "hall",
         "points": [[10, 200], [62, 200], [62, 202], [671, 202], [671, 232],
                    [762.8, 232], [762.8, 296], [655, 296], [655, 380],
                    [692.2, 380], [692.2, 345], [720, 345], [720, 403.3],
                    [655, 403.3], [655, 433], [62, 433], [62, 365],
                    [22.6, 365], [22.6, 350.5], [62, 350.5], [62, 232],
                    [10, 232]],
         "holes": [[[103.3, 239.3], [627.1, 239.3], [627.1, 403.3],
                     [103.3, 403.3]]]},
        {"kind": "room", "name": "201",
         "points": [[103.3, 239.3], [176, 239.3], [176, 320.9],
                    [103.3, 320.9]]},
        {"kind": "room", "name": "202",
         "points": [[176, 239.3], [218.8, 239.3], [218.8, 320.9],
                    [176, 320.9]]},
        {"kind": "room", "name": "203",
         "points": [[218.8, 239.3], [305.1, 239.3], [305.1, 320.9],
                    [218.8, 320.9]]},
        {"kind": "room", "name": "204",
         "points": [[305.1, 239.3], [347.8, 239.3], [347.8, 320.9],
                    [305.1, 320.9]]},
        {"kind": "room", "name": "205",
         "points": [[347.8, 239.3], [433.2, 239.3], [433.2, 320.9],
                    [347.8, 320.9]]},
        {"kind": "room", "name": "206",
         "points": [[433.2, 239.3], [475.8, 239.3], [475.8, 320.9],
                    [433.2, 320.9]]},
        {"kind": "room", "name": "207",
         "locations": ["Moscone South, Room 207/215 (Level 2)"],
         "points": [[475.8, 239.3], [561.1, 239.3], [561.1, 320.9],
                    [475.8, 320.9]]},
        {"kind": "room", "name": "208",
         "points": [[561.1, 239.3], [627.1, 239.3], [627.1, 320.9],
                    [561.1, 320.9]]},
        {"kind": "room", "name": "210",
         "points": [[176, 320.9], [218.8, 320.9], [218.8, 403.3],
                    [176, 403.3]]},
        {"kind": "room", "name": "211",
         "points": [[218.8, 320.9], [305.1, 320.9], [305.1, 403.3],
                    [218.8, 403.3]]},
        {"kind": "room", "name": "212",
         "points": [[305.1, 320.9], [347.8, 320.9], [347.8, 403.3],
                    [305.1, 403.3]]},
        {"kind": "room", "name": "213",
         "points": [[347.8, 320.9], [433.2, 320.9], [433.2, 403.3],
                    [347.8, 403.3]]},
        {"kind": "room", "name": "214",
         "points": [[433.2, 320.9], [475.8, 320.9], [475.8, 403.3],
                    [433.2, 403.3]]},
        {"kind": "room", "name": "215",
         "locations": ["Moscone South, Room 207/215 (Level 2)"],
         "points": [[475.8, 320.9], [561.1, 320.9], [561.1, 403.3],
                    [475.8, 403.3]]},
        {"kind": "room", "name": "209", "always": True,
         "points": [[103.3, 320.9], [176, 320.9], [176, 403.3],
                    [103.3, 403.3]]},
        {"kind": "room", "name": "216", "always": True,
         "points": [[561.1, 320.9], [627.1, 320.9], [627.1, 403.3],
                    [561.1, 403.3]]},
        {"kind": "escalator",
         "to": {"Upper Mezzanine": [89, 370]},
         "points": [[81.3, 272.9], [88.9, 272.9], [88.9, 350], [81.3, 350]]},
        {"kind": "escalator",
         "to": {"Upper Mezzanine": [89, 370]},
         "points": [[88.9, 272.9], [96.6, 272.9], [96.6, 350], [88.9, 350]]},
        {"kind": "escalator",
         "to": {"Level 3": [89, 340]},
         "points": [[82.1, 357], [88.9, 357], [88.9, 388], [82.1, 388]]},
        {"kind": "escalator",
         "to": {"Level 3": [89, 340]},
         "points": [[88.9, 357], [95.7, 357], [95.7, 388], [88.9, 388]]},
        {"kind": "escalator",
         "to": {"Lobby Level": [755, 251]},
         "points": [[664, 243.4], [740, 243.4], [740, 250.9], [664, 250.9]]},
        {"kind": "escalator",
         "to": {"Lobby Level": [755, 251]},
         "points": [[664, 250.9], [740, 250.9], [740, 258.4], [664, 258.4]]},
        {"kind": "escalator",
         "to": {"Level 3": [755, 269]},
         "points": [[664, 261.7], [740, 261.7], [740, 269.2], [664, 269.2]]},
        {"kind": "escalator",
         "to": {"Level 3": [755, 269]},
         "points": [[664, 269.2], [740, 269.2], [740, 276.7], [664, 276.7]]},
        {"kind": "elevator",
         "points": [[27, 338.9], [40.7, 338.9], [40.7, 350.5], [27, 350.5]]},
        {"kind": "elevator",
         "points": [[40.7, 338.9], [55.1, 338.9], [55.1, 350.5],
                    [40.7, 350.5]]},
        {"kind": "elevator",
         "points": [[662.7, 367.1], [677.1, 367.1], [677.1, 378.1],
                    [662.7, 378.1]]},
        {"kind": "elevator",
         "points": [[677.1, 367.1], [692.1, 367.1], [692.1, 378.1],
                    [677.1, 378.1]]},
        {"kind": "restroom", "who": "women",
         "points": [[13.5, 240], [62, 240], [62, 269], [13.5, 269]]},
        {"kind": "restroom", "who": "men",
         "points": [[13.5, 269], [62, 269], [62, 290], [13.5, 290]]},
        {"kind": "restroom", "who": "men",
         "points": [[694, 296], [714, 296], [714, 345], [694, 345]]},
        {"kind": "restroom", "who": "women",
         "points": [[714, 296], [752, 296], [752, 322], [714, 322]]},
    ]},
    {"building": "Moscone South", "floor": "Level 3",
     "floor_short": ["L3"],
     "align": {"west elevators": [29.1, 323.2],
               "east elevators": [669.4, 351.5]},
     "areas": [
        {"kind": "hall",
         "points": [[50, 218.3], [756.4, 218.3], [756.4, 288], [646, 288],
                    [646, 365.5], [685.3, 365.5], [685.3, 322], [712, 322],
                    [712, 388], [646, 388], [646, 413], [395, 413],
                    [395, 248.6], [92.3, 248.6], [92.3, 359.5], [50, 359.5],
                    [50, 358], [14.9, 358], [14.9, 337.7], [50, 337.7]],
         "holes": [[[420.5, 248.6], [610.6, 248.6], [610.6, 385.9],
                     [420.5, 385.9]]]},
        {"kind": "room", "name": "301",
         "points": [[92.3, 248.6], [165, 248.6], [165, 347.3],
                    [92.3, 347.3]]},
        {"kind": "room", "name": "302",
         "points": [[165, 248.6], [208, 248.6], [208, 347.3], [165, 347.3]]},
        {"kind": "room", "name": "303",
         "points": [[208, 248.6], [293.9, 248.6], [293.9, 347.3],
                    [208, 347.3]]},
        {"kind": "room", "name": "304",
         "points": [[293.9, 248.6], [357.6, 248.6], [357.6, 347.3],
                    [293.9, 347.3]]},
        {"kind": "room", "name": "305",
         "points": [[420.5, 248.6], [465.9, 248.6], [465.9, 293.5],
                    [420.5, 293.5]]},
        {"kind": "room", "name": "306",
         "points": [[465.9, 248.6], [508.9, 248.6], [508.9, 322.2],
                    [465.9, 322.2]]},
        {"kind": "room", "name": "307",
         "points": [[508.9, 248.6], [551.6, 248.6], [551.6, 322.2],
                    [508.9, 322.2]]},
        {"kind": "room", "name": "308",
         "points": [[551.6, 248.6], [610.6, 248.6], [610.6, 322.2],
                    [551.6, 322.2]]},
        {"kind": "room", "name": "311",
         "points": [[420.5, 351], [465.9, 351], [465.9, 385.9],
                    [420.5, 385.9]]},
        {"kind": "room", "name": "309", "always": True,
         "points": [[420.5, 293.5], [465.9, 293.5], [465.9, 322.2],
                    [420.5, 322.2]]},
        {"kind": "room", "name": "310", "always": True,
         "points": [[420.5, 322.2], [465.9, 322.2], [465.9, 351],
                    [420.5, 351]]},
        {"kind": "room", "name": "312",
         "points": [[465.9, 322.2], [508.9, 322.2], [508.9, 385.9],
                    [465.9, 385.9]]},
        {"kind": "room", "name": "313",
         "points": [[508.9, 322.2], [551.6, 322.2], [551.6, 385.9],
                    [508.9, 385.9]]},
        {"kind": "room", "name": "314",
         "points": [[551.6, 322.2], [610.6, 322.2], [610.6, 385.9],
                    [551.6, 385.9]]},
        {"kind": "escalator",
         "to": {"Level 2": [77.5, 360]},
         "points": [[69.7, 272.6], [77.4, 272.6], [77.4, 341.8],
                    [69.7, 341.8]]},
        {"kind": "escalator",
         "to": {"Level 2": [77.5, 360]},
         "points": [[77.4, 272.6], [85.5, 272.6], [85.5, 341.8],
                    [77.4, 341.8]]},
        {"kind": "escalator",
         "to": {"Level 2": [746, 236]},
         "points": [[659.8, 228.8], [731, 228.8], [731, 236], [659.8, 236]]},
        {"kind": "escalator",
         "to": {"Level 2": [746, 236]},
         "points": [[659.8, 236], [731, 236], [731, 244.2], [659.8, 244.2]]},
        {"kind": "escalator",
         "points": [[659.8, 250.3], [724.1, 250.3], [724.1, 257.5],
                    [659.8, 257.5]]},
        {"kind": "escalator",
         "points": [[659.8, 257.5], [724.1, 257.5], [724.1, 265.1],
                    [659.8, 265.1]]},
        {"kind": "elevator",
         "points": [[15, 326.1], [28.8, 326.1], [28.8, 337.8], [15, 337.8]]},
        {"kind": "elevator",
         "points": [[28.8, 326.1], [43.2, 326.1], [43.2, 337.8],
                    [28.8, 337.8]]},
        {"kind": "elevator",
         "points": [[654.6, 354.5], [669.1, 354.5], [669.1, 365.6],
                    [654.6, 365.6]]},
        {"kind": "elevator",
         "points": [[669.1, 354.5], [684.2, 354.5], [684.2, 365.6],
                    [669.1, 365.6]]},
        {"kind": "restroom",
         "points": [[6, 222], [50, 222], [50, 262], [6, 262]]},
        {"kind": "restroom",
         "points": [[359.5, 268], [395, 268], [395, 358], [359.5, 358]]},
        {"kind": "restroom", "who": "men",
         "points": [[686, 288], [707, 288], [707, 322], [686, 322]]},
        {"kind": "restroom", "who": "women",
         "points": [[707, 288], [745, 288], [745, 310], [707, 310]]},
    ]},
    {"building": "Moscone West", "floor": "Level 2",
     "floor_short": ["L2"],
     "areas": [
        {"kind": "hall",
         "points": [[127.4, 145.9], [556.1, 145.9], [556.1, 152],
                    [625, 152], [625, 20], [703, 20], [752, 240],
                    [768, 440], [745, 462], [625, 478], [625, 438.5],
                    [127.4, 438.5]],
         "holes": [[[180.7, 197.2], [567, 197.2], [567, 294.3],
                     [556.1, 294.3], [556.1, 310], [622, 310], [622, 400],
                     [556.1, 400], [556.1, 394.5], [180.7, 394.5]]]},
        {"kind": "room", "name": "2012",
         "points": [[136.2, 60.7], [180.7, 60.7], [180.7, 145.9],
                    [136.2, 145.9]]},
        {"kind": "room", "name": "2010",
         "points": [[180.7, 60.7], [242.8, 60.7], [242.8, 145.9],
                    [180.7, 145.9]]},
        {"kind": "room", "name": "2008",
         "points": [[242.8, 41], [304.6, 41], [304.6, 145.9],
                    [242.8, 145.9]]},
        {"kind": "room", "name": "2006",
         "points": [[304.6, 41], [366.7, 41], [366.7, 145.9],
                    [304.6, 145.9]]},
        {"kind": "room", "name": "2004",
         "points": [[366.7, 41], [428.9, 41], [428.9, 145.9],
                    [366.7, 145.9]]},
        {"kind": "room", "name": "2002",
         "points": [[428.9, 41], [490.9, 41], [490.9, 145.9],
                    [428.9, 145.9]]},
        {"kind": "room", "name": "2003",
         "points": [[428.9, 197.2], [490.9, 197.2], [490.9, 294.3],
                    [428.9, 294.3]]},
        {"kind": "room", "name": "2001",
         "points": [[490.9, 197.2], [567, 197.2], [567, 294.3],
                    [490.9, 294.3]]},
        {"kind": "room", "name": "2024",
         "points": [[180.7, 294.3], [242.8, 294.3], [242.8, 394.5],
                    [180.7, 394.5]]},
        {"kind": "room", "name": "2022",
         "points": [[242.8, 294.3], [304.6, 294.3], [304.6, 394.5],
                    [242.8, 394.5]]},
        {"kind": "room", "name": "2020",
         "points": [[304.6, 294.3], [366.7, 294.3], [366.7, 394.5],
                    [304.6, 394.5]]},
        {"kind": "room", "name": "2018",
         "points": [[366.7, 294.3], [428.9, 294.3], [428.9, 394.5],
                    [366.7, 394.5]]},
        {"kind": "room", "name": "2016",
         "points": [[428.9, 294.3], [490.9, 294.3], [490.9, 394.5],
                    [428.9, 394.5]]},
        {"kind": "room", "name": "2014",
         "points": [[490.9, 294.3], [556.1, 294.3], [556.1, 394.5],
                    [490.9, 394.5]]},
        {"kind": "room", "name": "2000", "always": True,
         "points": [[490.9, 60.7], [539.2, 60.7], [539.2, 145.9],
                    [490.9, 145.9]]},
        {"kind": "room", "name": "2011", "always": True,
         "points": [[180.7, 197.2], [242.8, 197.2], [242.8, 294.3],
                    [180.7, 294.3]]},
        {"kind": "room", "name": "2009", "always": True,
         "points": [[242.8, 197.2], [304.6, 197.2], [304.6, 294.3],
                    [242.8, 294.3]]},
        {"kind": "room", "name": "2007", "always": True,
         "points": [[304.6, 197.2], [366.7, 197.2], [366.7, 294.3],
                    [304.6, 294.3]]},
        {"kind": "room", "name": "2005", "always": True,
         "points": [[366.7, 197.2], [428.9, 197.2], [428.9, 294.3],
                    [366.7, 294.3]]},
        {"kind": "escalator",
         "points": [[707.2, 241], [714.4, 241], [714.4, 348.8],
                    [707.2, 348.8]]},
        {"kind": "escalator",
         "points": [[715.7, 241], [722.2, 241], [722.2, 348.8],
                    [715.7, 348.8]]},
        {"kind": "escalator",
         "points": [[724.2, 241], [731.3, 241], [731.3, 348.8],
                    [724.2, 348.8]]},
        {"kind": "escalator",
         "points": [[732.7, 241], [739.1, 241], [739.1, 348.8],
                    [732.7, 348.8]]},
        {"kind": "stairs",
         "points": [[664.1, 19.9], [695.2, 19.9], [695.2, 64.7],
                    [664.1, 64.7]]},
        {"kind": "elevator",
         "points": [[570, 343], [586.5, 343], [586.5, 371], [570, 371]]},
        {"kind": "elevator",
         "points": [[586.5, 343], [603, 343], [603, 371], [586.5, 371]]},
        {"kind": "restroom",
         "points": [[560.6, 85.3], [605.8, 85.3], [605.8, 150],
                    [560.6, 150]]},
        {"kind": "restroom",
         "points": [[58.9, 337.1], [126.2, 337.1], [126.2, 400.7],
                    [58.9, 400.7]]},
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
FOOTER = re.compile(r"\d+ of \d+ (BiOS|LASE|OPTO|Quantum West) Generated")
PAGENUM = re.compile(r"^\d{1,3}$")

# conference-level date+room line, e.g. "25 - 26 January 2025 | Moscone South..."
CONF_DTR = re.compile(r"^\d{1,2}(?:\s*-\s*\d{1,2})? (\w+) 2025 \|\s*(.+)$")
# session-level date • time-time | room
SESSION_DTR = re.compile(
    r"^(\d{1,2}) (\w+) 2025 • (\d{1,2}:\d{2}\s*[AP]M)\s*-\s*"
    r"(\d{1,2}:\d{2}\s*[AP]M)\s*\|\s*(.+)$")
# a session header line that itself carries the date/time on the SAME line,
# e.g. "POSTERS-WEDNESDAY 29 January 2025 • 6:00 PM -8:00 PM | Moscone West..."
HEADER_WITH_DTR = re.compile(
    r"^(.*?)\s+(\d{1,2}) (\w+) 2025 • (\d{1,2}:\d{2}\s*[AP]M)\s*-\s*"
    r"(\d{1,2}:\d{2}\s*[AP]M)\s*\|\s*(.+)$")
DAY = re.compile(r"^(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday) "
                 r"\d{1,2} \w+ 2025$")
TALK = re.compile(r"^(\d{4,5}-\w+)\s+•\s+(\d{1,2}:\d{2}\s*[AP]M)\s*-\s*"
                  r"(\d{1,2}:\d{2}\s*[AP]M)\s*$")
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


def _is_inst_ish(seg: str) -> bool:
    """A comma-segment that clearly belongs to an institution, not a person:
    carries an institution keyword, ends in 'lab', or is a lone token (an
    acronym or one-word company name)."""
    if INST_KW.search(seg) or re.search(r"lab$", seg, re.IGNORECASE):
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
    # Pull preceding institution-ish segments (a keyword-bearing tail such as a
    # "Univ. of <Place>" head, or a lab name) into the institution.
    while start - 1 >= 0 and _is_inst_ish(segs[start - 1]):
        start -= 1
    # A bare company-suffix head ("LLC", "Inc.", "S.L.") binds the one segment
    # before it (e.g. "<Company>, LLC" / "<Company>, S.L.").
    if SUFFIX.match(segs[start]) and start - 1 >= 0:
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
    block = re.sub(
        r"(\([A-Z][a-z][^)]*\))\s+"
        r"(?=(?:[A-ZÀ-Þ]\.\s*)+[A-ZÀ-Þ]|[A-ZÀ-Þ][A-Za-zà-ÿ'’-]+[-\s,])",
        r"\1; ", block)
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
    "Moscone Center": "Moscone", "InterContinental Hotel": "IC Hotel",
}


def _short_level(lvl: str) -> str:
    """Compact a floor/area descriptor: 'Level 1 Lobby'->'L1 Lobby',
    'Level 2'->'L2', '5th Floor'->'L5', 'Upper Mezz'->'Upper Mezz.', etc."""
    s = lvl.strip()
    m = re.match(r"(?i)^level\s+(\d+)(?:\s+lobby)?$", s)   # "Level 1 Lobby"->"L1"
    if m:
        return f"L{m.group(1)}"
    m = re.match(r"(?i)^(\d+)(?:st|nd|rd|th)\s+floor$", s)
    if m:
        return f"L{m.group(1)}"
    if re.match(r"(?i)^lower\s+mezz", s):
        return "L Mezz"
    if re.match(r"(?i)^upper\s+mezz", s):
        return "U Mezz"
    if re.match(r"(?i)^exhibit\s+level$", s):
        return "Exhibit"
    return s


def _short_location(loc: str) -> str:
    """Build the compact bubble location, e.g.
        'Moscone South, Room 151 (Upper Mezz)'  -> 'MS 151 (U Mezz)'
        'Moscone West, Room 2003 (Level 2)'     -> 'MW 2003 (L2)'
        'Moscone South, Room 101 (Level 1 Lobby)' -> 'MS 101 (L1)'
        'InterContinental Hotel, InterContinental Ballroom B (5th Floor)'
                                                -> 'IC Hotel, Ballroom B (L5)'
    Returns '' when there's nothing to shorten."""
    if not loc:
        return ""
    lvl = ""
    m = re.match(r"^(.*?)\s*\(([^()]*)\)\s*$", loc)
    if m:
        main, lvl = m.group(1).strip(), _short_level(m.group(2).strip())
    else:
        main = loc.strip()
    segs = [s.strip() for s in main.split(",") if s.strip()]
    if not segs:
        return ""
    bshort = _BLDG_SHORT.get(segs[0], segs[0])
    space = ", ".join(segs[1:])
    space = re.sub(r"(?i)^room\s+", "", space)        # "Room 151" -> "151"
    space = re.sub(r"(?i)^intercontinental\s+", "", space)  # de-dup ballroom prefix
    if bshort in ("MS", "MW", "MN") and re.fullmatch(r"[\d/]+[A-Za-z]?", space):
        core = f"{bshort} {space}"                      # "MS 151"
    elif space:
        core = f"{bshort}, {space}"                     # "IC Hotel, Ballroom B"
    else:
        core = bshort
    return core + (f" ({lvl})" if lvl else "")


def _clean_location(loc: str) -> str:
    """Tidy a room/location string. The source PDF occasionally mis-prints one
    (e.g. "Moscone West, Room 155 (Upper Mezz))" with a doubled ')'); collapse
    repeated parentheses and balance a stray trailing ')'."""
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
        is_poster = title.upper().startswith("POSTER")
        # strip a leading "SESSION N:" label from the displayed title; the final
        # display casing is applied in run() once acronyms have been learned.
        m = re.match(r"^SESSION\s+\w+:\s*(.+)$", title, re.IGNORECASE)
        disp_raw = _norm(m.group(1).strip() if m else title)
        start_ts = _to_iso(2025, month, day, start)
        end_ts = _to_iso(2025, month, day, end)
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
                   if location and _short_location(location) != location else {}),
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
                "start_ts": _to_iso(2025, month, day, tm.group(2)),
                "end_ts": _to_iso(2025, month, day, tm.group(3)),
                "_in_poster": sess["_is_poster"],
                "_session_color_default": self._session_default_talk_color(),
            }
            self.title_buf = []
            self.author_buf = []
            self.mode = "talk_title"
            return

        if s.startswith("Author(s):"):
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
        "session_types": _with_rgb(SESSION_TYPES),
        "talk_types": _with_rgb(TALK_TYPES),
        "sessions": sessions,
        "affiliation_sources": aff_sources,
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
        print("[fatal] run fetch_program_spiepw2025.py first.")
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
