# AGENTS.md — Adding a new conference

This guide is for AI coding agents helping a user curate a new conference for
the Fine Conference App. Agentic coding is fine here: fetchers, processors,
and requirements manifests are mechanical glue around a conference-specific
source, and an agent can often do the bulk of the work after a short
conversation with the user.

Before you do anything else, internalize the rule below.

## The rule that matters most: no hardcoded conference content

**Conference content must never be hardcoded into any tracked source file.**
That includes the fetcher (`builder/fetch_program.py`), the processor
(`builder/process_program.py`), the requirements manifest, and any helper you
add. Specifically forbidden in source code:

- Paper titles and abstracts.
- Author names, speaker names, presider names, affiliations.
- Session titles, talk numbers, specific time slots, room names.
- Anything else from the program that you would not invent yourself.

All such content must be **extracted at runtime** from files in `data/`. The
processor reads those files when it runs; the fetcher (or the user) puts them
there. **Nothing of substance from the program goes into the Python source.**

This includes **comments, docstrings, and examples**. Do not paste a real paper
title, abstract, author name, or affiliation into a comment to illustrate a
parser — even a fragment, even "just as an example." Program text is copyrighted
wherever it lives, and a docstring in tracked source is just as public as a
string literal. When you need to show the shape of an input line in a comment,
use **invented placeholders** (`SESSION N: <SESSION TITLE>`, `Author(s): <Name>,
<Aff> (<Country>)`) — never a line copied from the actual program.

This is not a stylistic preference. Conference programs — titles, abstracts,
author lists — are typically copyrighted by the conference and its publisher.
Embedding any of that in tracked source code turns the repository into an
unlicensed redistribution of copyrighted material. Keep program content on the
user's machine, in `data/`, where it stays.

What IS fine in source code:
- The conference's short slug (e.g. `cleo2026`).
- Parsing format: CSS selectors, regex shapes, PDF layout heuristics, column
  names, header strings the source file itself uses — these describe FORMAT,
  not content.
- Generic type labels in a registry ("Invited", "Contributed", "Poster",
  "Plenary"). These are universal genre labels, not copyrighted content.
- **Hashed** identifiers of talks/sessions, when a one-off needs program facts
  that no source file carries — e.g. a poster day/board order that exists only on
  the printed program. A cryptographic hash of a title is opaque (it reveals no
  program text), so storing a *hashed* order in the tracked processor is fine and
  is preferable to a hand-authored `data/` file the user must supply and keep in
  sync. Store only the hashes (never the titles), the processor re-hashes parsed
  titles at runtime to look them up, and it should fall back gracefully when the
  table no longer matches. See
  `conferences/iqclsw2026/builder/process_program.py` (`POSTER_BOARD_ORDER` / `_poster_title_hash`) for the pattern.
- **The venue map.** A processor may carry the curator's mapping of the venue
  in a `VENUE_MAPS` constant: the venue's own names for its building, floors
  and rooms, and for each area either one point on the venue's floor plan (the
  builder takes the outline from the plan in `data/`) or, when the venue has
  no vector plan, a simplified outline drawn by the curator. The names
  describe the building, come from the venue's floor plan rather than from the
  program, and are what links the map to the program's locations. This is the
  only place a room name may be written; everywhere else, rooms are read from
  `data/` like the rest of the program. See "Optional: a venue map" below.
- The conference's display name — but PREFER deriving it at runtime from a
  source file (page title, PDF header, etc.) over hard-coding it. If a clean
  runtime source isn't available, a single obvious top-level constant near the
  top of the processor (e.g. `CONFERENCE_NAME = "..."`) is an acceptable
  fallback the user can review; keep it to that one place. It ends up as
  `conference_name` in the JSON output. (See "Keep platform and conference
  identity out of scripts" below.)
- The time zone the program's times are in, as a single top-level constant
  (e.g. `CONFERENCE_TIMEZONE = "America/Chicago"`). It ends up as `timezone`
  in the JSON output.

If you're tempted to write a fixture, mock, or "default" that contains program
content, stop. That belongs in `data/`, in a file the user supplies or the
fetcher downloads.

## Keep platform and conference identity out of scripts

Two related habits keep the tracked code clean of names it doesn't need.

**Never name a third-party platform or vendor — in comments OR in code.** The
sites a fetcher scrapes run on branded products (abstract-submission systems,
event-site hosts, bot-protection services, the JavaScript framework a planner
happens to use, …). Those trademarks have no business in this repo. Describe
them by ROLE, generically:

- the abstract/submission system or planner → "the conference planner"
- the publisher's schedule mirror → "the event-site schedule"
- a bot wall / CAPTCHA vendor → "the bot wall" / "bot protection"
- the planner's UI framework → "a legacy JavaScript app"

This applies to comments, docstrings, log/print strings, and identifiers
(variable, function, and constant names). The ONE exception is a **functional
URL** the fetcher must request — you obviously can't download without it, so the
host in a URL string stays. Everything else describing that host should be
generic.

**Avoid the conference's name in scripts; let the directory carry it.** The
subdirectory slug (e.g. `conferences/<slug>/`) is the one place the conference
is named, and that's enough — it scopes every file inside. In the scripts
themselves, prefer "the conference"/"the program" over the acronym+year, and
fetch the display name rather than hard-coding it (see the display-name bullet
above). A docstring may still reference the conference where genuinely needed
for clarity, but reach for the generic phrasing first.

Both rules are about the SOURCE you commit, not the data it produces: the
`conference_name`, vendor-hosted URLs, and program content all still flow
through at runtime — they just shouldn't be baked into tracked comments or
identifiers.

## Workflow for a new conference

1. **Pick a slug.** Lowercase conventional acronym plus year, e.g. `cleo2026`,
   `iqclsw2026`, `ecio2026`. The slug names the conference's directory and
   the app built into it, and nothing else:

   ```
   conferences/<slug>/
   |-- <slug>_app.html           the built app: the only file here
   |-- data/                     the downloaded program
   `-- builder/
       |-- fetch_program.py
       |-- process_program.py
       |-- data_requirements.txt
       `-- conference_data.json  written by the processor
   ```

   Everything you write goes in `builder/`, under these same names for every
   conference. `data/` and the app stay one level up, so that the app is the
   only file a person finds in the conference's directory.

   A conference the user wants kept out of the repository goes in
   `conferences/private/<slug>/` instead of `conferences/<slug>/`. That
   directory is gitignored; everything else is the same, and `make_app.py`
   finds the conference by its slug either way. Ask if it is not clear which
   the user wants.

2. **Ask the user where the program data lives.** Don't guess. Two paths:

   - **URL(s) the fetcher can download from.** Ask for the exact URL(s) of the
      program — the schedule HTML, abstract book PDF, CSV export, etc.
      Implement `builder/fetch_program.py` to download those into `data/`. If
      the source needs a login, see the login section below.

      **Explore the rest of the site, don't stop at the one URL the user
      gave.** A conference website usually spreads program content across
      several linked pages, and the user will rarely enumerate them all. When
      you're given a site, follow its own
      navigation and look for any page that carries programmatic information —
      a Program / Schedule / Agenda page, a Speakers / Invited Speakers /
      Plenaries page, an Events / Social Events overview, Short Courses /
      Tutorials / Workshops, Posters, an abstract book or proceedings link,
      etc. Fetch each such page into `data/` (one file per source) and fold
      whatever is relevant into `conference_data.json`: speaker pages often
      supply the presider/invited-speaker names and affiliations the schedule
      omits, events pages add non-talk sessions (receptions, ceremonies, lab
      tours), and so on. Prefer pulling this from the site over leaving the
      program incomplete. The same rules still apply — no program content in
      tracked source (it lives in `data/`), respect terms and any login
      wall, and skip pages that are purely marketing with no program substance.
      When in doubt about whether a page is worth including, ask the user.

   - **Manual files.** If automated download is not viable (no public URL,
      complex auth, terms of service that forbid scraping, etc.), the user
      drops files into `data/` themselves. Write a minimal
      `builder/fetch_program.py` that prints a clear "please supply
      `<filenames>` in `data/`" message and exits, and make
      `builder/data_requirements.txt` mark each input as required with a
      `manual:` field describing where the user obtains it.

   When unsure which path applies to a given file, ask the user explicitly.

   **Where the same content can be had more than one way, take the simpler
   source.** A program is often published several times over: as one program
   or abstract book PDF, as an export, and as a page per session or per talk,
   some of it open to anyone and some of it behind a login. Look at what is
   on offer before settling on one, and where two sources carry the same
   content:

   - **Prefer the one that takes fewer files.** One large PDF or export is
     better than hundreds of small pages. It is one request, not hundreds, so
     it is quicker, asks less of the site, and cannot stop halfway; and if
     the download ever breaks, it is one file for the user to save by hand.
   - **Prefer the one that needs no login.** A public source builds for
     anyone, with no account and no browser window to sign in through. Go to
     the login section below only for what cannot be had without one.

   Both are preferences between sources that are equally complete, not
   reasons to leave content out. If only the per-talk pages carry the
   abstracts, or only the signed-in schedule carries the rooms, use them, for
   those parts alone, and take the rest from the simpler source. When the
   choice costs something (a field only the heavier source has, say), tell
   the user what each source would give and let them choose.

   **Leave only inputs in `data/`.** When the fetcher finishes, `data/` holds
   the files the processor (or the builder, for attached papers) actually
   reads, and nothing else. Everything the fetcher needed only on the way
   there is its own business to tidy up before it exits:

   - A page fetched only to find the address of the real source is held in
     memory, not saved.
   - Partial downloads, scratch files and debug dumps are deleted.
   - A log is deleted when the run succeeds. It may be kept after a failed
     run, where it is the record of what went wrong.
   - If the processor stops reading a file, stop downloading it, and have the
     fetcher delete the copy an earlier run left behind.

   State the fetcher needs again next time, such as a browser profile that
   keeps the user logged in, is not an input and does not go in `data/`; keep
   it next to the script, in a directory of `builder/` that is gitignored. Every file left
   in `data/` gets a block in the manifest (next step), so a file with no
   block is a file that should not be there.

3. **Write `builder/data_requirements.txt`.** One `[file: <pattern>]` block per
   required input, with `required:`, `description:`, `produced_by:` (the
   fetcher script name, if any), and `manual:` (instructions for obtaining the
   file by hand) keys. `manual:` is what the user sees when a file is missing
   — make it specific (URL, page, click path). Above the blocks, beside
   `manual_steps_written:`, give `conference_name: <name>` (the same name as
   the program's `conference_name`) and `conference_dates: <first day> to
   <last day>` (ISO dates). They are what the builder's window lists a
   conference by before it has been built, and how it knows that one is
   still to come. See any existing conference's
   manifest, and `_parse_requirements()` in `make_app.py` for the
   canonical parser.

4. **Write `builder/process_program.py`.** Read the files in `data/`, parse
   them at runtime, and emit `conference_data.json` matching the schema in
   `scripts/docs/CONFERENCE_JSON.md`. Constraints:

   - Reads from `SCRIPT_DIR.parent / "data"`: the conference's `data/`, one
     level up from the processor's own directory.
   - Writes to `SCRIPT_DIR / "conference_data.json"`, beside itself.
   - Does no network access — the fetcher is the only place that touches the
     network.
   - Hardcodes no titles, abstracts, names, or other program content.
   - Writes each talk inside its session's `talks` list, in program order.
     There is no top-level `talks`.
   - Emits a `code` on every session and talk — never omits the field. Use the
     program's own code when it gives one, and `""` when it gives none (the
     builder labels the item). Do not invent a code unless the curator asks
     for one; if you think one would help, ask.
   - Assigns every session and talk a type from the standard taxonomy in
     [Standard session and talk types](#standard-session-and-talk-types) below.
     Do not invent new type names or colors — map the conference's real
     program onto the seven canonical types.
   - Names the time zone the program's times are in, as `timezone`. A program
     prints its times on the clock of the place the conference is held, so
     find out where that is (the program or the conference's site says) and
     give that place's zone as an IANA name in one top-level constant, e.g.
     `CONFERENCE_TIMEZONE = "Europe/Zurich"`. Write the times themselves as
     printed, with no offset. The app shows them unchanged everywhere and
     uses the zone to tell what "now" is on a device set to another one. If
     the program is on some other clock (an online meeting that prints UTC,
     say), name that. If you cannot tell where the conference is held, ask;
     do not guess.

5. **Verify with `make_app.py`.** From the repo root:

   ```bash
   python scripts/make_app.py <slug>
   ```

   This runs the full pipeline (fetch -> verify -> process -> build) and
   writes `conferences/<slug>/<slug>_app.html`. Open it in a browser and
   iterate on the processor until the program renders correctly.

   **Proofread the extracted content, don't just confirm it renders.** Parsing
   a PDF or HTML program almost always introduces some mangled text, and a page
   that lays out cleanly can still be full of garbled strings. After the
   processor runs, read through a representative spread of **session/talk
   titles, author lists, and affiliations** (across different days, session
   types, and source pages) and fix the processor until they are clean.

   **Prioritize the bubble.** The bubble — the card shown in the list,
   schedule, search, and session-expansion views — is by far the most
   user-facing surface, and most users never open the detail page. A bubble
   shows only three things: the **title**, the compact **byline** (`First …
   Last` author, with the speaker bolded), and the **short-location** chip. So
   garbled text there is what people actually see — check those first and most
   carefully. The full author list, affiliations, and abstract live on the
   detail page (still worth checking, but secondary). Watch for the usual
   extraction damage:

   - **ALL-CAPS titles:** the builder turns them into Title Case and learns
     how acronyms are written from the program's normally-cased text. An
     acronym that text never spells out comes out Capitalized like a word.
     The build's `[titles] check:` line lists the short words where that
     may have happened (most are names and plain words); give any that is
     an acronym its casing in the data's `acronyms` map.
   - **Titles:** leftover HTML entities (`&mu;`, `&amp;`), encoding mojibake
     (`Ã©` for `é`), hyphen-split words from line breaks (`broad- band`),
     missing or doubled spaces, stray markup/LaTeX, embedded newlines, and
     truncated or run-together titles.
   - **Authors:** names split or merged, initials mangled, diacritics dropped,
     the wrong person marked as speaker, or title/affiliation text leaking into
     the author list.
   - **Affiliations:** truncated, garbled, concatenated across authors, or
     attached to the wrong author.

   The builder normalizes some of this generically (HTML entities, ALL-CAPS
   titles, micrometre units, name casing, trailing punctuation), but it can
   only fix what it can recognize — anything source-specific (bad word splits,
   misattributed authors, dropped fields) must be corrected in the processor.
   When you spot an error class, fix its cause in the parser rather than the one
   instance, then re-run and re-check.

6. **Add the conference to the affiliation-map regression suite.** Once the
   processor is stable, register the new conference's affiliation strings with
   the regression harness at `scripts/tests/` so any future tweak to anchors
   or the fallback shortener can't silently change its canonical short names:

   ```bash
   python scripts/tests/add_affiliations.py conferences/<slug>/builder/conference_data.json
   pytest scripts/tests/test_affiliation_map.py
   ```

   The first command adds the conference's strings, each with its short name,
   to `scripts/tests/golden/affiliations.expected.txt` — the one file that
   holds every conference's `raw<TAB>short` lines and that the test rebuilds
   and compares. Eyeball the added lines (the file's diff) once to make sure
   the short names look right, then commit the file. Run the command again
   after any later change to the processor that changes its affiliation
   strings. See `scripts/tests/README.md` for the full workflow, including how
   `--update-golden` writes an `.expected.new` proposal when existing names
   would change so a human can review the diff before promoting it.

## Standard session and talk types

These seven types are the **recommended** taxonomy, and conferences should reuse
them wherever they fit — the whole point is that a "Poster" or "Plenary" means
the same thing (and looks the same) in every conference, so prefer mapping the
real program onto these rather than inventing per-conference labels or colors.

That said, the taxonomy is a recommendation, not a hard constraint. If a
conference has content that genuinely does not fit any of the seven, you may
carve out an additional type (with its own color token + RGB triple). Do so
sparingly and only when the standard types would misrepresent the program;
reusing an existing type is almost always the better call.

### The model

- **A talk is technical content.** Anything with technical substance is a talk,
  even a lone plenary or keynote — emit it as a talk inside a singleton session
  if it has no natural parent. Very rarely a non-technical item is a talk-row
  (e.g. a coffee break listed inside an oral session); type those `Event`.
- **A session is a container.** Either (a) a grouping of talks, or (b) a
  non-technical event (ceremony, social, gala, meal, break, tour, exhibition).
- **Talks match their parent session's type where one exists.** Poster talks sit
  in a Poster session, tutorial talks in a Tutorial session, etc. The standard
  oral grouping (`Technical`) is the exception: it holds `Invited` /
  `Contributed` talks, which have no session-level equivalent.
- **No ambiguous names.** Sharing a name across levels is fine (`Poster` session
  / `Poster` talk); two *similar-but-different* names is the worst case and is
  forbidden. That is why the oral grouping is `Technical`, not `Oral` (SPIE uses
  "Oral" as a talk genre, which would collide).
- **Adjournment is an end marker, not content.** A program line like "Adjourn",
  "Adjournment", "Workshop Adjourns", or "Session ends" is *not* a session or a
  talk — it only records *when* the enclosing session (or the whole conference)
  ends. Do not emit it as either; instead use its timestamp to set the
  enclosing session's `end_ts` (or to backfill the preceding item's `end_ts`),
  then drop it. The same goes for any pure "the room closes now" marker that
  carries no speaker, title, or content of its own.
- **A bare withdrawn/cancelled marker is not an item.** A line that carries only
  a status word — "Withdrawn", "Cancelled"/"Canceled", "(Cancelled)", "No show",
  or similar — with no title, speaker, or abstract of its own must NOT be emitted
  as a talk or a session. It only annotates the item it follows: drop the marker
  and, if the preceding talk/session is what it refers to, set that item's
  `withdrawn` flag. Emit a withdrawn/cancelled item ONLY when it actually carries
  content (a real title and/or author) — then keep it as that talk/session with
  `withdrawn: true`, which the app hides by default behind "Show concluded". In
  other words: content present → keep it, marked withdrawn; content absent → it's
  just a marker, so drop it (don't manufacture an empty "Cancelled" item).
- **Events that only take up room start off hidden.** Some of a program's
  non-technical rows are nothing an attendee plans around: the hours of the
  registration desk or of the exhibition, a coffee break or break (also one
  held among the exhibitors), a meal that is on your own (not provided by the
  conference). Keep them, since they are part of the program, but set `hidden:
  true` on each. The app then leaves them out of its lists from the first time
  it is opened and lists them on its Hidden page, where the user can show them
  again. Do not hide an event with something to go to: a reception, a banquet,
  a meal the conference provides, a poster session, a panel. When in doubt,
  leave it showing. The builder prints how many items start off hidden; check
  that number against the program.
- **Long-form event descriptions go in `details`; bare logistics do not.** When
  the program offers a genuine *description* of an event — a workshop/short-
  course abstract, an award's purpose, a social event's write-up — put that
  prose in the session's `details`. But do NOT put bare location/time logistics
  there (a one-liner of the shape "&lt;event&gt; will be held &lt;day&gt;
  &lt;start&gt;–&lt;end&gt; in &lt;venue&gt;"): that belongs in the usual fields
  — extract the venue into `location` and the times into `start_ts`/`end_ts`,
  and leave `details` for the substantive text (empty if, once the logistics
  sentence is removed, nothing of substance remains).

### The seven types

`id` is the color token; it is also the value each session/talk's `color` field
must carry. Ship the RGB triple for each token in the processor's
`COLOR_PALETTE` (see the CLEO processors) so the builder can synthesize the CSS.

| Type | `id` | fg | bg_light | bg_dark | Used by |
|------|------|------|----------|---------|---------|
| **Technical** | `blue` | `#2563eb` | `#e8efff` | `#1a233d` | sessions only — the default oral grouping |
| **Plenary** | `orange` | `#ea580c` | `#ffedd5` | `#3b1d0a` | sessions + talks (flagship lectures) |
| **Poster** | `teal` | `#0d9488` | `#d6f3ef` | `#102b27` | sessions + talks |
| **Tutorial** | `fuchsia` | `#c026d3` | `#fae8ff` | `#3a0f3f` | sessions + talks (didactic) |
| **Event** | `rose` | `#e11d48` | `#ffe1e8` | `#38161f` | sessions (+ rare talk-rows) — non-technical |
| **Invited** | `indigo` | `#4f46e5` | `#e6e4ff` | `#1d1a3d` | talks only |
| **Contributed** | `sky` | `#0284c7` | `#e0f2fe` | `#0c2a3d` | talks only |

So `SESSION_TYPES` = {Technical, Plenary, Poster, Tutorial, Event} (≤5) and
`TALK_TYPES` = {Invited, Contributed, Plenary, Poster, Tutorial, Event}.
`blue`/`indigo`/`sky` are a deliberate "blue family" — Technical sessions and the
Invited/Contributed talks inside them read as one coherent oral block.

### Mapping real program kinds onto the seven

Conference programs use many local labels. Fold them as follows; when in doubt,
ask "does this carry technical content?" (→ talk) and "is this just a container
or a non-technical event?" (→ session type).

| Real-world kind | Type |
|-----------------|------|
| Oral track, symposium, technical session, workshop *with named child talks* | `Technical` (session); talks inside are `Invited` / `Contributed` |
| Plenary lecture, keynote | `Plenary` (singleton session + the talk) |
| Invited oral talk, **industry talk** (solicited) | `Invited` |
| Contributed oral talk, **postdeadline** (late-breaking) | `Contributed` |
| Poster session, poster blitz, poster talk | `Poster` |
| Tutorial, **short course**, school lecture | `Tutorial` |
| Panel / discussion *with no named talks* | `Event` |
| Opening/closing ceremony, remarks, welcome reception, gala, banquet, networking, meal, coffee break, lab/city tour, registration, exhibition | `Event` |

### Folding decisions (do not reintroduce these as separate types)

- **Postdeadline → Contributed.** Late-breaking talks are Contributed; their
  sessions are Technical. No dedicated postdeadline color.
- **Industry talks → Invited.** They are solicited, so they read as Invited;
  there is no separate Industry type.
- **Short Course → Tutorial.** Short courses and tutorials are one didactic type.
- **Keynote → Plenary.** A keynote is a flagship singleton talk.
- **School / didactic lecture series → Tutorial**; the **research-talk grouping →
  Technical**. (Watch conferences like IQCLSW that label these "School" /
  "Workshop" — those local names must not leak into the types.)
- **Workshop / Panel → split by content:** if it has named child talks, it is a
  `Technical` session; if it is pure discussion with no talks, it is an `Event`.

## Optional: attaching full papers

A conference that ships a complete book of full papers — or whose long-form
abstracts read as papers in their own right — can attach each talk's paper to
the app. The processor's job is small: find each paper's page range in the
source book and record it. It does NOT cut the PDF — the builder does that.

1. **Find each paper's page range in the source book.** The processor reads the
   book (PDF, usually) and works out which pages belong to each talk — a
   title-font run at the top of a page is the usual paper boundary, so a paper
   spans `[its-start, next-start - 1]`. No file writing; you only need the page
   numbers.

2. **Record a reference on the talk.** Set
   `talk["paper"] = {"file": "<book>.pdf", "pages": [first, last]}` on every
   matched talk, where `file` is the source PDF's path *relative to `data/`* and
   `pages` is a 1-based, inclusive range (`[n, n]` for a single page). Omit the
   field on talks with no paper. See [Full paper attachments] in
   `scripts/docs/CONFERENCE_JSON.md` for the field's contract.

3. **`make_app.py` + the builder do the rest.** When at least one `paper.file`
   resolves to a file on disk, the builder produces a second output
   `<slug>_app_papers.html` alongside the normal `<slug>_app.html`. The
   `_papers` build opens each source PDF once, slices every talk's recorded page
   range (installing `pypdf` automatically if needed), base64-embeds the result,
   and renders a document-icon button on each talk's detail page that opens the
   paper (new tab on touch, same tab on desktop). No conference-specific code in
   the builder; matching is purely the `paper` reference.

The `_papers` HTML is the size of all the embedded papers combined — tens of MB
for a small workshop, hundreds for a big conference. Distribute the lightweight
HTML to people who only want the program; ship the `_papers` variant only to
audiences that want offline papers. Both files live in `conferences/<slug>/`.

Same content rules apply: don't paste any of the book's text into tracked
source — the source PDF stays under `data/`, on the user's machine, and the
processor records only filenames and page numbers.

[Full paper attachments]: docs/CONFERENCE_JSON.md#full-paper-attachments

## Optional: a venue map

The app can show where each room is. On a session or talk detail page the room
becomes a link that opens a Map view of that floor, with the room highlighted
among the hallways, restrooms, stairs, elevators and entrances around it.

The app cannot use the venue's floor plan as it comes: it needs a clean
outline for each room the program uses and for the circulation around them.
Mapping the venue is part of curation, and a job an agent can do. There are
two ways, and the venue's plan decides which:

- **The venue publishes a vector floor plan** (a PDF that zooms without
  blurring and draws its rooms as closed shapes). The fetcher downloads the
  plan into `data/`, and the processor's `VENUE_MAPS` constant names the plan
  and gives one point per area. The builder takes each outline from the plan's
  own drawing on every build, simplified. No outline is written into the
  repository. Use this way whenever the plan allows it.
- **There is no vector plan.** Map each area by hand from the plan there is
  (a picture, usually) and keep the outlines in `VENUE_MAPS` as polygons.
  These are approximate, which is all a picture allows.

Either way the processor writes `VENUE_MAPS` out unchanged as `maps` in
`conference_data.json`. There is no separate map file.

`scripts/docs/VENUE_MAPS.md` is the spec. Read it before mapping. In short:

1. Ask the user for the venue's floor plan, or for leave to look for one on
   the venue's site. Look for a vector PDF first.
2. Map only what the spec lists: the rooms that appear as a `location` in
   the program, the hallways that join them, restrooms, stairs, elevators,
   escalators and entrances. Rooms the conference does not use stay off the
   map unless the user asks for them; those the user asks for are marked
   `always`, and the app draws them plain.
3. With a vector plan: have the fetcher download it (an optional input with
   its own block in the manifest), read a point inside each area off the
   gridded plan that `scripts/venue_map_overlay.py` renders, and list every
   section of a divisible hall so it is cut along its dividers. Without one:
   read each area's corners off the gridded plan and write the polygons.
4. Run `scripts/venue_map_overlay.py` with `--map` to lay the result over the
   plan. Do not consider a floor done until the overlay shows every edge on a
   wall.
5. Where a building has several floors on the map and their plans allow it,
   give the floors `align` points (an elevator shaft, a stairwell, a corner
   that is the same on each) so the builder lines them up. Give `to` to the
   few stairs and escalators a person would take between floors of the map,
   with the direction the plans show; they are drawn with an arrow. Map each
   elevator on every floor it opens onto, in the same place: the app lists
   the floors an elevator stops at, which the builder takes from that.
6. Build (the processor has changed, so it is run again), and
   read the `[map]` lines: every program location that is a room at the venue
   should be on the map.

The plan itself stays out of the repository, like every other source file, and
nothing is copied from it into tracked source but the names and, for a plan
the builder reads, the points. A processor does not say where a hand-mapped
map was made from; the comment above `VENUE_MAPS` may list references, links
to plans of the venue. If no usable plan exists, say so and leave the map out.
Do not guess at geometry.

## Login-required sources

Look for a public source first (step 2 of the workflow): a login is for
content that cannot be had without one.

If the program lives behind a login, the fetcher can use Playwright with the
Chromium browser launched **headed** (i.e. `headless=False`) so the user can
sign in interactively in the visible browser window. After the user logs in,
the fetcher continues and downloads what it needs. Persist the storage state
between runs (Playwright's `storage_state` JSON) so the user does not have to
log in every build. The CLEO fetchers under `conferences/cleo2025/` and
`conferences/cleo2026/` demonstrate this pattern.

If automating login is too involved or fragile, fall back to the manual path:
instruct the user in `builder/data_requirements.txt` to log in themselves and
drop the downloaded files in `data/`.

## Recommend archiving the program pages

Conference websites do not last. Program pages are overwritten as the program
changes, and many sites are taken down or reused for the next edition within a
year or two. The copy in `data/` is local and untracked, so once the site
changes, nobody else can rebuild the app and the user cannot re-fetch what they
had.

When a conference's sources are public web pages, **recommend to the user that
they save each one to the Internet Archive's Wayback Machine**
(`https://web.archive.org/save`), and say which URLs: every page and file the
fetcher downloads. Suggest doing it again after a significant program update,
and once more after the conference ends, when the program is final.

- This is a recommendation to the user, not a step to run. Submitting a URL
  publishes a public copy, so do it yourself only if the user asks.
- It only works for pages anyone can open. Pages behind a login, or that the
  site blocks from archiving, cannot be saved this way; say so rather than
  trying to work around it.
- An archived snapshot can later stand in for a page that has gone. To fetch
  the original bytes of a snapshot (a PDF, say) rather than the archive's
  wrapped page, add `id_` after the timestamp in the snapshot URL:
  `https://web.archive.org/web/<timestamp>id_/<original URL>`.

## References

Read these before writing code:

- **`conferences/test2026/`** — Synthetic, PDF-only, minimal. The cleanest
  reference for what a small, clean conference looks like end to end. Start
  here. Its processor also carries a small venue map of a made-up building,
  drawn by hand.
- **`scripts/docs/CONFERENCE_JSON.md`** — The exact `conference_data.json` schema:
  every field, every constraint, what is required and what is optional. The
  processor's output MUST match this.
- **`scripts/docs/VENUE_MAPS.md`** — How to map a venue's floors for the
  optional Map view (see "Optional: a venue map").
- **`scripts/make_app.py`** — The orchestration contract. The module docstring
  lays out the directory layout, the file-naming conventions, the step-by-step
  flow, and the cache rules. Skim it before you write a fetcher or processor
  so you understand what `make_app.py` will expect to find.
- **`scripts/build_conference_app.py`** — The shared builder. You usually
  don't edit it; its top docstring documents what fields it reads from the
  JSON and how it derives the short forms the app renders.

Other examples, in rough order of complexity:

- **`conferences/iqclsw2026/`** — Small, HTML-based, no presiders, no per-talk
  abstracts.
- **`conferences/ecio2026/`** — An alternative pattern combining HTML and PDF
  sources.
- **`conferences/cleo2025/`, `conferences/cleo2026/`** — Larger, multi-source
  (PDF + official CSV + scraped HTML), with presider scraping. Use this
  complexity only if the conference genuinely needs it.

## Checklist before declaring "done"

- [ ] `python scripts/make_app.py <slug>` runs end-to-end without errors.
- [ ] `<slug>_app.html` opens in a browser and renders the program correctly,
      including session/talk lists, search, and detail pages.
- [ ] No paper titles, abstracts, author names, or session-specific content
      appears anywhere in `conferences/<slug>/builder/*.py` or the requirements
      manifest. Grep your own work if you are not sure.
- [ ] `builder/data_requirements.txt` lists every input file with a clear
      `manual:` instruction so a user with no familiarity with the conference
      can obtain the files themselves.
- [ ] After a successful fetch, `data/` holds only files the processor or
      builder reads, each with a block in the manifest: no stepping-stone
      pages, scratch files or logs.
- [ ] If using Playwright with login, the storage state persists between runs
      so re-runs do not require re-login.
- [ ] If the sources are public web pages, the user has been told which URLs to
      save to the Wayback Machine (see "Recommend archiving the program
      pages").
- [ ] The build prints `[time] program times are in <zone>`, and the zone is
      the one the conference is held in.
- [ ] The built app (`<slug>_app.html`) is the only file in
      `conferences/<slug>/`: everything else is in its `builder/` or its
      `data/`.
- [ ] The conference's affiliation strings are in
      `scripts/tests/golden/affiliations.expected.txt` (see Workflow step 6:
      `add_affiliations.py` reports nothing to add), and
      `pytest scripts/tests/test_affiliation_map.py` is green.
