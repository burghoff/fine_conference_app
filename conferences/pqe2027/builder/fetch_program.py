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

"""fetch_program.py — download the conference program source.

The conference's "Program" web page carries no program text of its own: it is
a page on a hosted site builder whose only content is an embedded PDF viewer,
and the PDF it shows is the whole program (a typeset, multi-page schedule plus
a poster list). The PDF's address is not in the page's HTML either — the site
builder's client script fetches a per-page JSON description from its asset
server and builds the viewer from that. So the download is a three-hop chain,
all plain HTTP (no browser needed):

  1. GET the Program page. Its HTML embeds the address of the asset server's
     "features" JSON for this very page. The page is only a stepping stone:
     it is held in memory and not saved.
  2. GET that JSON (saved as data/program_page.json). It holds the page's
     component tree, including the document viewer's `url`.
  3. GET the PDF at that `url` -> data/program.pdf (REQUIRED; the processor's
     only source of record).

One more file is downloaded, straight from the venue's own site: the venue's
floor plan (data/venue_floor_plan.pdf), a vector drawing the builder takes the
outlines of the app's venue map from. It is optional: if it can't be had, the
script says so and carries on, and the app is built without a map.

Only what the processor or the builder reads is left in data/: the two PDFs
and the page JSON.

If the chain breaks (the site changes its scaffolding, say), the script says
which hop failed and how to fetch the PDF by hand: open the Program page in a
browser, and save the PDF the embedded viewer shows as data/program.pdf.

Run directly:  python fetch_program.py   (or let make_app.py run it).
"""

from __future__ import annotations

import re
import sys
import urllib.request
from pathlib import Path

PROGRAM_URL = "https://www.pqeconference.com/program"

# data/ lives one level up from this script, in the conference's directory
# (the layout that make_app.py expects). The downloader writes here; the processor reads here.
SCRIPT_DIR = Path(__file__).resolve().parent
DATA_DIR = SCRIPT_DIR.parent / "data"
PAGE_JSON = DATA_DIR / "program_page.json"
PROGRAM_PDF = DATA_DIR / "program.pdf"
# The venue's floor plan, on the venue's own site. The processor's VENUE_MAPS
# says which pages and points of it make up the app's venue map.
VENUE_PLAN_URL = ("https://cms.snowbird.com/sites/default/files/2026-02/"
                  "the_cliff_lodge_group_sales_floorplan_26.pdf")
VENUE_PLAN_PDF = DATA_DIR / "venue_floor_plan.pdf"
# Files an earlier version of this downloader left in data/ that nothing
# reads. A successful run removes them.
LEFTOVERS = [DATA_DIR / "program.html"]

# A normal desktop UA. A realistic one is the safest default against any
# bot filter in front of the site.
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

MANUAL_HINT = (
    f"Open {PROGRAM_URL} in a browser; the page shows the program PDF in an\n"
    f"embedded viewer. Save that PDF as {PROGRAM_PDF} and re-run the build."
)


def _get(url: str, *, timeout: int = 60) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _fail(hop: str, detail: str) -> None:
    print(f"[fetch] ERROR: {hop}: {detail}", flush=True)
    print("[fetch] Manual fallback:", flush=True)
    for line in MANUAL_HINT.splitlines():
        print(f"[fetch]   {line}", flush=True)
    raise SystemExit(1)


# --- hop 1: the Program page --------------------------------------------------
def _page_json_url(page_html: str) -> str | None:
    """Find the asset-server JSON address for the Program page itself.

    The HTML lists one such address per module the client loads; each carries
    a `module=` and a `pageId=` query parameter. The page's own JSON file name
    is given separately next to its URL slug, so we match on that and take the
    "features" module (the one holding the component tree).
    """
    m = re.search(r'"pageUriSEO":"program","pageJsonFileName":"([^"]+)"',
                  page_html)
    page_file = m.group(1) if m else None

    candidates = re.findall(
        r'https://siteassets\.parastorage\.com/pages/pages/thunderbolt\?'
        r'[^"\'<>\s]*', page_html)
    # Only the ampersand entity needs undoing; a general unescape would eat
    # query parameters that happen to start like an entity name.
    candidates = [c.replace("&amp;", "&") for c in candidates]
    features = [c for c in candidates
                if re.search(r"module=[^&]*-features", c)]
    if page_file:
        for c in features:
            if page_file in c:
                return c
    # Fall back to any features URL that is not the master page's.
    for c in features:
        if "pageId=masterPage" not in c:
            return c
    return None


# --- hop 2: the page JSON -> the viewer's document URL ------------------------
PDF_URL_RE = re.compile(
    r'https?:(?:\\?/){2}[A-Za-z0-9.-]+\.(?:usrfiles|filesusr)\.com'
    r'(?:\\?/[^"\\\s]+)+\.pdf', re.IGNORECASE)


def _pdf_url(page_json: str) -> str | None:
    m = PDF_URL_RE.search(page_json)
    if not m:
        return None
    return m.group(0).replace("\\/", "/")


def fetch_venue_plan() -> None:
    """Download the venue's floor plan. The map is an extra, so a failure
    only warns, and a copy from an earlier run is left as it is."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    print(f"[fetch] downloading {VENUE_PLAN_URL}", flush=True)
    try:
        pdf = _get(VENUE_PLAN_URL, timeout=120)
    except Exception as e:
        print(f"[fetch] WARNING: could not download the venue floor plan "
              f"({e}); the app is built without a map unless "
              f"{VENUE_PLAN_PDF.name} is already in data/.", flush=True)
        return
    if not pdf.startswith(b"%PDF"):
        print("[fetch] WARNING: the venue floor plan's address did not return "
              "a PDF; the app is built without a map unless "
              f"{VENUE_PLAN_PDF.name} is already in data/.", flush=True)
        return
    VENUE_PLAN_PDF.write_bytes(pdf)
    print(f"[fetch] wrote {VENUE_PLAN_PDF.name} ({len(pdf):,} bytes)",
          flush=True)


def fetch() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    print(f"[fetch] downloading {PROGRAM_URL}", flush=True)
    try:
        page = _get(PROGRAM_URL)
    except Exception as e:  # network error, 404, etc.
        _fail("program page", f"could not download {PROGRAM_URL}: {e}")
    page_text = page.decode("utf-8", errors="replace")

    json_url = _page_json_url(page_text)
    if not json_url:
        _fail("program page", "no asset-server JSON address found in the HTML "
              "(the site's scaffolding may have changed).")
    print(f"[fetch] downloading page JSON ({json_url[:60]}…)", flush=True)
    try:
        page_json = _get(json_url)
    except Exception as e:
        _fail("page JSON", f"could not download {json_url}: {e}")
    PAGE_JSON.write_bytes(page_json)
    print(f"[fetch] wrote {PAGE_JSON.name} ({len(page_json):,} bytes)",
          flush=True)

    pdf_url = _pdf_url(page_json.decode("utf-8", errors="replace"))
    if not pdf_url:
        _fail("page JSON", "no PDF address found in the page description.")
    print(f"[fetch] downloading {pdf_url}", flush=True)
    try:
        pdf = _get(pdf_url, timeout=120)
    except Exception as e:
        _fail("program PDF", f"could not download {pdf_url}: {e}")
    if not pdf.startswith(b"%PDF"):
        _fail("program PDF", f"{pdf_url} did not return a PDF.")
    PROGRAM_PDF.write_bytes(pdf)
    print(f"[fetch] wrote {PROGRAM_PDF.name} ({len(pdf):,} bytes)", flush=True)
    for old in LEFTOVERS:
        if old.exists():
            old.unlink()
            print(f"[fetch] removed {old.name} (nothing reads it)", flush=True)
    fetch_venue_plan()
    print("[fetch] done.", flush=True)


if __name__ == "__main__":
    try:
        fetch()
    except KeyboardInterrupt:
        sys.exit(130)
