# Venue maps: a spec for the curator

A conference can give its app a **Map view**. On a session or talk detail page
the room becomes a link; it opens a map of that room's floor with the room
highlighted, the hallways around it, and the nearest restrooms, stairs,
elevators and entrances. A picker switches between buildings and floors.

The app cannot use a floor plan as it comes: it needs a clean outline for each
room and for the circulation around it. There are two ways to give it those
outlines, chosen floor by floor.

1. **From the plan.** When the venue publishes its floor plan as a vector
   drawing, the fetcher downloads the plan and the curator only says where on
   it each area is, with one point per area. The builder takes the outlines
   from the plan's own drawing every time it builds the app. No outline is
   written down anywhere in the repository.
2. **By hand.** When there is no vector plan, the curator maps each area from
   whatever plan there is (a picture, usually) and keeps the outlines in the
   processor as polygons.

Use the first way whenever the plan allows it. It gives the venue's own exact
geometry without keeping a copy of the venue's drawing, and it takes a fraction
of the work. The second way is the fallback; outlines mapped from a picture are
approximate in any case.

This document says what to map, how each way works, and how to check the
result. The map is optional. A conference whose processor has no map builds
exactly as before.

## What goes on a map

One map per **floor of a building** that holds at least one room the program
uses. A venue with rooms on two levels has two maps; two buildings with one
level each also have two.

On each floor, map these and nothing else:

| Kind | What to map | In the app |
|------|---------------|------------|
| `room` | Each room the program uses, that is, each room that appears as a session or talk `location`. When the user asks for them, rooms the program never names as well, marked `always`: see "Rooms the conference does not use". | Blue, labelled; orange when it is the selected room. A room too small on screen for its name shows the last word of it alone (the `2` of `Maple 2`) when other rooms on the floor share the rest; one of those rooms, or the selected one, has the rest (`Maple`) on a line above. Any other name runs past its room, and is left out only where it would crowd another label or a symbol. A room marked `always` that the program does not use is plain instead: a neutral fill, a grey edge and a smaller grey name. |
| `hall` | The circulation that joins those rooms to each other and to everything below: corridors, foyers, lobbies. | Grey |
| `restroom` | The restrooms a person in those rooms would use. | Violet, with the figure of a woman or a man where the map says which it is, and both, with a bar between them, where it does not |
| `stairs`, `escalator` | The ones that open onto the mapped hallways. | Teal, drawn as steps: evenly spaced lines across the run. The app sets the spacing, the same for every staircase. One that gives `to` has an arrow down its middle to the floor it leads to. |
| `elevator` | The ones that open onto the mapped hallways. | Teal, with a symbol. Like a restroom's figure, the symbol is one size on screen at every zoom, until its outline is too small to hold it; from there it shrinks with the outline. It is never hidden. A tap on one that stops at other floors of the map lists them. |
| `entrance` | Where people come into this floor from outside the building. | Green marker |

Leave everything else off: offices, kitchens, storage, shops, restaurants,
guest rooms, terraces, service corridors. Doors, closets and wall recesses
are not shown either: a room is its plain outline, and a closet between two
rooms is part of one of them. They are not drawn greyed out or unlabelled.
They are simply not there, and the map shows blank ground in their place.

### Rooms the conference does not use

These are left off as well, unless the user asks for them. Do not add them on
your own. A user may want some on the map because people look for them (the
speaker ready room) or because they help a person find their way (the
numbered rooms either side of the ones in use, which the doors along a
corridor are signed with).

Map such a room like any other and mark it `always`. In the app it is plain
rather than blue, and its name comes last: it shows only once every room the
conference uses has its name on screen, which on a crowded floor means after
zooming in. A tap selects it like any other room.

Add the ones the user names and no more. Asked for "the rooms next to the
ones in use", map those that share a wall with a room in use or stand in the
same block, and stop there.

Two rules decide the edge cases.

- **A room is a unit the program names.** A hall that divides with movable
  walls is one room per section if the program ever names a section on its
  own, so that a location naming two sections highlights exactly those two. If
  the program only ever uses the whole hall, it is one room.
- **A hallway is mapped as far as it leads somewhere on the map.** Follow it
  from each room to the restrooms, the stairs and elevators, and the entrance.
  Stop where it only goes on to things that are not mapped.

## Where the mapping lives

In the conference's processor, as one constant named `VENUE_MAPS`, which the
processor writes out unchanged as the top-level `maps` of
`conference_data.json`. There is no separate map file.

A floor whose outlines come from the plan names the plan and gives a point for
each area:

```python
# The venue map (scripts/docs/VENUE_MAPS.md). Each area is a point on the
# venue's floor plan in data/; the builder takes its outline from the plan.
VENUE_MAPS = [
    {"building": "Example Hotel", "floor": "Level 2",
     "plan": {"file": "venue_floor_plan.pdf", "page": 3},
     "areas": [
        {"kind": "hall", "at": [300, 236]},
        {"kind": "room", "name": "Maple A", "at": [155, 150]},
        {"kind": "room", "name": "Maple B", "at": [305, 150]},
        {"kind": "restroom", "who": "women", "at": [425, 180]},
        {"kind": "restroom", "who": "men", "at": [455, 180]},
        {"kind": "stairs", "at": [495, 190]},
        {"kind": "entrance", "name": "Main Entrance", "at": [80, 236]},
    ]},
]
```

A floor mapped by hand carries the outlines themselves:

```python
# The venue map: the curator's mapping of the venue (scripts/docs/VENUE_MAPS.md).
# References: https://venue.example/floorplan.png
VENUE_MAPS = [
    {"building": "Example Hotel", "floor": "Level 2", "areas": [
        {"kind": "hall",
         "points": [[80, 210], [520, 210], [520, 262], [80, 262]]},
        {"kind": "room", "name": "Maple A",
         "points": [[80, 90], [230, 90], [230, 210], [80, 210]]},
        {"kind": "room", "name": "Maple B",
         "points": [[230, 90], [380, 90], [380, 210], [230, 210]]},
        {"kind": "restroom",
         "points": [[400, 150], [450, 150], [450, 210], [400, 210]]},
        {"kind": "stairs",
         "points": [[470, 170], [520, 170], [520, 210], [470, 210]]},
        {"kind": "entrance", "name": "Main Entrance", "at": [80, 236]},
    ]},
]
```

Either way, where the processor assembles its output:

```python
    if VENUE_MAPS:
        data["maps"] = VENUE_MAPS
```

Keep the constant a plain literal: lists, dicts, numbers and strings, with no
expressions or names. The overlay tool below reads it straight out of the
processor's source without running the processor.

This is the one place a processor may carry names it did not read from
`data/`. The building, floor and room names are the venue's. See "The rule
that matters most" in `scripts/AGENTS.md`.

| Field | On | Required | Meaning |
|-------|----|----------|---------|
| `building` | floor | Recommended | The building's name as the venue gives it. |
| `floor` | floor | Recommended | The floor's name as the venue signs it. The picker shows `<building> · <floor>`, in the order the floors are listed. A swipe up on the map, Page Down, or on a computer the up arrow beside the picker, goes to the next floor in that order; a column of marks at the side of the map shows which of them is on screen as a floor arrives, then fades. List a building's floors from the lowest up, so that swiping up goes upstairs. |
| `building_short` | floor | Optional | Shorter forms of the building's name, from the longest down, such as `["Example Htl", "Example"]`. The picker's bar shows `<building> · <floor>` in full where that fits and otherwise the longest of these that does; the list it opens always gives the full names. Give it once, on any one floor of the building. See "Names too long for the picker". |
| `floor_short` | floor | Optional | The same for the floor's name, such as `["Upper Mezz."]` or `["L2"]`. In the picker these are tried only after the building's name is at its shortest. They are also what the floor is called beside an arrow that leads to it: see "Arrows to other floors". |
| `plan` | floor | For outlines from the plan | `{"file": ..., "page": ...}`: the plan's file name in `data/` and the page this floor is drawn on, counting from 1. Optionally `"simplify"`, see "How much detail is kept", and for a plan that is a line drawing `"lines"`, `"close"`, `"ignore"` and `"gaps"`, see "A plan drawn in lines". |
| `straighten` | floor | Optional | `{"corners": [...], "size": [w, h]}`, for a floor drawn at a slant. See "A plan drawn at a slant". |
| `align` | floor | Optional | `{name: [x, y], ...}`: points that sit one above the other on the floors of a building, by which the builder lines those floors up. See "Lining floors up". |
| `areas` | floor | Yes | The mapped shapes. Order does not matter. |
| `kind` | area | Yes | One of the seven kinds in the table above. |
| `at` | area | On a floor with a `plan`; for an entrance | A single `[x, y]`. For an entrance, where its marker goes. For any other area on a floor with a `plan`, a point inside the area: the outline is taken from the plan there. |
| `points` | area | On a floor mapped by hand | The outline: `[[x, y], ...]`, three or more corners in order around the shape. Either direction. Do not repeat the first corner at the end. An area on a floor with a `plan` may give `points` too, and is then used as given. |
| `holes` | area | Optional | With `points`: outlines of enclosed parts that are not this area, such as a block of rooms a hallway runs all the way round. A list of rings, each like `points`. |
| `name` | area | Yes for a room | For a room, its name as the venue signs it. Optional elsewhere: a named hallway or entrance is labelled, an unnamed one is not. |
| `who` | restroom | Optional | `"women"` or `"men"`, as the plan or the door signs it. Leave it out for a restroom that is for anyone, or when the plan does not say. |
| `to` | stairs, escalator | Optional | The floor this run leads to, and which way: `{"<floor>": [x, y]}`. See "Arrows to other floors". |
| `to` | elevator | Optional | The other floors it stops at, as a list of names, where the builder does not find them itself. See "Elevators and their floors". |
| `locations` | room | Optional | Extra program `location` strings that mean this room, for the cases the matching rules below cannot reach. |
| `always` | room | Optional | `True` keeps the room on the map when no program `location` names it, drawn as a room the conference does not use. Without it, such a room is left off. |

## Names too long for the picker

The bar above the map names the floor on screen as `<building> · <floor>`. On
a phone it has room for about 40 characters; a longer name is cut off with an
ellipsis. Where a venue's names run longer, give the shorter forms to fall
back on:

```python
    {"building": "Example Hotel and Conference Center",
     "building_short": ["Example Hotel", "Example"],
     "floor": "Lower Level",
     "areas": [...]},
```

The bar shows the first of these that fits: the full name, then the building
at each shorter form in turn, then, with the building at its shortest, the
floor at each of its own. So list each from the longest down, and make the
last one short.

The shorter forms are yours to choose: what a person at the conference would
still recognise the building by. Drop words that every building shares or
that the city already says, abbreviate the city, and keep the word people
use for the place. Do not shorten a name that fits as it is.

## Coordinates

Use the **plan's own coordinates**: the PDF point for a PDF page, the pixel for
an image. `x` runs right and `y` runs **down**, from the top-left corner of the
page as it is displayed. Do not rescale, recentre or normalise; the app fits
each floor to the screen.

- Each floor has its own coordinate system. Floors need not line up with one
  another as they are written; see "Lining floors up" below for how the
  builder lines up the floors of one building.
- Keep the plan's orientation. People compare the app with the printed plan
  and with signs that were drawn the same way up.
- The builder rounds to one decimal place, so work in units in which a room is
  tens of units across. PDF points and image pixels both are.

`scripts/venue_map_overlay.py` renders a plan with a labelled grid in these
coordinates, for reading points off it:

```bash
# The whole page, then a close-up of the part that matters
python scripts/venue_map_overlay.py plan.pdf --page 2 --out survey.png
python scripts/venue_map_overlay.py plan.pdf --page 2 --crop 150 120 450 420 --scale 8
```

## Lining floors up

When a building has several floors on the map, line them up wherever the
plans allow it, so that paging from one floor to the next keeps the elevators,
stairwells and walls in place and only what differs changes.

Give each of those floors an `align` entry: the same few named points, each
where it falls on that floor's own plan.

```python
    {"building": "Example Hotel", "floor": "Level 1",
     "align": {"north elevators": [412, 96], "south stairs": [180, 388]},
     "areas": [...]},
    {"building": "Example Hotel", "floor": "Level 2",
     "align": {"north elevators": [431, 120], "south stairs": [203, 407]},
     "areas": [...]},
```

- Pick things that sit one above the other from floor to floor: the middle of
  an elevator shaft or a bank of them, a stairwell, a corner of the building,
  the end of a room that is the same on both floors.
- Two or three points, far apart, are enough. The names are yours and only
  have to match between floors.
- The first floor of the building that has `align` stays as it is. Each later
  one is moved and scaled, never turned, to bring its points onto the same
  points of the floors before it, and the app then shows those floors in one
  frame.
- A floor does not have to share a point with the first one, only with some
  floor listed before it. A mezzanine reached by one stair can be lined up by
  that stair with the floor next to it, while the other floors use the
  elevator shafts that run through them.
- The build log reports how well the points fit (`is lined up with ... to
  within N`, in plan units). Points that do not fit, more than 2% of the
  floor's size apart, leave the floor as it was, with a warning.
- Two points close together place a floor well but size it poorly. When that
  is all two floors share, check the result against something else the plans
  agree on, a scale bar or the size of an elevator car.

Do this only where it makes sense: floors of one building, drawn the same way
up, from plans exact enough to line up. Floors mapped by hand from separate
pictures often are not, and floors of different buildings never are; leave
`align` out there, and each floor is fitted to the screen on its own.

## Arrows to other floors

A staircase or escalator that joins two floors of the map can carry an arrow:
a line down the middle of the run, with its head past the last step, pointing
the way a person travels on it to reach the other floor. Zoomed in, the
floor's name stands at the head. A tap on the arrow, the run or the name opens
that floor.

```python
{"kind": "escalator", "at": [366, 306], "to": {"Lobby Level": [345, 330]}},
```

`to` names the floor as its own `floor` is written (`<building> · <floor>`
for a floor of another building) and gives a point, in this floor's
coordinates, somewhere past the end of the run that a person travels towards.
Only which end of the run the point is nearer to matters.

- **Mark few.** An arrow is for a run that leads to another floor of the map
  and that a person would take to get there. Where stairs stand beside an
  escalator to the same floor, mark one of them. Leave out fire stairs, back
  stairs, and anything that leads to a floor the map does not have. A floor
  with an arrow on every staircase tells nobody anything.
- **Take the direction from the plans, not from a guess.** Plans show it by an
  arrow or the word "up" on the run, by a break line across a flight that
  climbs away, by where a unit is labelled on each of the two floors, or by
  where the run sits on the next floor's plan. For an escalator it is the way
  the escalator runs: the end people board at, towards the end they leave
  from. If the plans do not settle it, leave the arrow off.
- **Lanes side by side share an arrow.** Give each lane of a pair of
  escalators the same `to`. The builder draws one arrow between runs that lie
  beside each other and lead the same way to the same floor.
- **A run that leads somewhere from each end** takes two entries, one per
  end, and gets a head at each. Two is the most a run can have.

The name at an arrow's head is the floor's short one: the first of its
`floor_short` forms that has a clear place there, on two lines where it has
somewhere to break. So give `floor_short` to every floor an arrow leads to,
one form or two, the last of them a few characters long ("Level 2" as
`["L2"]`, "Upper Mezzanine" as `["Upper Mezz."]`). A floor without any is
called by its full name, which takes more room and so shows only once the
map is zoomed in further.

The arrows are sized by the runs they lie on and grow and shrink with the
map. Where two runs meet end to end and their heads would touch, each head is
drawn at the end of its own run. There is nothing to style.

## Elevators and their floors

A tap on an elevator lists the floors of the map it stops at, the highest
first, and a tap on one of them opens that floor. The floor on screen is in
the list, greyed, so that it shows which floors are above and which below.

There is usually nothing to write for this. On floors that are lined up, the
builder takes an elevator to stop at every floor that has an elevator in the
same place, to within half a car. So map each elevator on every floor it
opens onto, with the same outline, and on no floor that it passes.

An elevator can also say where it stops:

```python
{"kind": "elevator", "at": [412, 96], "to": ["Lobby Level", "Level 2"]},
```

`to` lists the other floors, named as for an arrow, and takes the place of
what the builder would have found; an empty list gives the elevator no list
at all. It is for floors that are not lined up, and for a floor whose plan
draws the shaft a little off.

An elevator that stops at no other floor of the map is drawn the same and
does nothing when tapped.

## First: the rooms and the plan

1. **List the rooms.** Build the app once without a map and collect the
   distinct `location` strings from `conferences/<slug>/builder/conference_data.json`. That list
   decides which rooms, and so which floors, are mapped.
2. **Find the best plan.** Prefer the venue's own floor plan, and prefer a
   vector PDF over an image. A plan that zooms without blurring is vector.
3. **Decide the way.** A vector PDF that draws its rooms as closed shapes goes
   the first way. Anything else (a picture, a scan inside a PDF, a drawing of
   loose wall lines with no closed rooms) goes the second.

If there is no usable plan, or a room cannot be found on it, ask the user. Do
not sketch a room from a photograph or from memory. A map that sends someone
the wrong way is worse than no map.

## Outlines from the plan

### Fetch the plan

The plan is an input like any other. The conference's fetcher downloads it
into `data/` from the venue's site, and the manifest gets a block for it. Make
it `required: no` and let a failed download only warn: without the plan the
app builds without that floor's map, and says so. The plan is never committed.

### Place a point in each area

For every area but an entrance, give `at`: one point inside the area, read off
the gridded survey. The builder then takes, on each build:

- **The area the plan shows around the point**, as it looks on the page: the
  shape painted there, joined with the pieces of the same colour that overlap
  it, less whatever the plan paints over it afterwards. A plan often builds a
  room from several pieces, and keeps shapes that cannot be seen under others
  (the pockets of a folding wall, say); what is taken is what a person looking
  at the plan sees. Put the point on bare floor: not on a label, a symbol, a
  column or furniture, each of which may be a small shape of its own.
- **For a hall, that shape with holes** where the plan draws sizeable shapes
  inside it, such as a block of rooms the hall runs round.
- **For rooms that point into the same shape, a piece each.** Plans draw a
  divisible hall as one shape with a line where each movable wall goes. The
  shape is cut along the lines that separate the listed rooms, and each room
  gets the piece its point is in. So list **every section** on the plan's side
  of a divider, including sections the program never uses: an unused room
  costs nothing (the builder leaves it off the map) and without it its
  neighbour would get its floor space too. Two rooms with no line drawn between
  them come out with the same outline, and the build log says so.
- **For stairs and escalators, the stairwell if it has a shape of its own.**
  Where they are drawn only as a run of parallel strokes on the hall's floor,
  the box around that run is taken; put the point on the strokes.

An entrance keeps its `at` as the place of its marker. An area the plan does
not draw at all (stairs shown only by a symbol, say) can give `points`
instead, as on a floor mapped by hand.

### A plan drawn in lines

Some plans are line drawings: walls are strokes, nothing is painted, and a
room is only the white between its walls. Say so with `"lines": True` in
`plan`. An area's outline is then the space the lines enclose around its
point:

- **Walls** are every stroke and the edge of every painted shape, except
  what is painted white and painted shapes the size of a letter or symbol.
- **Symbols drawn in strokes are not walls either**: a drinking fountain, a
  column, a door's swing. They are told by being small (no bigger than a
  letter) and made of six or more strokes joined end to end, so they cut no
  notch into the hallway they stand in.
- **Walls drawn in pieces are joined.** A dashed wall, or one with a door
  left open, is closed where two pieces lie in one line with at most 18
  thousandths of the page's diagonal between them. `"gaps"` in `plan` sets
  another width, in plan units. The hatching of stairs and escalators is
  not joined to anything.
- **A space has to be enclosed.** One that runs out to the edge of the page
  is refused, and the build log says the plan's lines do not close around
  the point. Close it with a line of your own: `"close": [[[x, y], [x, y]],
  ...]` in `plan`, each a line from one point to another. Use it across the
  open mouth of a corridor, or where a label interrupts a dividing wall.
- **Lines that are not walls** split rooms they cross: a leader from a
  caption, a caption's box, the frame of a stand. Give `"ignore": [[x, y],
  ...]` in `plan`, a point on each. The line through the point is left out,
  with the lines joined to it end to end, so one point takes a whole box.
- **Rooms divided only by a tick** at each wall, as movable walls often are
  drawn, are cut along the line the ticks lie on.
- **Stairs and escalators** are the box around their hatching. Two
  escalators hatched side by side are one box: map them as one area.
- **A hall** is the space around its point, which stops at every line. Give
  one `hall` area for each space that people walk through.

Look at the overlay after every change: a line drawing fails by leaking, and
a room that has leaked into the hall is plain to see there.

### A plan drawn at a slant

A program book may draw floors as seen from above and to one side, so that
right angles on the floor are not right angles on the page. Give the floor
`straighten`, and the map is drawn square:

```python
"straighten": {"corners": [[346.9, 259.9], [421.9, 233.6], [496.5, 355.5]],
               "size": [173.4, 247.7]},
```

`corners` are three corners of something on the page that is a rectangle in
fact, such as a block of rooms: the two ends of its top side, left then
right, then the bottom end of its right side. `size` is that rectangle's
true width and height, in any unit; only their ratio is used. Take them from
a plan drawn square, or from the venue's dimensions.

Everything on the floor is still written in page coordinates, as it reads on
the survey: `at`, `points`, `to`, `align`, `close`, `ignore`. The builder
straightens them all. A floor with `straighten` and no `plan` is straightened
the same way. Floors that one page draws to the same slant take the same
entry. The overlay draws such a floor as it lies on the page.

### How much detail is kept

Outlines are simplified as they are taken, to about the detail of a map drawn
by hand, so that doors, closets and wall recesses do not show:

- Narrow slits and slivers are closed up.
- A narrow pocket between two mapped rooms or hallways, such as a closet or
  the thickness of a wall, is filled in. It goes to the neighbour whose corner
  or recess it fills. A hair-thin strip that runs off from a pocket, between
  two walls that just miss each other, is filled on its own, so that it does
  not show as a spike on the pocket's neighbour.
- A short recess or bump in an otherwise straight wall is flattened.
- A corner is dropped only when leaving it out hardly moves the outline.
  Dropping a real corner would turn the two walls that meet there into one
  slanted wall, which the plan does not have.

How narrow, short or slight counts is set by one tolerance: 0.6% of the size
of the mapped part of the floor. Pockets up to 3 times that wide are filled,
recesses up to 1.5 times that deep are flattened, and corners that move the
outline by less than a third of it are dropped. Corners that two sections of
a divided hall share are kept, so their walls stay shared. To keep more or
less, give `"simplify"` in `plan`, the tolerance in plan units; `0` keeps the
plan's outlines as they are.

### What it reads

PDF plans only. The drawing has to hold closed shapes (filled areas, or
outlines drawn closed), or with `"lines"` walls drawn as lines. Text and
pictures on the page are ignored. Some plans
hold the whole drawing twice, the second copy a hair's breadth from the first;
the first is used.

Reading a plan needs the `pdfminer.six` and `shapely` packages. The builder
installs them the first time a floor names a plan.

## Outlines by hand

Keep the plan itself out of the repository. Work on a copy in a scratch
directory.

1. **Survey.** Render each floor with the grid, crop into each room at a higher
   `--scale`, and read off the corners. Walls have thickness; run the outline
   along the middle of the wall.
2. **Write the polygons** into `VENUE_MAPS`, following the rules below. The
   comment above the constant may list references, links to plans of the
   venue, for whoever revises the map. It does not say which plan the map was
   made from, or how the plan was obtained.

- **Outline the room wall to wall,** as one simple polygon. Keep the corners
  that give the room its recognisable shape; drop door swings, columns,
  furniture, stages and small recesses. Most rooms need 4 to 12 corners.
  Edges are straight: follow a curved wall with a corner every 10 to 15
  degrees of arc.
- **Neighbours share corners exactly.** Two rooms either side of a wall, or a
  room and the hallway outside it, use the same coordinates along the shared
  edge, copied, not re-measured. Gaps and overlaps show as slivers when zoomed
  in.
- **Split divisible rooms on the divider lines,** with both sections using the
  divider's two end points.
- **The hallway is one polygon per connected stretch.** Run its edge along the
  walls of the rooms it serves. If it loops around something, give the outline
  of that something as a hole. Do not lay the hallway over a room.
- **Stairs, elevators, escalators and restrooms get their real footprint** when
  the plan shows one, and a small rectangle of about the right size where the
  plan shows only a symbol. Each is its own area; a bank of four elevators is
  four areas.
- **Map, do not copy.** The mapping holds your own simplified outlines and
  the venue's names for the building, its floors and the rooms. Take nothing
  else from the plan: no artwork, text labels, capacity tables, dimensions or
  logos. Put nothing else from the program in it either.

## Entrances

An entrance is a point on the edge of the hallway, at the door, on either kind
of floor. Name it if the venue does.

## Names and how rooms meet the program

A mapped room appears on the map only if the program uses it or it is marked
`always`. The builder
links each program `location` to rooms by name, after dropping case, accents,
anything in parentheses, and the words "the" and "room". It tries three rules
in order. With rooms named `Maple A`, `Maple B`, `Maple C` and `Harbor Hall`:

| Rule | Program location | Links to |
|------|------------------|----------|
| 1. The location is the room's name | `Maple A`, `Maple Room A`, `The Maple A (2nd floor)` | Maple A |
| 2. A shared name with a list of endings | `Maple A+B`, `Maple AB`, `Maples B & C` | those two |
| | `Maple A-C`, `Maple ABC`, or just `Maple` | all three |
| 3. The location ends with the room's name | `East Tower, Harbor Hall` | Harbor Hall |
| No rule fits | `Harbor Hall Foyer`, `Offsite` | nothing |

So name each room the way the venue signs it and let the rules do the rest.
Where the program calls a room something the rules cannot connect, list the
program's exact string under that room's `locations`:

```python
        {"kind": "room", "name": "Harbor Hall", "locations": ["Grand Salon"],
         "at": [230, 330]},
```

A location that links to several rooms highlights all of them. A location that
links to nothing stays plain text in the app, which is right for anything that
is not a room at the venue. If a foyer or lobby is itself a program location,
map it as a `room` with that name, in addition to the hallway.

## Checking the map

1. **Overlay each floor on its plan.** `--map` takes the processor and reads
   `VENUE_MAPS` from its source; `--floor` is the floor's position in the
   list, counting from 0.

   ```bash
   python scripts/venue_map_overlay.py conferences/<slug>/data/venue_floor_plan.pdf --floor 0 --map conferences/<slug>/builder/process_program.py
   ```

   For a floor with a `plan`, the tool works the outlines out from the plan
   exactly as the builder will, marks each area's point with a cross, and
   opens the page the floor names. Every edge should sit on a wall, shared
   walls should show a single line, and nothing should be covered that is
   not meant to be on the map. Areas are numbered by their position in `areas`, so a
   stray shape is easy to find. An outline that is far too small or too large
   means its point sits on the wrong shape: move the point and look again.

2. **Build and read the `[map]` lines.** Editing `VENUE_MAPS` changes the
   processor, so the next build runs it again:

   ```bash
   python scripts/make_app.py <slug>
   ```

   ```
   [map] 2 floor(s), 7 room(s); 7/7 program locations are on the map
   ```

   The count of rooms is followed by `(N not used by the program)` when some
   are there by `always`. A map with `to` on some of its stairs also prints
   `[map] N arrow(s) along stairs and escalators`: check N against the number
   you meant, counting a pair of lanes once. A map with elevators prints
   `[map] N of M elevator(s) stop at another floor of the map`: the ones left
   over should be those mapped on one floor only.

   - `not on the map: ...` lists program locations that linked to no room.
     Each one is either a room still to map, a name to add under
     `locations`, or something that is rightly not a room.
   - `note: room '...' matches no location in the program; left off the map`
     means a mapped room the program does not use, or a name that does not
     match. It is expected for a section listed only so that a divisible hall
     is cut. A room the user wants on the map all the same takes `always`.
     A floor left with no rooms is dropped as well.
   - `note: stairs on '...' leads to '...', which is not a floor on the map;
     no arrow` means a `to` whose name matches no floor. Write the name as
     that floor's `floor` has it. `note: elevator on '...' stops at '...',
     which is not a floor on the map` means the same of an elevator's `to`.
   - `WARNING: the plan ... is not in data/` means the fetcher has not
     downloaded the plan; that floor's areas are left off.
   - `WARNING: the plan draws nothing closed around ...` and
     `WARNING: the plan draws no dividing line between ...` name a point to
     move, or an area the plan does not draw and that needs `points`.
   - `WARNING: skipped ...` means a malformed area: an unknown `kind`, a room
     without a name, or an outline with fewer than three corners.

3. **Open the app.** For every room, open a session held there and tap the
   room: the right floor opens with the right room highlighted. Try a location
   that names several rooms. Step through every entry in the floor picker.
   On a building whose floors are lined up, page between them and watch that
   the elevators and stairs stay where they are. Zoom in on shared walls, and
   on the stairs and restrooms: the steps should
   run across each staircase, and each restroom should show the right figure.
   Tap each arrow: it should open the floor it names, and point the way the
   plans say that run is travelled.
   Tap an elevator of each bank on each floor: it should list the floors
   that bank stops at.
   Do it once on a phone, where the map is small and pinch-zoom matters.

## When the venue or program changes

Rooms are matched by name each time the app is built, so a program update needs
no change to the map unless it brings in a room that was never mapped. The
build log says so (`not on the map`). Add the room, and its floor if it is on a
new one, and check again.

A floor with a `plan` is rebuilt from whatever plan the fetcher last
downloaded. If the venue publishes a redrawn plan, the points may no longer
fall where they did: run the overlay check again after a download that changes
the plan.
