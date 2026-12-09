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

"""fetch_program_irmmwthz2026.py — download the conference program sources.

The conference site is a CMS-hosted site that renders its pages server-side
into ordinary HTML (no JavaScript is needed to see the content, and the server
is happy to answer a plain HTTP client that sends a normal browser User-Agent).

ONE SOURCE IS NOT DOWNLOADED, and must never be: the day-and-hall overview,
the full technical program and the processor's source of record. After the
conference the site stopped serving the program. The page's address still
answers, but with an empty page, so a download would replace the saved program
with nothing. The public web archive is no help: its only capture of the page,
from two months before the conference, predates the program and is empty too.
So this script never touches

  - data/overview_by_days_and_halls.html   (REQUIRED, MANUAL ONLY)

It only reports whether the file is there. Its "manual:" entry in
data_requirements_irmmwthz2026.txt says what will do in its place. KEEP A COPY
of that file somewhere safe; it cannot be downloaded again.

The other sources are still served and are downloaded as before, each
optional, each saved verbatim into data/ (one file per source):

  - social-program/               -> social_program.html: the social events
    (reception, dinner, banquet) with day, time, and venue.
  - student-workshop/             -> student_workshop.html: the pre-conference
    student workshop, a single-track day of hour-long lectures.
  - social-program/…-reviewers-reception/ -> reviewers_reception.html: a
    journal reviewers' reception (date, time, hall, admission note).
  - the public agenda             -> agenda.json. The program pages give no
    hall for the plenary and poster sessions; the conference's public agenda
    page does. That page is drawn by a script from a single JSON document,
    which is fetched here as it comes. The processor takes only the rooms
    from it.

The processor parses the files offline. Run directly:
python fetch_program_irmmwthz2026.py   (or let make_app.py run it for you).
"""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path

BASE_URL = "https://www.irmmw-thz.org/"

# data/ lives next to this script (the conference subdirectory layout that
# make_app.py expects). The downloader writes here; the processor reads here.
SCRIPT_DIR = Path(__file__).resolve().parent
DATA_DIR = SCRIPT_DIR / "data"
MANIFEST = SCRIPT_DIR / "data_requirements_irmmwthz2026.txt"

# The source of record. Supplied by hand, never downloaded (see the module
# docstring): fetch() reads this name only to report whether the file exists.
MANUAL_ONLY = "overview_by_days_and_halls.html"

# (url path, output filename) — optional enrichment pages (events + workshop).
SOURCES = [
    ("social-program/", "social_program.html"),
    ("student-workshop/", "student_workshop.html"),
    ("social-program/ieee-transactions-on-terahertz-science-and-technology-"
     "reviewers-reception/", "reviewers_reception.html"),
]

# The public agenda: the JSON document the conference's public agenda page
# loads to draw itself. The page and this address are open to anyone, with no
# login. Saved under AGENDA_FILE.
AGENDA_URL = ("https://whova.com/xems/apis/event_webpage/agenda/public/"
              "get_agendas/?event_id="
              "3Sm0WNEppTvXEdm9g11FWJOWb0pXDFk9gCkAtRhReRM%3D")
AGENDA_FILE = "agenda.json"

# A normal desktop UA. A realistic one is the safest default against any
# bot filter in front of the site.
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


def _download(url: str, out: Path) -> bool:
    """Fetch `url` into `out`. Returns True on success. Every source fetched
    here is optional, so a failure warns and leaves any earlier copy alone."""
    print(f"[fetch] downloading {url}", flush=True)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = resp.read()
    except Exception as e:  # network error, 404, etc.
        print(f"[fetch] WARNING: could not download {url}: {e} "
              "(optional — continuing.)", flush=True)
        return False

    if not data:
        print(f"[fetch] WARNING: {url} returned an empty response. "
              "(optional — continuing.)", flush=True)
        return False

    out.write_bytes(data)
    print(f"[fetch] wrote {out.name} ({len(data):,} bytes)", flush=True)
    return True


def _fetch_agenda() -> None:
    """Fetch the public agenda (optional). The reply is downloaded to a
    scratch file and kept only if it is the expected JSON, so an error page
    never lands in data/ and never replaces a good copy from an earlier run."""
    out = DATA_DIR / AGENDA_FILE
    part = DATA_DIR / (AGENDA_FILE + ".part")
    try:
        if not _download(AGENDA_URL, part):
            return
        try:
            doc = json.loads(part.read_text(encoding="utf-8"))
            days = doc["data"]["agenda"]
            ok = isinstance(days, list) and bool(days)
        except (ValueError, KeyError, TypeError):
            ok = False
        if not ok:
            print("[fetch] WARNING: the public agenda did not come back as the "
                  "expected JSON; not saved. (optional — continuing.)",
                  flush=True)
            return
        part.replace(out)
        print(f"[fetch] kept it as {out.name}", flush=True)
    finally:
        try:
            part.unlink()
        except OSError:
            pass


def fetch() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if (DATA_DIR / MANUAL_ONLY).is_file():
        print(f"[fetch] {MANUAL_ONLY} is present; it is supplied by hand and "
              "is not downloaded.", flush=True)
    else:
        print(f"[fetch] {MANUAL_ONLY} is MISSING. It is required and cannot "
              "be downloaded any more: see its \"manual:\" entry in "
              f"{MANIFEST.name}.", flush=True)
    for path, name in SOURCES:
        _download(BASE_URL + path, DATA_DIR / name)
    _fetch_agenda()
    print("[fetch] done.", flush=True)


if __name__ == "__main__":
    fetch()
