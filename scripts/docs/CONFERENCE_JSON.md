# `conference_data.json` Input Format

`build_conference_app.py` turns a single data file, **`conference_data.json`**,
into a self-contained phone-friendly HTML app (`conference_app.html`). This
document describes everything that file needs to contain.

The builder does almost no conference-specific work. It expects your processor
to have already done all the hard parts (author/speaker resolution, presider
scraping, type classification, abstract rendering) and to bundle the result
into this one JSON file. The builder then only does two things: it shortens
affiliations, and it splices the data into the HTML template.

## Where the file goes

Put `conference_data.json` in the **same directory** as `build_conference_app.py`,
then run:

```
python build_conference_app.py
```

It writes `conference_app.html` next to itself. An optional
`build_affiliation_map.py` in the same directory is used to shorten
affiliations if present; without it the builder falls back to a keyword
heuristic.

## The schema is source-agnostic

Nothing in the schema names where a value came from. A completely different
conference with a completely different processor can emit the same shape and
get a working app. The keys below are the contract.

## Top-level shape

```json
{
  "conference_name": "CLEO 2026",
  "timezone": "America/New_York",
  "curator": { ... },
  "sessions": [
    { ..., "talks": [ ... ] }
  ],
  "session_types": [ ... ],
  "talk_types": [ ... ],
  "affiliation_sources": [ ... ]
}
```

| Key | Required | Purpose |
|-----|----------|---------|
| `conference_name` | Recommended | Page `<title>`, the "My Notes" export header, and the Sessions/Talks page headings (rendered as `"<name> Sessions"` / `"<name> Talks"`). Falls back to `"Conference"` if missing or empty. |
| `timezone` | Recommended | The time zone the program's times are in: the one the conference is held in, as an IANA name (`"America/Chicago"`, `"Europe/Zurich"`). See [Timestamps](#timestamps). |
| `curator` | Optional | Curator credit shown at the top of the About section, with the conference's name. Omit (or leave the name empty) to show the conference's name without one. |
| `sessions` | **Yes** | The list of sessions, in program order. Each session carries its own talks (see [`sessions[]`](#sessions)); there is no separate list of talks. |
| `session_types` | Optional | Type registry and colors for the Sessions tab. Built-in defaults used if absent. |
| `talk_types` | Optional | Type registry and colors for the Talks tab. Built-in defaults used if absent. |
| `affiliation_sources` | Optional | One flat, de-duplicated list of raw affiliation strings the affiliation shortener learns from. |
| `maps` | Optional | Mapped venue floors for the app's Map view: the curator's mapping, which the processor passes through from a constant. A floor either points into a floor plan in `data/` or carries its outlines. See [Venue maps](#venue-maps-optional). |
| `acronyms` | Optional | Map of `UPPERCASE -> canonical` acronym casings to preserve through the builder's ALL-CAPS title recasing. Use for acronym-only titles (e.g. single-word session/thrust names) that never appear mixed-case for the builder to learn. Entries override the learned/curated casings. The build prints a `[titles] check:` line listing short words of ALL-CAPS titles that the program's normally-cased text never uses as ordinary words; an acronym among them belongs here. |

## Timestamps

Every `start_ts` / `end_ts` is a string parsed directly by JavaScript's
`new Date(...)`, so use **ISO 8601** (e.g. `"2026-05-10T09:00:00"` or with an
offset `"2026-05-10T09:00:00-05:00"`). The day filter keys off the first 10
characters (`YYYY-MM-DD`), so that prefix must be a real calendar date.

Items with no timestamps still load (they are treated as undated and pass
through filters), but they will not sort or group by time, will not appear
under "Now", and cannot be hidden as "past".

### Whose clock the times are on

A program gives its times on the clock of the place the conference is held,
and so does this file: write each time as the program prints it, with no
offset. The app shows those times unchanged on every device. A talk the
program lists at 14:40 reads 14:40 for someone at the conference and for
someone looking in from another continent.

What depends on the viewer is "now": which items are under "Now", and which
have concluded. Give the conference's time zone in the top-level `timezone`,
as an IANA name, and the app works "now" out on the conference's clock,
whatever zone the device is set to (a laptop still on home time, say). On
such a device the About section also says that the times are the
conference's. A name carries the zone's daylight-saving rules with it, so use
one (`"America/Denver"`), not an abbreviation or a fixed offset.

Without `timezone` the app takes the device's own clock for the
conference's, which is right only on a device set to the conference's zone.
The builder says so when it builds.

A timestamp that does carry an offset names an instant, not a clock time.
With `timezone` set, the app turns it into the conference's clock time when
it loads; without it, the time shows in each viewer's own zone.

## Color tokens

Each session and talk carries a `color` token (e.g. `"blue"`, `"violet"`,
`"orange"`). That token does triple duty: it sets the accent color, it is the
id the Types panel filters on, and it maps to a human label via the type
registries. Any token works; unknown tokens render gray unless the registry
supplies RGB for them.

---

## `sessions[]`

A session is the structurally larger unit: it owns its talks, which are listed
inside it. Fields:

| Field | Required | Notes |
|-------|----------|-------|
| `code` | **Yes** | The **human-facing conference code** shown to users (e.g. `"AM1C"`). **Always emit the field.** Use the program's own code when it gives one; otherwise emit `""` and the builder **synthesizes** a label from the title (acronym, e.g. `"Quantum Information"` → `"QUIN"`). Do not make one up in the processor unless the curator asks for it. See [Codes](#codes). |
| `title` | **Yes** | Display title. A single trailing period is stripped automatically (an ellipsis `...` is kept). |
| `color` | **Yes** | Type/color token (see above). Drives accent and Types-panel filtering. |
| `tags` | Optional | Ordered list of labelled facts about the session — `{ "key", "value" }` pairs (see **Tags** below). Rendered in the detail header (as `Key: Value · …`) and searchable. |
| `start_ts` | Recommended | ISO start. Needed for time grouping, "Now", past-hiding, day filter. |
| `end_ts` | Recommended | ISO end. Needed to compute past/in-progress. |
| `location` | Optional | Room/venue. The **full** form, shown in the detail header. |
| `short_location` | Optional | Compact room/venue for the bubble chip in lists/search/schedule (e.g. `"MS 151 (U Mezz)"` for `"Moscone South, Room 151 (Upper Mezz)"`). When absent, bubbles fall back to `location`. Talks inherit their session's `short_location` unless they set their own. |
| `presider` | Optional | Presider name(s). Multiple separated by `;` or ` and `. |
| `presider_aff` | Optional | **RAW** presider affiliation string(s), `;`-separated and positionally aligned to `presider` names. The builder shortens these and may backfill missing ones from papers the presider authored. |
| `details` | Optional | Free-text **session description** or other helpful information about the session — e.g. a workshop/short-course abstract, an award's purpose, a social event's blurb, or logistics ("posters are A0 portrait; pins provided"). The app renders it as a dedicated **"Details"** section below the session (the way a talk's abstract is shown) and includes it in search. Prefer putting substantive prose here rather than cramming it into `tags`. Many sessions legitimately have none; supply it whenever the program offers a description worth surfacing. |
| `hidden` | Optional | `true` starts the session off hidden: it and its talks are left out of the lists until the user shows it again from the app's Hidden page. For events that only take up room, such as registration hours or a plain break. |
| `talks` | **Yes** | The session's talks, in program order — a list of talk objects (see [`talks[]`](#talks)), `[]` for a session with none. This is the order of the talk list inside a session detail. A talk the program lists in two sessions is written under each. |

The builder **adds** `presider_aff_short` and `presider_affs_short` (you do not
supply these). Sessions have no `withdrawn` flag.

### Tags

`tags` is an ordered list of labelled facts about a session — whatever extra
information you happen to have. Each entry is a `{ "key": ..., "value": ... }`
pair: `key` names what the fact is, `value` is the fact itself.

```json
"tags": [
  { "key": "Session Type", "value": "FS Oral" },
  { "key": "Session Topic", "value": "Fundamental Science 1" },
  { "key": "SPIE subconference", "value": "Quantum West" }
]
```

Common keys are **Format** (oral / poster / plenary / short course …) and
**Track** (the program track or theme), but anything goes — SPIE
subconference, symposium name, session chair, etc. Use whatever a given
conference actually provides; there is no fixed vocabulary.

The app renders the tags **in array order**, each as `Key: Value`, joined with
` · `. The example above shows as:

> Format: FS Oral · Track: Fundamental Science 1 · SPIE subconference: Quantum West

Put the most important tag first. Omit `tags` (or leave it empty) for sessions
with nothing extra to show.

### Minimal session

```json
{
  "code": "SM1A",
  "title": "Quantum Cascade Lasers and Frequency Combs I",
  "color": "violet",
  "tags": [
    { "key": "Format", "value": "Contributed Session" },
    { "key": "Track", "value": "Example Track" }
  ],
  "start_ts": "2026-05-10T09:00:00",
  "end_ts": "2026-05-10T11:00:00",
  "location": "Room 201",
  "presider": "Alex Rivera",
  "presider_aff": "Institute for Quantum Electronics, Example University, Springfield, Country",
  "talks": [
    { "code": "SM1A.1", "title": "Example talk title", ... },
    { "code": "SM1A.2", "title": "Another example talk title", ... }
  ]
}
```

---

## `talks[]`

A talk belongs to the session whose `talks` list it sits in; that placement is
the only link between the two. Every talk needs a session — a lone plenary or
keynote goes in a session of its own. Fields:

| Field | Required | Notes |
|-------|----------|-------|
| `code` | **Yes** | The **human-facing paper code** shown to users (e.g. `"AM1C.3"`, `"13292-1"`). Same rule as a session's `code`: always emit it — the program's own code, or `""` to have the builder synthesize `"<session code>.<position>"`; a processor-made code only when the curator asks for it. |
| `title` | **Yes** | Display title; trailing period stripped (ellipsis kept). |
| `color` | **Yes** | Type/color token. |
| `start_ts` / `end_ts` | Recommended | ISO times (same role as sessions; `end_ts` also drives "past"). |
| `number` | Optional | Talk/paper number. Build-time-only hint (the app no longer reads it; `code` carries the displayed code). |
| `location` | Optional | Room, if different from the session (full form). |
| `short_location` | Optional | Compact room for the bubble chip (see `short_location` under sessions). Usually omitted on talks so they inherit the session's. |
| `speaker` | Recommended | Presenting author's name; bolded in bylines and the author list. |
| `speaker_pos` | Optional | Integer index of the speaker in the author list (`0` = first). Helps the byline bold the right name when the name match is ambiguous. |
| `presenter` | Optional | Alternative presenter label if your data distinguishes it from `speaker`. |
| `first_author` / `last_author` | Recommended | Used to build the compact byline (`First ... Last`) on bubbles. |
| `authors` | Recommended | Ordered author list (see below). |
| `author_aliases` | Optional | Loose name forms (e.g. initials) kept **for search only**; never displayed. Used as a fallback author line when `authors` is absent. |
| `institutions` | Recommended | Numbered institution list (see below). |
| `institutions_may_dedup` | Optional | `true` lets the builder collapse duplicate institutions by short name and renumber. Only set this when authors carry no `insts` references to protect. |
| `abstract` | Optional | Abstract text. Literal `<sup> <sub> <i> <b> <em> <strong>` tags are rendered; everything else is escaped. |
| `paper` | Optional | The talk's full paper, given as a reference into a source PDF: `{ "file": "book.pdf", "pages": [first, last] }`. `file` is **relative to the conference's `data/` directory**; `pages` is a 1-based, inclusive page range. The builder slices those pages out at build time. See [Full paper attachments](#full-paper-attachments). |
| `status` | Optional | Shown as "Status: ..." unless it is `"sessioned"`. |
| `withdrawn` | Optional | `true` hides the talk by default (revealed by "Show concluded"). |
| `hidden` | Optional | `true` starts the talk off hidden, as for a session. Rarely needed: for a break or the like that the program lists as a row inside a session. |

The builder **adds** `inst_shorts`, `speaker_aff`, and `last_aff` (you do not
supply these).

### `authors[]`

Ordered list of author objects:

```json
"authors": [
  { "name": "Jordan Lee", "insts": [1] },
  { "name": "Sam Taylor",  "insts": [2] }
]
```

- `name`: display name.
- `insts`: the **explicit institution numbers** (the `n` values in
  `institutions`) this author belongs to. An empty list means "unknown / no
  structured affiliation". These are rendered as superscripts and must match
  the `n` values, **not** list positions.

### `institutions[]`

Numbered institution list:

```json
"institutions": [
  { "n": 1, "name": "Department of Electrical and Computer Engineering, Example University, Springfield, ST, Country", "alt_names": ["Example University"] },
  { "n": 2, "name": "Sample Research Lab, Metropolis, ST, Country", "alt_names": ["Sample Lab"] }
]
```

- `n`: the explicit number authors reference via `insts`. Numbering need not be
  `1..N` or contiguous; the app renders whatever `n` you give.
- `name`: the RAW long form (often a full department-prefixed address).
- `alt_names`: optional cleaner variants; the shortener tries these
  cleanest-first before the detailed `name`.

> **Why the numbers matter:** author `insts` point at institution `n` values.
> If you set `institutions_may_dedup: true`, the builder may renumber, so only
> enable it when no author depends on the original numbering.

### Minimal talk

```json
{
  "code": "SM1A.1",
  "title": "Example talk title",
  "color": "indigo",
  "number": "SM1A.1",
  "start_ts": "2026-05-10T09:00:00",
  "end_ts": "2026-05-10T09:15:00",
  "speaker": "Jordan Lee",
  "speaker_pos": 0,
  "first_author": "Jordan Lee",
  "last_author": "Casey Morgan",
  "authors": [
    { "name": "Jordan Lee", "insts": [1] },
    { "name": "Casey Morgan", "insts": [1] }
  ],
  "institutions": [
    { "n": 1, "name": "Department of Electrical and Computer Engineering, Example University, Springfield, ST, Country" }
  ],
  "abstract": "Example abstract text, demonstrating inline <i>italic</i> and subscript f<sub>rep</sub> markup ...",
  "status": "sessioned",
  "withdrawn": false
}
```

---

## `session_types[]` and `talk_types[]`

Each is a list of `{ id, label }` entries where **`id` is the color token**
the app filters and groups on, and `label` is what shows in the Types panel.
The order of the list is the order shown in that panel.

```json
"session_types": [
  { "id": "blue",   "label": "Applications & Technology" },
  { "id": "violet", "label": "Fundamental Science" },
  { "id": "orange", "label": "Other Sessions" }
],
"talk_types": [
  { "id": "indigo", "label": "Invited" },
  { "id": "rose",   "label": "Postdeadline" },
  { "id": "pink",   "label": "Contributed" }
]
```

If a token means different things in the two tabs (e.g. `orange` is "Other
Sessions" vs "Plenary & Tutorial"), the Search/union view shows both labels
joined with `/`.

### Custom colors (optional)

Any type entry may also carry RGB so a brand-new token gets real colors instead
of the gray fallback:

```json
{ "id": "sky", "label": "Comb Workshops",
  "fg": "#0284c7", "bg_light": "#e0f2fe", "bg_dark": "#0c2733" }
```

- `fg`: accent / left-border color.
- `bg_light`: bubble background in light mode.
- `bg_dark`: bubble background in dark mode.

Entries without RGB keep whatever the static CSS defines (or gray). If you omit
`session_types` / `talk_types` entirely, the builder uses its built-in defaults
(`blue/violet/emerald/amber/orange` for sessions; `orange/indigo/rose/teal/
slate/pink` for talks).

---

## `curator` (optional)

An optional credit shown in the About section of the app's Me page. The
section opens with the conference; when `curator` is present (and carries a
non-empty `name`), that block reads:

```
<conference_name> curated by
<name>, <affiliation>
<N> sessions, <M> talks
```

Without a curator it is the conference's name over the same count. Below it
come the app's name and author, then the license and copyright note.

The `<name>, <affiliation>` text links to `link` when one is supplied, and is
shown as plain (muted) text when it isn't.

```json
"curator": {
  "name": "Alex Rivera",
  "affiliation": "Example University",
  "link": "https://example.org/curator"
}
```

| Field | Required | Notes |
|-------|----------|-------|
| `name` | **Yes** (within the block) | Curator display name. If this is empty or the whole `curator` block is absent, no curator line is shown — the About section opens with the conference's name alone. |
| `affiliation` | Optional | Appended after the name as `"<name>, <affiliation>"`. Omitted (with its comma) when empty. |
| `link` | Optional | If present, the `"<name>, <affiliation>"` text becomes a link to this URL; otherwise it is plain text. |


---

## `affiliation_sources` (optional)

One flat, de-duplicated list of raw affiliation strings the affiliation
shortener learns from. The builder hands this list straight to
`build_affiliation_map.py`; you do not pre-shorten anything. Pool every raw
form you have — full multi-field address lines, presider affiliations, and bare
institution names all go in the same list. Split any `;`-joined lists yourself
so each entry is a single affiliation string.

```json
"affiliation_sources": [
  "Department of Electrical and Computer Engineering, Example University, Springfield, ST, Country",
  "Institute for Quantum Electronics, Example University, Springfield, Country",
  "Example University",
  "..."
]
```

The list is optional; supply whatever raw forms you have. Without it (or without
`build_affiliation_map.py`), the builder still works using a keyword heuristic
to shorten affiliations.

---

## Venue maps (optional)

A conference can ship a map of its venue. In the app, the room on a session or
talk detail page then becomes a link that opens a Map view: the room's floor,
with that room highlighted, the hallways around it, and the nearest restrooms,
stairs, elevators and entrances.

`maps` is a list of floors, each a list of mapped areas. A floor takes its
outlines from the venue's floor plan when the venue publishes a vector one:
it names the plan, a file the fetcher downloaded into `data/`, and each area
gives a point on it. The builder reads the outline the plan draws around each
point when it builds the app.

```json
"maps": [
  {
    "building": "Example Hotel",
    "floor": "Level 2",
    "plan": {"file": "venue_floor_plan.pdf", "page": 3},
    "areas": [
      {"kind": "room", "name": "Maple A", "at": [155, 150]},
      {"kind": "hall", "at": [300, 236]}
    ]
  }
]
```

Where there is no vector plan, the floor has no `plan` and each area carries
an outline the curator mapped by hand:

```json
      {"kind": "room", "name": "Maple A",
       "points": [[80, 90], [230, 90], [230, 210], [80, 210]]}
```

A floor may also give `align`, a few named points by which the builder lines
up the floors of one building, and `building_short` and `floor_short`,
shorter forms of its names for where the full ones do not fit. A staircase or
escalator may give `to`, the floor it leads to, and is then drawn with an
arrow that opens that floor. An elevator, when tapped, lists the floors of
the map it stops at: the builder finds them on floors that are lined up, and
an elevator may give `to`, a list of floor names, in their place.

Unlike the rest of the file, `maps` is not parsed out of `data/`. The curator
writes it once, in the processor, as a `VENUE_MAPS` constant, which the
processor writes out unchanged under `maps`. `VENUE_MAPS.md`, next to this
document, is the full spec: what to map, the two ways of mapping, the
coordinate conventions, every field, and how to check the result.

The link between the program and the map is the `location` string of each
session and talk. The builder matches those strings to the mapped rooms by
name, keeps only the rooms the program uses, and reports in its `[map]` log
lines any location it could not place. A location with no room on the map is
shown as plain text, as it always was.

---

## Full paper attachments

A talk's `paper` field references its full paper as a page range inside a source
PDF:

```json
"paper": { "file": "iqclsw2026-book-of-abstracts.pdf", "pages": [9, 11] }
```

- `file` — the source PDF, *relative to the conference's `data/` directory*
  (here, `conferences/<slug>/data/iqclsw2026-book-of-abstracts.pdf`). Usually
  one big book of papers shared by every talk; abstracts long enough to serve
  as papers count too — the app treats them interchangeably.
- `pages` — `[first, last]`, 1-based and **inclusive**. A single-page paper is
  `[n, n]`.

The processor's job is only to find each talk's page range in the source book
and record it (the layout differs per conference, the same way per-talk abstract
extraction does). It does **not** cut the PDF. The shared builder does the
slicing: it opens each distinct source PDF once, extracts each talk's page
range, and embeds the result.

When **any** talk's `paper.file` resolves to a file that exists on disk, the
build emits a second HTML output alongside the normal one:

- `<slug>_app.html` — the usual lightweight app (no embedded papers).
- `<slug>_app_papers.html` — the same app with every talk's sliced paper
  embedded as a base64 PDF blob. Each talk-detail page that has a paper shows a
  small document-icon button next to **Back** in the top bar; tapping it opens
  the paper (in a new tab on touch devices, same tab on desktop).

The `_papers` variant is sized for the embedded papers — tens of megabytes is
normal, hundreds for a large conference. Distribute the lightweight one to
people who only need the program; distribute the `_papers` one to people who
want the offline papers too.

The builder needs `pypdf` to slice the pages; if it isn't installed, the build
installs it automatically the first time a `_papers` build runs.

If no talk has a usable `paper`, only the lightweight HTML is produced and the
build behaves exactly as it did before this field existed.

---

## What you supply vs. what the builder adds

You provide everything above. The builder computes and injects these, so **do
not** put them in your JSON or they will be overwritten:

- Talks: `inst_shorts`, `speaker_aff`, `last_aff` (and a renumbered
  `institutions` if `institutions_may_dedup` is set).
- Sessions: `presider_aff_short`, `presider_affs_short` (plus backfilled
  `presider_aff` where it was missing and could be inferred).

## Codes

`code` is the label a user sees on a session or talk. Every session and every
talk **must carry the field**. What goes in it:

- **The program's own code**, copied as the program writes it, whenever the
  program gives the item one.
- **`""`** when it gives none. This is the default, not a gap to fill: the
  builder then makes the label — a title acronym for a session,
  `<session code>.<position>` for a talk.
- **A code the processor assigns — only when the curator asks for it.** A
  curator may decide that labels of their own read better than the builder's
  (for example numbering otherwise identical plenaries, or naming a poster by
  its session and board number). That is the curator's call; do not invent
  codes on your own initiative, and if you think one would help, ask. When
  asked, keep them short, unique within the conference, and in the style of
  the program's real codes.

Do not leave the field out; emit `""` instead.

## Quick checklist

- [ ] `conference_data.json` sits next to `build_conference_app.py`.
- [ ] Every talk is listed in the `talks` of the session it belongs to, in
      order; every session has a `talks` list, `[]` if it has none.
- [ ] There is no top-level `talks` list.
- [ ] Every session and talk has a `code` field, never omitted: the program's
      code, or `""`. A processor-made code only where the curator asked for it.
- [ ] Timestamps are ISO 8601 with a valid `YYYY-MM-DD` prefix.
- [ ] Every item has a `color` token, and your type registries label the tokens
      you actually use.
- [ ] Author `insts` numbers match `institutions[].n` values (unless
      `institutions_may_dedup` is `true`).
