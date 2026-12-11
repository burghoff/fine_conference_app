#!/usr/bin/env python3
"""make_app_gui.py — a window for make_app.py.

    python scripts/make_app_gui.py

It lists the conferences make_app.py can build, the ones still to come first,
builds the ones selected and shows what make_app.py prints while it does. It
adds nothing to the build: a build here is

    python scripts/make_app.py <conference> [<conference> ...] <flags>

run as a child process, with --force-download on or off as the one option
says ("Update downloaded program"). --force-process is always off here:
make_app.py runs a processor again by itself when the processor or its data
has changed, which leaves the flag to the command line, for the rare case
that is neither. So whatever works on the command line works here.

The button with the two arrows, at the top right, updates the conference
builders: it fetches the conferences curated since this copy was made, and
newer versions of the ones it has, from the project on GitHub. Nothing is
fetched until it is pressed. See update_builders.py, which does the work and
says what it leaves alone.

Conferences that are over are hidden until "Show past conferences" is
ticked. What a conference is called and when it takes place are read from
the program make_app.py last built for it (builder/conference_data.json in
its directory: its name, and the first and the last time in it). One that has
not been built yet goes by the "conference_name:" and "conference_dates:"
lines of its builder/data_requirements.txt. One without a name there is listed by its
directory's name, and one without dates goes by the year in that name; such
a conference counts as past once that year is over.

Beside each conference the list says when its program was downloaded (the
newest of the files in its data/) and when its app was last built. Resting
the pointer on the update button says when the builders were last updated.

It needs only the standard library (tkinter). The part that works out what
to list (find_conferences and what it uses) does not touch tkinter, and is
what scripts/tests/test_make_app_gui.py tests.
"""

from __future__ import annotations

import datetime
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import webbrowser
from dataclasses import dataclass
from pathlib import Path

import make_app
import update_builders

try:
    import tkinter as tk
    from tkinter import font as tkfont
    from tkinter import messagebox, ttk
except ImportError:          # a Python built without Tk: main() says so
    tk = None

MAKE_APP = Path(make_app.__file__).resolve()
# What make_app.py puts in scripts/ for the length of a build and takes away
# again when the build ends. A build that is stopped cannot do that, so the
# window does (see App.finished).
STAGED = (make_app.SCRIPTS_DIR / make_app.DATA_JSON_NAME,
          make_app.SCRIPTS_DIR / make_app.BUILT_HTML_NAME)
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
          "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
TITLE = "The Fine Conference App Builder"
NEWLINE = chr(10)
# The files this window is made of. After an update that replaced one of
# them, the window has to be started again to run the new version.
OWN_FILES = ("scripts/make_app_gui.py", "scripts/make_app.py",
             "scripts/update_builders.py")
# Where the README says how to add a conference.
CURATION_URL = ("https://github.com/burghoff/fine_conference_app"
                "#curation-adding-a-new-conference")
# The window's icon: the built app's own (FAVICON_SVG in
# scripts/build_conference_app.py), drawn at three sizes and kept here as
# base64 PNG, since Tk does not read SVG.
ICON_PNGS = (
    # 16 px
    "iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAYAAAAf8/9hAAABQ0lEQVR42qWSPUhCYRSG"
    "n3O7NxUuhosYISkkUjhEU9QQETQ5RkbQLkUQ1NJSS2Ph0BrUUJBTjk1liw1FNEmBQS0R"
    "4uBQRil+DRL518Vu73Lg+973Oef7EQWSnmURIQ6EAQNrlYGcgr3JJAk5j7ECJLCndU0p"
    "4jbDKIjrQKB+UTOcuEOjbQOVtyKvT7f1BJ8ugqPBJRpmcISBhR3ymSSl5zsAuj29mP4I"
    "NxvjP1bBoTd3qX6WeEnv1wCXSQpXJ992hpaPWqbS2h9ONdSewQk0w0F2d75DQJOCM5tU"
    "yx9t93SroHdsDjMwjMsXqt35XwH5zDGF6xRdThPNcFEtv3cIEGmoD4drvzbR+KdaAIbb"
    "iz+6SjF7gScyRd/0kiVAzmI8CvTb+sqKe00UB3bHF0jpKLYBpxKioggj1i+DooKQQ3GK"
    "YusLl5VXDqR4WLIAAAAASUVORK5CYII=",
    # 32 px
    "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAYAAABzenr0AAACd0lEQVR42u2XT0iTcRjH"
    "P7+f79w7Q9lMp9vFMiRQkw4dFoFtCUpeCgqjIIsIOwedu4YnIQiMvHVRItIgDKNUuhQk"
    "DcUVQSozB7O0N2zadO7XRddWMt3Y3l16Tr8/X57n+36f5/fyPIIkGz2LXVm5CXhQHBUC"
    "JzkwpVhE4AfeiCg9vkGM7TuxvRi7wOk49Alwk0dTEJJw3TvAcILAqw7ahOA5JpqAdu8A"
    "w+L1JRyxGNMIXGYSUBDS4xyRsU2umB18SwF3VNIpAQ+FM49UBSSgwKMJqNkNqDtrqW7u"
    "zDiAERjHCIymS0ONthdH0qJT7HBRUl2HvcEHwPqPMKsLH3fEl7jqKHa4CQ51pyUAsCcC"
    "qwsBPj24ge6sxXP3MwDfJ1/w4d7lHfEVx87QeGuQIn3f7h+Xj9x+e/eUX4uzSIutMARA"
    "ERzqpshasitSy8yvSlrG00JDL++z9P5ZjhUQImkp/ynU5odr6JUHE2fR5S95TEGSGgCV"
    "xzuQFp3o0nxGbrJOgcVehb3em9i7W7pQmxuoeCyPBJJSUN7USnlTa8p1fH0tYyGzVmB5"
    "coTg4J3E/sC529jrT+aZQJICG0YYIzCW2Ac1K/YGH0KzomLRPbuUWT9DUotweXKEr28f"
    "Yyndb44Cfz9DUEz3nM84BXn6E/4nkOMaKLa7cJ64iGOrFwBwNLZwuKuPyEIAIzDOz9mJ"
    "7AgoCAuoSgeylFag2cpYmZlgZSY1kGYrw1Z1KCsCCsKaUPgRtKUDRuaniMxP5b4zVvgl"
    "4C9gCfglkl7Un1nNxJbYQNIrff3MCcU10+MLrvr6mZMA3kc8EdCuIGTGSCag/dQAQynT"
    "caHG898Szcw/BN7qAwAAAABJRU5ErkJggg==",
    # 64 px
    "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAYAAACqaXHeAAAEXElEQVR42u2bW0xcVRSG"
    "v30YGKaUop3CFGxt01uIeCnG1GpEmKmaKElrbAuSgkajbU2MbyY+aIJ9kRcbX3wwMaRJ"
    "+8ClNmJStcbA0CZN2hgtNhlikaYSbmMbCiEwMMAsHxgKyJyWzoVyZvM/nZlzzp6z/vWv"
    "tdeafbZiEWh+kz0IrylhlyjyAJeCDJYRBEYAvxJ6gUsKzpY00HKv+5TZiZYSbOTwnig+"
    "U5CHBSHQC3yu/NS6vUwuigCpxvC2UwYcA7aTBBC4ZsCnxfWcViB3JaC5jDIFJ1A4SCKI"
    "MIpQ4WnkB1MCmst5A2hUYJCEEAghVHgaaFhAQOtBnggpLiWb5yOwEEB43t3IFQh7Wqox"
    "phR1SW/8tMsdGJyU6mnbDQCvj8NK8Rj64HGvj8MAquUgq1FcR5GtEQGI8G/aGNsM4IBu"
    "xgMoRc6Enf0GihJ0hWK3IbBZV/sF8g2UvgQA6w2E9VoToBR2bVOAIssWzwG3VHzBo/s+"
    "WTIDWg/ZkalgTGPEtea3r92wpB5Msa+KXQUt5fPbw1iR7tpKunMjdudGHsovInfP+wuu"
    "8V84RcDfeV/jpmW5yHv56LzvLh7NIzjYF9Pz2uLtlTF/J2Nh44K3e00JGPjz3H2P/fCT"
    "r+BwbZmVbxwUYKm2t/vs8fkhkObQi4A+by2TgeHZh0/TTAGhYIC+X7+ZQ4BmCgDo/ukr"
    "JBSK2yxgOQLGB3q4dflM3BRgS+TDznhqYS8eimncjhMf0fPL14x0+5Y3AcowTErQ2IQX"
    "HOyLef5f9iGw68t2SuqEdc+8ntDfSSgBImLSh9+9+MzY9BSrHskHIOD/27oEKBV55U2Z"
    "r8gBkPvi23Pk3m9hBUSZBF0vHLpzPDF8y8IKiCIJOgtLSc3KAWBqfCThucb2IHKAq6iS"
    "NTuei0zAzldn758YtzYBZjnAVVQZE4GWCYFEEWidEDBJgp2nPmb4+m8m6qgi1/1u2D0p"
    "Fg8BkyQ40nWVQZ/XtNafIcBITbd2CEQzDQb6OxhqPx8mwG5tAqLtBXqbv71znJq5Tr9S"
    "2H/hJJOjQ9MErMmx8CxgNo0tYnrraqph0NdK6uq1yZcEF9MOdzXV0NVUo3cdsBRYIWCF"
    "gBUCVghYIUBnJKQOSM/eTMaGApxPl0Y8n737ALZMJ2M3bzB28x+Ct3seXMsdz/cDtlUd"
    "J++lI1EtWwf8nXTUfshA289LGwIixO1/J0fu9qjX7B2uraRmOpfUeBGGVHM5NxRs0jH+"
    "RfjLAPrRF/2Gkun35nWEUlwxEL7XWAF1CqClnN+BQq3iH9o89ew0wp+OaSd/oRrm7BnS"
    "SQUz3p9XCgu8gxDQwPpASoiqBb2Ap542hLeS3PMhUVQWN3I1YjPkbuS0hNgnwmgyep4Q"
    "ez31nJmXCyJd27qfwikbdQp2JInnrwFlnnraFtUOF3/HH8pPgcCR8AZkqxrei/CB8lMQ"
    "yXhTBfwf3jLcAqXAs8t++zz0IFw04MfiBs7f677/AOhWZu2Ac4L2AAAAAElFTkSuQmCC",
)
# The update button's icon, two arrows going round, at the sizes that suit
# the usual display scalings (its height in pixels: base64 PNG).
SYNC_PNGS = {
    20: (
        "iVBORw0KGgoAAAANSUhEUgAAABQAAAAUCAYAAACNiR0NAAADC0lEQVR42q1VTWgdVRT+"
        "zj0zkykVRJRQaNykKBoRlaCLMLyZ957RXUuQWblyJRQL4qa6cRg36q5g69pNV4MEwY08"
        "eJkbBiGFUAWJYuPDRQV5WEIXpZOZd+9xkRmYxCSl4F0NM2fOz3e+77uEU04cxzydTqn7"
        "bn5+XrIsM3ickySJAkCnhFATc/T5vz/FccxtB4PB4A0R6YnIBQAgoj+IaHM8Ht8CgDAM"
        "Ha317FCl45L1er3XmPlLpdSq53mHClZVBWvtCMAnGxsb24PB4LwxZk1rfR0A0dFkURRd"
        "Ukrd9Dzv7P7+/l0RWQfwcxP2ChGt+b6/UJZlKSIfArgCgPM8fzFJEkUtZmma2l6v97Lj"
        "OFvMfKau6+uz2ezToij2uh0Oh8OnjTFXiegjpRQTEWaz2W95nr8EwDrd8Ynomuu6Z8qy"
        "/FprfaXFqbNhlWXZvSAIvvU8731jjEtELoBzQRA8WRTFHnVwe933/VtVVe25rvvsysrK"
        "w52dHWoX1EwhYRhecl13XSkFYwxEBNZaEZHntda7KssyC0BZa3dF5CKA90aj0QMA6PIt"
        "TVMBIAB+Msa8XVXVx8aYdWvtHWYmAAs4iWvLy8vu4uKibYrJaZwNw9Bn5kVm/mc0Gh2o"
        "YHV1dd4Y84wxZqK1Lh/Be4rjWE0mE7W9vV0f/eg03FpyHGeDiO5EUfQLgC0ium2t/V1r"
        "/WczSdupLC0tSZZldb/fv8jMpizLH4uiuA9AWsncNcaIUuo5Zl7zPO8LZv4BwKuNtA7x"
        "tZnqrIh8o5T6npkvALBxHB/wMAiCpxzHmRDREyJSK6XqqqreKopiK45jbzqd2jZhK7Uw"
        "DG/4vn+5LMux1vrNJEkoTdMDHhZFcT+Kor+Z+QURcay1nuM47wyHw90sy+51MWqKf+a6"
        "7uW6rh82apF2wdSqJIqiXwEYAF8R0TXf9/2yLI+V3tzc3EJVVQ+ste/mef5d11CoBTwM"
        "ww+YeX08Hv/V7/eXAXx+mjkYY65ubm7e7iY7loddS3qUfR1NdqKpPqbB4kQ//D+ugH8B"
        "coSs/TvfaWoAAAAASUVORK5CYII="),
    24: (
        "iVBORw0KGgoAAAANSUhEUgAAABgAAAAYCAYAAADgdz34AAAD2ElEQVR42q2WX2gcVRTG"
        "v3PunWQj+xKFrRr895BC1reuQiA4MztEbLPigzA+iX3TgiBF9HnZ5xYrRSEIUvrqgC9G"
        "2xLZzKwGFjR9jMUi1YoFF/yDDGbdO/ceH7oDSZrYNPW+zcyd373n3PN95xIOPqjdbhMA"
        "dDodASD4HwYFQaAB0D18owOR4zhW259brda07/uzvu/Ptlqt6X3m3gGn/eBJktggCKpK"
        "qZMAXhaRuog8BABE9BsRbQL41Fp7McuyvNFoeBsbGwYA5ufnp/r9/taeC5Rw3/eXlFLv"
        "K6VmmRkiAuccAICZQURwzsFa+72IvJ2m6edBEFSY+RNr7bler7cWx7HSe8HDMHyDmZeZ"
        "GUVROACXReQSEV0HgKIoZonoBIDjnucdtdauhGH4DoCwUqm8uLW19TEADAYD0nvAX2Dm"
        "ZSJCURQ/ENHra2tr3V2BXgHwQRRFzxtjzhHRnFLqrHMOxhjrnHuinFguQEmSuEaj8QCA"
        "ZWaGtfaGMSZaX1+/GcexGgwGVKvVpNxZnufU7XZXfd9/1/O8FWvtSEREaz1JRI8CQJ7n"
        "tyMIgkBlWVZUq9U3JyYmnjTGGGvtyfX19Zv1en0iSZLR9u23223udDrSbDZfAnDBWivj"
        "8xQRcUQ0AwDValUYAMIwdON/Hwbwp3Mu7fV6XwVBoDc3N0e7K6/T6UgQBEcAvAVAM7Py"
        "PM/TWk8yM4vIYyV3exUxABdF0REAutvt3hq/30+xBEDm5+cfrFQqc0R0TESeYeZnrbWm"
        "VqsdS5LE3k1odBj1R1E0s0OocRyrKIpmDgvcrfo7lDyukqtKKc859w0RfSsiV4fD4Xf9"
        "fv/3Mh3/xVhcXHyEiIrV1dVBmW4A4Ha7zeNc/aG1nlNKvaa1Ps/MX09NTd1oNptfjg+U"
        "9oowCAIFQIwxF4joWhiGZwC4drvNAMBpmvLYX352zrmiKP4xxhjnnAVQADifZdmvY6ve"
        "EUW9Xp/Isqzwff85pVQEYFpEBgBQcnWe54TbBfwLEXFZOUopMsa82uv1LjUaDS9NU4nj"
        "mEqh1Wo1SZJktLCw8LhS6iIz69Fo9GOe5x8CoCzLLADoarUq4wVuiYhl5klmhnPOMfOZ"
        "KIqKbre7ulfym81mJCIfMfNTYyM8tbGx8XdpO9utAsz8k+d5qiiKFWttysxntdZPG2Mu"
        "h2G4w+xEZJaITojIca01O+fgnDuVpumV7XAA0KW/OOf+Gg6Hn4nIK1mWDcMwvCYi72mt"
        "jzLzkogs7WPX1621p3u93he74Tv6wfYmUTaPe2k4e8Hvqo1DtMyDwe+z6R/iBnAf15Z/"
        "AekfHAY1SCVuAAAAAElFTkSuQmCC"),
    32: (
        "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"),
    40: (
        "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"
        "3yfgDyzafwDbgrKCvOez5wAAAABJRU5ErkJggg=="),
}


# -----------------------------------------------------------------------------
# What there is to build. Nothing here uses tkinter.
# -----------------------------------------------------------------------------
@dataclass
class Conference:
    slug: str                               # its directory's name
    folder: Path
    private: bool = False                   # under conferences/private/
    name: str = ""                          # from its program, once built
    start: datetime.date | None = None      # first and last day, likewise
    end: datetime.date | None = None
    year: int | None = None                 # from the directory's name
    downloaded: datetime.datetime | None = None   # its program, into data/
    built: datetime.datetime | None = None  # when its app was last built

    @property
    def app(self) -> Path:
        return self.folder / f"{self.slug}_app.html"


_TIMES = re.compile(rb'"(?:start|end)_ts"\s*:\s*"(\d{4})-(\d{2})-(\d{2})')
_NAME = re.compile(rb'"conference_name"\s*:\s*("(?:[^"\\]|\\.)*")')


def read_program(path: Path) -> tuple:
    """The conference's name and its first and last day, out of the JSON
    make_app.py keeps for it: (name, start, end), each None where the file
    does not say. The file is searched, not parsed: a large program is tens
    of megabytes, and this runs for every conference when the window opens."""
    try:
        raw = path.read_bytes()
    except OSError:
        return None, None, None
    name = None
    found = _NAME.search(raw)
    if found:
        try:
            name = str(json.loads(found.group(1).decode("utf-8"))).strip() or None
        except ValueError:
            pass
    days = set()
    for y, m, d in _TIMES.findall(raw):
        try:
            days.add(datetime.date(int(y), int(m), int(d)))
        except ValueError:
            pass
    return name, min(days, default=None), max(days, default=None)


_DATES = re.compile(
    r"(?m)^conference_dates:[ \t]*(\d{4}-\d{2}-\d{2})"
    r"(?:[ \t]+to[ \t]+(\d{4}-\d{2}-\d{2}))?[ \t]*$")


_TITLE = re.compile(r"(?m)^conference_name:[ \t]*(\S.*?)[ \t]*$")


def read_manifest(path: Path) -> tuple:
    """A conference's name and its first and last day as its requirements
    manifest gives them: (name, start, end), each None where it does not
    say. The lines read are "conference_name: <name>" and "conference_dates:
    2027-01-04 to 2027-01-08", or one date for a single day."""
    name = start = end = None
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return name, start, end
    found = _TITLE.search(text)
    if found:
        name = found.group(1)
    found = _DATES.search(text)
    if found:
        try:
            first = datetime.date.fromisoformat(found.group(1))
            last = datetime.date.fromisoformat(found.group(2) or found.group(1))
            if first <= last:
                start, end = first, last
        except ValueError:
            pass
    return name, start, end


def downloaded_at(data_dir: Path):
    """When a conference's program was downloaded: the time of the newest
    file in its data/, leaving out the two make_app.py and the builder keep
    there themselves. None if there is nothing."""
    ours = (make_app.DATA_HASH_NAME, make_app.AFFILIATION_MAP_NAME)
    newest = None
    stack = [data_dir]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
                    elif entry.name not in ours:
                        t = entry.stat().st_mtime
                        newest = t if newest is None else max(newest, t)
        except OSError:
            pass
    return None if newest is None else datetime.datetime.fromtimestamp(newest)


def slug_year(slug: str) -> int | None:
    """The year a conference's directory is named for: the first run of four
    digits that reads as one ("cleo2026" -> 2026)."""
    found = re.search(r"(?<!\d)(?:19|20)\d\d", slug)
    return int(found.group()) if found else None


def find_conferences() -> list:
    """Every conference make_app.py would build under 'all', with what is
    known about each."""
    out = []
    for slug in make_app._discover_conferences():
        for parent in (make_app.CONFERENCES_DIR,
                       make_app.CONFERENCES_DIR / make_app.PRIVATE_DIRNAME):
            folder = parent / slug
            if not make_app._is_valid_conference(folder):
                continue
            c = Conference(slug=slug, folder=folder, year=slug_year(slug),
                           private=parent != make_app.CONFERENCES_DIR)
            builder_dir = make_app._builder_dir(folder)
            c.name, c.start, c.end = read_program(
                builder_dir / make_app.DATA_JSON_NAME)
            if not (c.name and c.start):
                name, start, end = read_manifest(
                    builder_dir / make_app.REQUIREMENTS_NAME)
                c.name = c.name or name
                if not c.start:
                    c.start, c.end = start, end
            c.downloaded = downloaded_at(folder / make_app.DATA_DIRNAME)
            try:
                c.built = datetime.datetime.fromtimestamp(c.app.stat().st_mtime)
            except OSError:
                pass
            out.append(c)
            break
    return out


def is_past(c: Conference, today: datetime.date) -> bool:
    """Over: its last day has gone by or, for one whose days are not known,
    the year it is named for has."""
    if c.end:
        return c.end < today
    return c.year is not None and c.year < today.year


def listed(conferences: list, today: datetime.date, show_past: bool) -> list:
    """The conferences in the order the window lists them: those to come from
    the soonest on, then (if asked for) those that are over, from the latest
    back. A conference known only by its year comes after the dated ones of
    that year."""
    def when(c):
        return (c.start or (datetime.date(c.year, 12, 31) if c.year
                            else datetime.date.max), c.slug)

    ahead = sorted((c for c in conferences if not is_past(c, today)), key=when)
    if not show_past:
        return ahead
    over = sorted((c for c in conferences if is_past(c, today)),
                  key=lambda c: (c.end or datetime.date(c.year, 12, 31), c.slug),
                  reverse=True)
    return ahead + over


def day_text(when) -> str:
    """A day as the window shows it: "Jan 4, 2027"."""
    return f"{MONTHS[when.month - 1]} {when.day}, {when.year}"


def moment_text(when) -> str:
    """A day and a time of day: "Jan 4, 2027, 7:05 PM"."""
    return (f"{day_text(when)}, {(when.hour - 1) % 12 + 1}:{when.minute:02d} "
            + ("AM" if when.hour < 12 else "PM"))


def downloaded_text(c: Conference) -> str:
    return day_text(c.downloaded) if c.downloaded else "Not downloaded"


def built_text(c: Conference) -> str:
    return day_text(c.built) if c.built else "Not built"


def update_tip(when, clone: bool = False) -> str:
    """What the update button says of itself: what it does and when the
    builders were last updated (`when`, or None). A git clone is updated by
    git, so there is nothing to say of one that has no date."""
    tip = "Update conference builders"
    if when:
        return tip + NEWLINE + "Last updated " + moment_text(when)
    return tip if clone else tip + NEWLINE + "Not updated yet"


def make_args(slugs: list, force_download: bool,
              force_process: bool = False) -> list:
    """make_app.py's arguments for a build of `slugs`. Both flags are always
    given one way or the other, so the window decides and not the defaults
    at the top of make_app.py."""
    return list(slugs) + [
        "--force-download" if force_download else "--no-force-download",
        "--force-process" if force_process else "--no-force-process"]


def folder_commands(folder: Path, file: Path | None = None,
                    system: str | None = None) -> list:
    """The commands that open `folder` in the file manager of `system` (as
    sys.platform names it; this one by default), each a list of arguments,
    to be tried in turn until one works. With `file`, a file in the folder,
    the ones that open the folder with that file selected come first."""
    system = sys.platform if system is None else system
    folder = os.path.abspath(folder)
    file = None if file is None else os.path.abspath(file)
    if system == "win32":
        select = [["explorer", "/select,", file]] if file else []
        return select + [["explorer", folder]]
    if system == "darwin":
        select = [["open", "-R", file]] if file else []
        return select + [["open", folder]]
    # Elsewhere the file managers that can select a file say so on the
    # session bus; the rest are given the folder.
    select = [[
        "dbus-send", "--session", "--print-reply",
        "--dest=org.freedesktop.FileManager1", "--type=method_call",
        "/org/freedesktop/FileManager1",
        "org.freedesktop.FileManager1.ShowItems",
        "array:string:" + Path(file).as_uri(), "string:",
    ]] if file else []
    return select + [["xdg-open", folder]]


def show_folder(folder: Path, file: Path | None = None) -> None:
    """Open `folder` in the file manager, with `file` selected when it is
    given and the file manager can do that."""
    commands = folder_commands(folder, file)
    for n, command in enumerate(commands):
        last = n == len(commands) - 1
        if shutil.which(command[0]) is None and not last:
            continue
        try:
            if last or sys.platform in ("win32", "darwin"):
                # Explorer answers 1 whatever happens, so nothing is read
                # from how these end.
                subprocess.Popen(command)
                return
            done = subprocess.run(command, capture_output=True, timeout=5)
            if done.returncode == 0:
                return
        except (OSError, subprocess.SubprocessError):
            continue


# -----------------------------------------------------------------------------
# Running make_app.py.
# -----------------------------------------------------------------------------
def python_command() -> list:
    """The interpreter make_app.py is run with: the one running this window.
    Under pythonw.exe that is the python.exe beside it, since the downloaders
    start further Python processes with whatever runs them and expect an
    ordinary interpreter there."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and exe.with_name("python.exe").exists():
        exe = exe.with_name("python.exe")
    return [str(exe)]


def _job_holding(proc: subprocess.Popen):
    """Windows: a job object with `proc` in it, and so with every process
    `proc` starts from now on, which is what lets stop_build end them all at
    once. Returns its handle, or None if Windows will not make one."""
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    k.CloseHandle.argtypes = (wintypes.HANDLE,)
    job = k.CreateJobObjectW(None, None)
    if not job:
        return None
    # PROCESS_TERMINATE | PROCESS_SET_QUOTA: what assigning to a job asks for.
    handle = k.OpenProcess(0x0001 | 0x0100, False, proc.pid)
    held = bool(handle) and bool(k.AssignProcessToJobObject(job, handle))
    if handle:
        k.CloseHandle(handle)
    if not held:
        k.CloseHandle(job)
        return None
    return job


def start_build(args: list) -> subprocess.Popen:
    """Start `python make_app.py <args>` with its output, errors included, on
    one pipe. The child is set apart (a job object on Windows, where it also
    has no console window; a process group elsewhere), so that stop_build can
    end it together with whatever it has started: a downloader, and the
    browser that one drives."""
    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONUTF8="1",
               PYTHONIOENCODING="utf-8")
    more = {}
    if os.name == "nt":
        more["creationflags"] = subprocess.CREATE_NO_WINDOW
    else:
        more["start_new_session"] = True
    proc = subprocess.Popen(
        python_command() + ["-u", str(MAKE_APP)] + list(args),
        cwd=str(make_app.REPO_DIR), env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **more)
    proc.job = _job_holding(proc) if os.name == "nt" else None
    return proc


def stop_build(proc: subprocess.Popen) -> None:
    """End a build and every process under it."""
    if proc.poll() is not None:
        return
    try:
        if os.name != "nt":
            os.killpg(proc.pid, signal.SIGTERM)
        elif proc.job:
            import ctypes
            from ctypes import wintypes
            end = ctypes.WinDLL("kernel32").TerminateJobObject
            end.argtypes = (wintypes.HANDLE, wintypes.UINT)
            if not end(proc.job, 1):
                proc.kill()
        else:
            proc.kill()
    except OSError:
        proc.kill()


def end_build(proc: subprocess.Popen) -> None:
    """Let go of what start_build set up for a build that is over."""
    job, proc.job = getattr(proc, "job", None), None
    if job:
        import ctypes
        from ctypes import wintypes
        close = ctypes.WinDLL("kernel32").CloseHandle
        close.argtypes = (wintypes.HANDLE,)
        close(job)


# -----------------------------------------------------------------------------
# The window.
# -----------------------------------------------------------------------------
class Tip:
    """A few words of help, shown while the pointer rests on a widget.
    `text` is called each time, for what to say then."""

    def __init__(self, widget, text):
        self.widget, self.text = widget, text
        self.due = self.box = None
        for event, call in (("<Enter>", self.wait), ("<Leave>", self.hide),
                            ("<ButtonPress>", self.hide)):
            widget.bind(event, call, add="+")

    def wait(self, event=None):
        self.hide()
        self.due = self.widget.after(500, self.show)

    def show(self):
        self.due = None
        self.box = tk.Toplevel(self.widget)
        self.box.wm_overrideredirect(True)
        self.box.wm_attributes("-topmost", True)
        tk.Label(self.box, text=self.text(), background="#ffffff",
                 foreground="#1a1a1a", relief="solid", borderwidth=1,
                 justify="left", padx=6, pady=3).pack()
        self.box.update_idletasks()
        # Under the widget, its right edge on the widget's: the button this
        # is for sits against the right edge of the window.
        x = (self.widget.winfo_rootx() + self.widget.winfo_width()
             - self.box.winfo_reqwidth())
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        self.box.wm_geometry("+%d+%d" % (max(0, x), y))

    def hide(self, event=None):
        if self.due:
            self.widget.after_cancel(self.due)
            self.due = None
        if self.box:
            self.box.destroy()
            self.box = None


class App:
    POLL_MS = 40            # how often the output pane takes in new lines

    def __init__(self, root):
        self.root = root
        self.conferences: list = []
        self.proc = None            # the build that is running, if one is
        self.building: list = []    # the conferences it builds
        self.stopped = False
        self.staged: set = set()    # which of STAGED were there before it
        self.updating = False       # an update of the builders is under way
        self.todo: queue.Queue = queue.Queue()    # calls for the window's thread
        self.lines: queue.Queue = queue.Queue()   # its output; None ends it

        root.title(TITLE)
        self.icons = [tk.PhotoImage(data=png) for png in ICON_PNGS]
        root.iconphoto(True, *self.icons)
        root.minsize(620, 460)
        root.protocol("WM_DELETE_WINDOW", self.close)

        self.show_past = tk.BooleanVar(value=False)
        self.force_download = tk.BooleanVar(value=False)
        self.status = tk.StringVar()

        pad = {"padx": 10, "pady": (8, 0)}
        style = ttk.Style(root)
        line = tkfont.nametofont("TkDefaultFont").metrics("linespace")
        style.configure("Treeview", rowheight=line + 8)

        # ---- which conferences to list, and the update button ----
        tools = ttk.Frame(root)
        tools.pack(fill="x", padx=10, pady=(6, 0))
        ttk.Checkbutton(tools, text="Show past conferences", variable=self.show_past,
                        command=self.fill).pack(side="left")
        size = min(SYNC_PNGS, key=lambda n: abs(n - root.winfo_fpixels("1i") / 4.8))
        self.sync_icons = (     # as it is, and faint for when it is disabled
            tk.PhotoImage(data=SYNC_PNGS[size]),
            tk.PhotoImage(data=SYNC_PNGS[size], format="png -alpha 0.35"))
        self.update_btn = ttk.Button(
            tools, style="Toolbutton", command=self.update,
            image=(self.sync_icons[0], "disabled", self.sync_icons[1]))
        self.update_btn.pack(side="right")
        Tip(self.update_btn, lambda: update_tip(
            update_builders.last_updated(), update_builders.is_clone()))

        # ---- the conferences ----
        top = ttk.Frame(root)
        top.pack(fill="x", padx=10, pady=(4, 0))
        self.tree = ttk.Treeview(
            top, columns=("name", "slug", "downloaded", "built"), show="headings",
            height=8, selectmode="extended")
        for key, text, width, stretch in (
                ("name", "Conference", 230, True), ("slug", "Directory", 150, False),
                ("downloaded", "Program downloaded", 160, False),
                ("built", "App built", 120, False)):
            self.tree.heading(key, text=text, anchor="w")
            self.tree.column(key, width=width, minwidth=80, stretch=stretch,
                             anchor="w")
        self.tree.tag_configure("past", foreground="#767676")
        bar = ttk.Scrollbar(top, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=bar.set)
        self.tree.pack(side="left", fill="x", expand=True)
        bar.pack(side="left", fill="y")
        self.tree.bind("<<TreeviewSelect>>", lambda e: self.update_buttons())
        self.tree.bind("<Return>", lambda e: self.build())

        # ---- what to do with them ----
        under = ttk.Frame(root)
        under.pack(fill="x", padx=10, pady=(4, 0))
        link = tkfont.nametofont("TkDefaultFont").copy()
        link.configure(underline=True)
        self.link_font = link       # Tk keeps no reference of its own
        curate = ttk.Label(under, text="Curate it", font=link,
                           foreground="#0b5cad", cursor="hand2")
        curate.pack(side="right")
        curate.bind("<Button-1>", lambda e: webbrowser.open(CURATION_URL))
        ttk.Label(under, text="Conference not yet listed?").pack(
            side="right", padx=(0, 4))

        row = ttk.Frame(root)
        row.pack(fill="x", **pad)
        self.build_btn = ttk.Button(row, text="Build", command=self.build)
        self.stop_btn = ttk.Button(row, text="Stop", command=self.stop)
        self.open_btn = ttk.Button(row, text="Open app", command=self.open_app)
        self.folder_btn = ttk.Button(row, text="Open folder", command=self.open_folder)
        self.build_btn.pack(side="left")
        self.stop_btn.pack(side="left", padx=(6, 0))
        self.folder_btn.pack(side="right")
        self.open_btn.pack(side="right", padx=(0, 6))

        # ---- what make_app.py prints ----
        foot = ttk.Frame(root)
        foot.pack(side="bottom", fill="x", padx=10, pady=(6, 8))
        ttk.Label(foot, textvariable=self.status, anchor="w").pack(
            side="left", fill="x", expand=True)
        opts = ttk.LabelFrame(root, text="Options", padding=(8, 2, 8, 6))
        opts.pack(side="bottom", fill="x", **pad)
        ttk.Checkbutton(
            opts, variable=self.force_download,
            text="Update downloaded program"
        ).pack(anchor="w")
        out = ttk.Frame(root)
        out.pack(fill="both", expand=True, **pad)
        self.text = tk.Text(out, wrap="word", height=14, state="disabled",
                            font=tkfont.nametofont("TkFixedFont"),
                            borderwidth=1, relief="solid")
        tbar = ttk.Scrollbar(out, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=tbar.set)
        tbar.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)

        self.reload()
        self.update_buttons()
        root.after(self.POLL_MS, self.drain)

    # ---- the list ----
    def reload(self, keep=()):
        """Read the conferences from disk again and list them, with `keep`
        (or else what was selected) selected."""
        keep = list(keep) or list(self.tree.selection())
        self.conferences = find_conferences()
        self.fill(keep)

    def fill(self, keep=None):
        """List the conferences."""
        keep = list(self.tree.selection()) if keep is None else keep
        today = datetime.date.today()
        self.tree.delete(*self.tree.get_children())
        for c in listed(self.conferences, today, self.show_past.get()):
            self.tree.insert(
                "", "end", iid=c.slug,
                values=(c.name or c.slug,
                        ("private/" if c.private else "") + c.slug,
                        downloaded_text(c), built_text(c)),
                tags=("past",) if is_past(c, today) else ())
        self.tree.selection_set([s for s in keep if self.tree.exists(s)])

    def selected(self) -> list:
        """The selected conferences, in the order they are listed."""
        chosen = set(self.tree.selection())
        by_slug = {c.slug: c for c in self.conferences}
        return [by_slug[s] for s in self.tree.get_children() if s in chosen]

    def update_buttons(self):
        chosen = self.selected()
        running = self.proc is not None
        busy = running or self.updating

        def able(button, on):
            button.state(["!disabled"] if on else ["disabled"])

        able(self.build_btn, bool(chosen) and not busy)
        able(self.stop_btn, running)
        able(self.update_btn, not busy)
        able(self.open_btn, len(chosen) == 1 and chosen[0].app.is_file())
        able(self.folder_btn, len(chosen) == 1)

    # ---- building ----
    def build(self):
        chosen = self.selected()
        if not chosen or self.proc or self.updating:
            return
        args = make_args([c.slug for c in chosen], self.force_download.get())
        self.clear()
        self.staged = {p for p in STAGED if p.exists()}
        try:
            self.proc = start_build(args)
        except OSError as e:
            self.write(f"Could not start make_app.py: {e}\n")
            self.status.set("The build could not be started.")
            return
        self.building = [c.slug for c in chosen]
        self.stopped = False
        self.status.set("Building " + ", ".join(self.building) + " …")
        self.update_buttons()
        threading.Thread(target=self.pump, args=(self.proc,), daemon=True).start()

    def pump(self, proc):
        """Hand the build's output to the window, a line at a time. Runs on a
        thread of its own; the window takes the lines in from drain()."""
        for raw in iter(proc.stdout.readline, b""):
            self.lines.put(raw.decode("utf-8", "replace").replace("\r\n", "\n"))
        proc.wait()
        self.lines.put(None)

    def drain(self):
        try:
            while True:
                self.todo.get_nowait()()
        except queue.Empty:
            pass
        ended, chunk = False, []
        try:
            while True:
                item = self.lines.get_nowait()
                if item is None:
                    ended = True
                    break
                chunk.append(item)
        except queue.Empty:
            pass
        if chunk:
            self.write("".join(chunk))
        if ended:
            self.finished()
        self.root.after(self.POLL_MS, self.drain)

    def clear(self):
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.configure(state="disabled")

    def write(self, text):
        # Follow the output down, unless the user has scrolled back up it.
        at_end = self.text.yview()[1] >= 0.999
        self.text.configure(state="normal")
        self.text.insert("end", text)
        self.text.configure(state="disabled")
        if at_end:
            self.text.see("end")

    def finished(self):
        code = self.proc.returncode
        end_build(self.proc)
        names = ", ".join(self.building)
        if code == 0:       # also when Stop came just too late to matter
            self.status.set(f"Built {names}.")
        elif self.stopped:
            for left in STAGED:
                if left not in self.staged and left.exists():
                    try:
                        left.unlink()
                    except OSError:
                        pass
            self.write("\nStopped.\n")
            self.status.set("Stopped.")
        else:
            self.status.set(f"The build of {names} failed: see the output above.")
        self.proc = None
        self.reload(keep=self.building)
        self.update_buttons()

    def stop(self):
        if self.proc:
            self.stopped = True
            self.status.set("Stopping …")
            stop_build(self.proc)

    # ---- updating the builders ----
    # The two steps that wait on GitHub (look, fetch) run on threads of their
    # own and hand what they have to say back through self.todo.
    def update(self):
        if self.proc or self.updating:
            return
        self.updating = True
        self.update_buttons()
        self.clear()
        self.status.set("Looking for updates …")
        self.say(f"comparing with github.com/{update_builders.REPO} "
                 f"({update_builders.BRANCH}) …")
        threading.Thread(target=self.look, daemon=True).start()

    def say(self, line):
        self.write("[update] " + line + NEWLINE)

    def look(self):
        try:
            plan = update_builders.check()
        except update_builders.UpdateError as e:
            why = str(e)
            self.todo.put(lambda: self.updated(why))
            return
        self.todo.put(lambda: self.offer(plan))

    def offer(self, plan):
        update_builders.report(plan, self.say)
        if not plan.todo:
            self.updated(None)
            return
        kept = (f" {len(plan.kept)} file(s) changed on this computer will be "
                "kept as they are." if plan.kept else "")
        if not messagebox.askokcancel(
                "Update conference builders",
                f"GitHub has {len(plan.new)} new file(s) and "
                f"{len(plan.changed)} updated one(s).{kept}" + NEWLINE + NEWLINE
                + "Update now?", parent=self.root):
            self.say("Not updated.")
            self.updated(None)
            return
        self.status.set("Updating …")
        threading.Thread(target=self.fetch, args=(plan,), daemon=True).start()

    def fetch(self, plan):
        try:
            update_builders.apply(
                plan, say=lambda line: self.todo.put(lambda: self.say(line)))
        except update_builders.UpdateError as e:
            why = str(e)
            self.todo.put(lambda: self.updated(why))
            return
        self.todo.put(lambda: self.updated(None, plan))

    def updated(self, error, done=None):
        """The update is over: it failed (`error`), changed nothing, or
        carried out the plan `done`."""
        self.updating = False
        if error:
            self.say("ERROR: " + error)
            self.status.set("The update did not go through: see above.")
        elif done:
            self.say(f"{len(done.new)} file(s) added, "
                     f"{len(done.changed)} updated.")
            self.status.set("Updated.")
        else:
            self.status.set("Nothing was updated.")
        self.reload()
        self.update_buttons()
        if done and any(path in OWN_FILES for path in done.todo):
            self.say("Close this window and start it again to use the new "
                     "version of the builder.")
            messagebox.showinfo(
                "Update conference builders",
                "The builder itself was updated. Close this window and start "
                "it again to use the new version.", parent=self.root)

    # ---- the rest ----
    def open_app(self):
        chosen = self.selected()
        if len(chosen) == 1 and chosen[0].app.is_file():
            webbrowser.open(chosen[0].app.resolve().as_uri())

    def open_folder(self):
        chosen = self.selected()
        if len(chosen) != 1:
            return
        # Once the app is built it is what the folder is opened for, so it
        # is the file selected there.
        app = chosen[0].app
        show_folder(chosen[0].folder, app if app.is_file() else None)

    def close(self):
        if self.proc:
            if not messagebox.askokcancel(
                    "Build in progress",
                    "A build is still running. Stop it and close?",
                    parent=self.root):
                return
            stop_build(self.proc)
        self.root.destroy()


def main() -> None:
    if tk is None:
        print("make_app_gui.py needs tkinter, which this Python does not have. "
              "Install it (on Debian and Ubuntu: the python3-tk package), or "
              "build from the command line with make_app.py.")
        raise SystemExit(1)
    if os.name == "nt":
        import ctypes
        # Without this Windows draws the window at 96 dpi and stretches it.
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
        # And without this the taskbar files the window under Python, with
        # Python's icon; an identity of its own gives it the window's.
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "FineConferenceApp.Builder")
        except (AttributeError, OSError):
            pass
    root = tk.Tk()
    App(root)
    root.geometry("860x640")
    root.mainloop()


if __name__ == "__main__":
    main()
