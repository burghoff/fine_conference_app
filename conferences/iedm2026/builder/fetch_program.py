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

"""fetch_program.py — download the conference program book.

The conference publishes its whole program as one PDF on its website: a
welcome letter, the topics of interest, a schedule-at-a-glance table, and
then the day-by-day program (tutorials, short courses, the keynote session,
every technical session with its papers' authors, affiliations and
abstracts, and the evening panel). That single file is the processor's only
source, so this downloader just fetches it into data/program.pdf.

If the conference's own address does not answer with a PDF (the file moves
between program revisions, say), a saved copy of the same file is tried. If
that fails too, the script prints how to fetch it by hand: open the
conference website's Program page, download the program PDF it links to, and
save it as data/program.pdf.

Run directly:  python fetch_program.py   (or let make_app.py run it).
"""

from __future__ import annotations

import sys
import urllib.request
from pathlib import Path

# The program book's address at the time of writing (a functional URL: the
# only place the host is named). When the organisers publish a revised
# book the file name changes; update this one constant.
PROGRAM_PDF_URL = (
    "https://ieee-iedm.org/wp-content/uploads/2026/11/2026_IEDM_Program_v3.pdf"
)

# A saved copy of that same file, tried when the address above does not
# answer with a PDF. The "id_" after the timestamp asks for the file's own
# bytes; without it the address answers with a page that shows the file.
PROGRAM_PDF_BACKUP_URL = (
    "https://web.archive.org/web/20261213003621id_/"
    "https://ieee-iedm.org/wp-content/uploads/2026/11/2026_IEDM_Program_v3.pdf"
)

SCRIPT_DIR = Path(__file__).resolve().parent
DATA_DIR = SCRIPT_DIR.parent / "data"
PROGRAM_PDF = DATA_DIR / "program.pdf"

# A normal desktop UA: the safest default against any bot filter in front of
# the site.
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

MANUAL_HINT = (
    "Open the conference website's Program page in a browser, download the\n"
    f"program book PDF it links to, and save it as {PROGRAM_PDF} .\n"
    "Then re-run the build."
)


def _fail(detail: str) -> None:
    print(f"[fetch] ERROR: {detail}", flush=True)
    print("[fetch] Manual fallback:", flush=True)
    for line in MANUAL_HINT.splitlines():
        print(f"[fetch]   {line}", flush=True)
    raise SystemExit(1)


def _download(url: str) -> tuple[bytes | None, str]:
    """The PDF at `url`, or None and why not."""
    print(f"[fetch] downloading {url}", flush=True)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            body = resp.read()
    except Exception as e:  # network error, 404, etc.
        return None, f"could not download the program PDF: {e}"
    if not body.startswith(b"%PDF"):
        return None, ("the download did not return a PDF (the address may "
                      "have moved).")
    return body, ""


def fetch() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    pdf, why = _download(PROGRAM_PDF_URL)
    if pdf is None:
        print(f"[fetch] {why}", flush=True)
        print("[fetch] trying the saved copy instead", flush=True)
        pdf, why = _download(PROGRAM_PDF_BACKUP_URL)
    if pdf is None:
        _fail(why)
    PROGRAM_PDF.write_bytes(pdf)
    print(f"[fetch] wrote {PROGRAM_PDF.name} ({len(pdf):,} bytes)", flush=True)
    print("[fetch] done.", flush=True)


if __name__ == "__main__":
    try:
        fetch()
    except KeyboardInterrupt:
        sys.exit(130)
