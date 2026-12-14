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

"""make_app.py — build one conference's app.

This script lives in `scripts/`, beside the shared pipeline it drives
(build_conference_app.py, build_affiliation_map.py, item_ids.py,
title_case.py, venue_map_vector.py), and operates on a conference SUBDIRECTORY (or several)
named on the command line. Conference subdirectories live in `conferences/`,
next to `scripts/`. From the root of the repository:

    python scripts/make_app.py cleo2026
    python scripts/make_app.py cleo2025
    python scripts/make_app.py cleo2026 cleo2025    # build several, in order
    python scripts/make_app.py all                  # build every conference found

It finds `scripts/` and `conferences/` from where it is itself, so it can be
run from any directory.

When more than one subdirectory is given, the full build runs once per
subdirectory in the order listed. The special argument 'all' (case-insensitive,
and used on its own) expands to every valid conference subdirectory found
directly under `conferences/` or `conferences/private/`, in sorted order — a
subdirectory counts as a
conference when its builder/ directory contains both a fetch*.py downloader
and a process*.py processor. A failure in one conference is reported but does
not stop the others; the run ends with a summary and a non-zero exit code if
any conference failed.

The only file in a conference subdirectory <sub> is the built app,
<sub>_app.html (and <sub>_app_papers.html, when papers are attached). Beside
it are two directories:
  - <sub>/data/, where the downloader saves, and the processor reads, the
    conference's input files, and
  - <sub>/builder/, with what turns them into the app, under the same names
    for every conference:
      - exactly one downloader script whose name starts with "fetch"
        (fetch_program.py),
      - exactly one processor script whose name starts with "process"
        (process_program.py),
      - a data_requirements.txt manifest listing the input files those
        scripts need (see that file's own header for its format), and
      - what a build leaves behind for the next one: conference_data.json
        and ids.json (see below), and anything a downloader keeps for
        itself, such as a browser profile.

A conference kept out of version control goes in `conferences/private/<sub>/`
(that directory is gitignored). It is laid out, named on the command line and
built exactly like the others.

Conferences used to keep those files directly in <sub>/, with the conference
in each name (fetch_program_<sub>.py, conference_data_<sub>.json, ...). A
conference still laid out that way is moved into the layout above when it is
found, before anything else is done with it: see _adopt_old_layout().

What a run does, for the chosen subdirectory <sub>:

  1. Decide whether to download (see FORCE_DOWNLOAD below). If downloading, run
     <sub>/builder/fetch_*  (its own run_in_subprocess() re-spawns a clean
     process for Playwright). If skipping, reuse whatever is already in
     <sub>/data/.
  2. Verify (against data_requirements.txt) that every required input file is
     now present in <sub>/data/. If any are missing, stop with an error.
  3. Decide whether to process (see FORCE_PROCESS below). Processing is skipped
     when the contents of data/ are unchanged since the last run (verified
     against a hash stored in data/) and a <sub>/builder/conference_data.json
     already exists in the shape the builder reads (talks nested under their
     sessions); otherwise run <sub>/builder/process_* to produce that JSON
     from the files in data/ (pure local processing; no browser). Either way,
     the current data/ hash is (re)stored in data/ for next time.
  4. Copy that conference_data.json up to the scripts/ directory, where the
     shared build_conference_app.py expects its input (the builder resolves
     conference_data.json and build_affiliation_map.py relative to its OWN
     location, so the JSON must be beside it).
  5. Run build_conference_app.py in scripts/ (it writes conference_app.html
     there). The builder keeps the ids it gives sessions and talks in
     <sub>/builder/ids.json, so that the next build hands each item the same
     id even if its title, time or place has changed (see item_ids.py). That
     file holds program content and is not version-controlled; deleting it
     starts the conference's ids afresh.
  6. Move that conference_app.html into <sub>/, renamed to <sub>_app.html
     (e.g. cleo2026_app.html), and clean up the staged JSON copy in scripts/.
     (The builder no longer drops an affiliation_map.txt — it holds the map in
     memory — so there is nothing extra to move.)

Assumed layout:

    <repo-root>/
    |-- scripts/
    |   |-- make_app.py                       <- this script
    |   |-- make_app_gui.py                   <- a window for it
    |   |-- update_builders.py
    |   |-- build_affiliation_map.py
    |   |-- build_conference_app.py
    |   |-- item_ids.py
    |   |-- title_case.py
    |   `-- tests/
    `-- conferences/
        |-- cleo2025/
        |   |-- cleo2025_app.html             <- the app: all there is to share
        |   |-- data/                         <- the downloaded program
        |   `-- builder/
        |       |-- fetch_program.py
        |       |-- process_program.py
        |       |-- data_requirements.txt
        |       |-- conference_data.json      <- the program, as last processed
        |       `-- ids.json                  <- the app's ids, kept between builds
        |-- cleo2026/
        |   |-- cleo2026_app.html
        |   |-- data/
        |   `-- builder/                      <- the same files
        `-- private/                          <- gitignored
            `-- <sub>/                        <- same layout as the others

FORCE_DOWNLOAD:
  - False (default): consult <sub>/builder/data_requirements.txt. If every
    required file is already present in <sub>/data/, SKIP the (slow) browser
    download and go straight to processing. If anything required is missing,
    run the downloader to fetch it.
  - True: ALWAYS run the downloader, regardless of what's already on disk.
  In BOTH cases, after the download step the required files are re-checked and
  the run aborts with an error if any are still missing.

  Override at the command line without editing this file:
      python scripts/make_app.py cleo2026 --no-force-download   -> FORCE_DOWNLOAD = False
      python scripts/make_app.py cleo2026 --force-download      -> FORCE_DOWNLOAD = True

FORCE_PROCESS:
  - False (default): before processing, hash the contents of <sub>/data/ and
    the processor script, and compare against the hashes stored in data/ from
    the previous run. If both match AND <sub>/builder/conference_data.json
    already exists, SKIP the processor and reuse that JSON. Otherwise (the
    data or the processor has changed, nothing is stored, or there is no JSON
    yet) run the processor. The hashes are (re)written to data/ in every
    case.
  - True: ALWAYS run the processor, regardless of the stored hashes.
  The data hash ignores the stored-hash file itself and the affiliation map
  the builder later writes into data/, so neither perturbs the cache.

  Override at the command line without editing this file:
      python scripts/make_app.py cleo2026 --no-force-process    -> FORCE_PROCESS = False
      python scripts/make_app.py cleo2026 --force-process       -> FORCE_PROCESS = True
"""

from __future__ import annotations

# Always re-run the downloader? See the module docstring. False = download only
# when data_requirements.txt reports something missing; True = always download.
FORCE_DOWNLOAD = False

# Always re-run the processor? When False (default), processing is skipped if the
# data/ directory and the processor script are unchanged since the last run
# (verified via stored hashes) AND a conference_data.json already exists in the
# conference's builder/ directory. When True, the processor always runs regardless of
# the cached hashes. See the module docstring (FORCE_PROCESS) and
# _hash_data_dir() / _hash_processor() / step 3 for details.
FORCE_PROCESS = False

import os
import shutil
import subprocess
import sys
import importlib.util
from pathlib import Path

# SCRIPTS_DIR holds this script and the shared builder. The staged JSON and
# the freshly built HTML are dropped there transiently (the builder reads and
# writes beside itself) before the HTML is moved into the conference's
# subdirectory.
SCRIPTS_DIR = Path(__file__).resolve().parent
# The root of the repository is one level up.
REPO_DIR = SCRIPTS_DIR.parent

# CONFERENCES_DIR holds every conference subdirectory, e.g.
# <repo>/conferences/cleo2026/. Discovery iterates it, and command-line
# subdirectory names are resolved relative to it.
CONFERENCES_DIR = REPO_DIR / "conferences"
# Conferences kept out of version control live one level down, in
# CONFERENCES_DIR/PRIVATE_DIRNAME/<sub>/ (that directory is gitignored). They
# are laid out, named on the command line and built exactly like the others.
PRIVATE_DIRNAME = "private"

# What a conference's app is built with is in this subdirectory of the
# conference's own: its downloader, processor and manifest, and what a build
# keeps for the next. The conference's directory itself holds the built app,
# this directory and data/, no other file. The names inside are the same for
# every conference; the directory above says which conference they belong to.
BUILDER_DIRNAME = "builder"
REQUIREMENTS_NAME = "data_requirements.txt"
IDS_NAME = "ids.json"

BUILDER = SCRIPTS_DIR / "build_conference_app.py"
# The processor writes the program as DATA_JSON_NAME beside itself, in the
# conference's builder/ directory, and there it stays between builds. The
# shared builder reads a file of the same name from beside ITSELF, in
# SCRIPTS_DIR, so step 4 copies the conference's there for the build.
DATA_JSON_NAME = "conference_data.json"
BUILT_HTML_NAME = "conference_app.html"
# Environment variable the shared builder watches for "embed per-talk
# papers as base64 blobs". When set, the builder reads each talk's
# `paper` field, resolves it under the conference's data/ dir, and bakes
# the bytes into the HTML. We use the var name (not a CLI flag) so the
# builder's argv stays unchanged and existing imports keep working.
PAPERS_MODE_ENV = "FCA_PAPERS_MODE"
PAPERS_DATA_DIR_ENV = "FCA_PAPERS_DATA_DIR"
# Environment variable naming the file the builder remembers this conference's
# ids in, from one build to the next (see item_ids.py): <sub>/builder/ids.json.
IDS_FILE_ENV = "FCA_IDS_FILE"
# Environment variable naming the conference's data/ directory for the
# builder, which reads a venue floor plan from it when the venue map takes
# its outlines from one (see scripts/docs/VENUE_MAPS.md).
DATA_DIR_ENV = "FCA_DATA_DIR"
PAPERS_HTML_SUFFIX = "_papers"
# Historically build_affiliation_map.py dropped this map file next to itself in
# SCRIPTS_DIR and we moved it into the conference's data/ directory. The builder is now
# pure (it returns the map in memory and writes nothing), so it is no longer
# produced. The name is retained ONLY so the data/ hash below keeps ignoring any
# legacy copy that may still be sitting in an older conference's data/ directory.
AFFILIATION_MAP_NAME = "affiliation_map.txt"
DATA_DIRNAME = "data"
# Cache marker: a hash of the data/ directory's contents, stored INSIDE data/.
# Before processing we compare a freshly-computed hash of data/ against this; if
# they match (and conference_data.json already exists) we skip the processor.
# The hash deliberately ignores this file itself and any legacy affiliation map
# left in data/ by an older build, so neither perturbs the cache.
DATA_HASH_NAME = ".data_hash"


def _builder_dir(subdir: Path) -> Path:
    """Where a conference keeps what its app is built from: <sub>/builder/."""
    return subdir / BUILDER_DIRNAME


def _built_app_names(subdir_name: str) -> tuple[str, str]:
    """The names of a conference's built apps, plain and with papers
    attached: the only files that belong in the conference's own directory,
    beside its builder/ and data/ directories."""
    stem = f"{subdir_name}_app"
    return f"{stem}.html", f"{stem}{PAPERS_HTML_SUFFIX}.html"


def _predates_nested_talks(conference_json: Path) -> bool:
    """True iff the stored JSON still has the earlier shape — one top-level
    list of talks beside the sessions — which the builder no longer reads. An
    unreadable file counts too: either way the processor has to run again."""
    import json

    try:
        data = json.loads(conference_json.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    return not isinstance(data, dict) or "talks" in data


def _die(msg: str, code: int = 1) -> "None":
    print(f"[make] ERROR: {msg}")
    raise SystemExit(code)


# -----------------------------------------------------------------------------
# Command-line parsing: one positional subdirectory + optional flags.
# -----------------------------------------------------------------------------
def _parse_args() -> tuple[list[str], bool, bool]:
    """Return (subdir_names, force_download, force_process). Exits with usage on error.

    One or more conference subdirectories may be named; they are built in the
    order given (see main(), which loops over them). The special argument 'all'
    (case-insensitive) selects every valid conference subdirectory under
    CONFERENCES_DIR and must be the only positional given."""
    argv = sys.argv[1:]
    positionals = [a for a in argv if not a.startswith("-")]
    flags = [a for a in argv if a.startswith("-")]

    force = FORCE_DOWNLOAD
    force_proc = FORCE_PROCESS
    for f in flags:
        if f in ("--force-download", "--force"):
            force = True
        elif f in ("--no-force-download", "--no-force"):
            force = False
        elif f in ("--force-process",):
            force_proc = True
        elif f in ("--no-force-process",):
            force_proc = False
        elif f in ("-h", "--help"):
            print(__doc__)
            raise SystemExit(0)
        else:
            _die(f"unknown option {f!r}. "
                 "Use --force-download / --no-force-download / "
                 "--force-process / --no-force-process.")

    if len(positionals) < 1:
        _die("expected at least one conference subdirectory argument, e.g.\n"
             "    python scripts/make_app.py cleo2026\n"
             "    python scripts/make_app.py cleo2026 cleo2025\n"
             "    python scripts/make_app.py all\n"
             f"(got {positionals!r}).")

    # 'all' (case-insensitive) is a special selector for every valid conference
    # subdirectory under CONFERENCES_DIR. It must be used on its own, not mixed
    # with names.
    if any(p.lower() == "all" for p in positionals):
        if len(positionals) > 1:
            _die("'all' selects every conference and cannot be combined with "
                 f"other subdirectory names (got {positionals!r}).")
        names = _discover_conferences()
        if not names:
            _die(f"'all' was requested but no valid conference subdirectories "
                 f"(each needing a fetch*.py and a process*.py in its "
                 f"{BUILDER_DIRNAME}/) were found under {CONFERENCES_DIR}.")
        print(f"[make] 'all' matched {len(names)} conference(s): "
              f"{', '.join(names)}", flush=True)
        return names, force, force_proc

    return positionals, force, force_proc


# -----------------------------------------------------------------------------
# Locating the per-conference scripts.
# -----------------------------------------------------------------------------
def _find_one(subdir: Path, prefix: str, what: str) -> Path:
    """Locate the single <prefix>*.py in `subdir`."""
    matches = sorted(p for p in subdir.glob(f"{prefix}*.py") if p.is_file())
    if not matches:
        _die(f"no {prefix}*.py ({what}) found in {subdir}")
    if len(matches) > 1:
        print(f"[make] WARNING: multiple {what} scripts found "
              f"({[m.name for m in matches]}); using {matches[0].name}.")
    return matches[0]


def _has_builder_scripts(folder: Path) -> bool:
    """Does `folder` hold a fetch*.py (downloader) and a process*.py
    (processor)?"""
    if not folder.is_dir():
        return False
    has_fetch = any(p.is_file() for p in folder.glob("fetch*.py"))
    has_process = any(p.is_file() for p in folder.glob("process*.py"))
    return has_fetch and has_process


def _is_valid_conference(subdir: Path) -> bool:
    """A subdirectory is a buildable conference if its builder/ directory
    contains at least one fetch*.py (downloader) AND at least one process*.py
    (processor). This is the same pair _build_one() requires via _find_one();
    we check it cheaply here so 'all' can skip directories that aren't
    conferences (build artifacts, .git, venvs, etc.) without aborting the run.

    A conference still in the earlier layout is moved into this one first
    (see _adopt_old_layout), so it counts too."""
    if not subdir.is_dir():
        return False
    _adopt_old_layout(subdir)
    return _has_builder_scripts(_builder_dir(subdir))


def _old_layout_names(subdir_name: str) -> dict[str, str]:
    """What the earlier layout called a conference's files, and what each is
    called now. The conference was part of every name then; now the directory
    alone says which conference a file belongs to."""
    return {
        f"fetch_program_{subdir_name}.py": "fetch_program.py",
        f"process_program_{subdir_name}.py": "process_program.py",
        f"data_requirements_{subdir_name}.txt": REQUIREMENTS_NAME,
        f"conference_data_{subdir_name}.json": DATA_JSON_NAME,
        f"ids_{subdir_name}.json": IDS_NAME,
    }


def _adopt_old_layout(subdir: Path) -> list[str]:
    """Move a conference kept in the earlier layout into the current one, and
    return the names of what was moved (none, for a conference already in it).

    Earlier, everything was directly in the conference's directory, with the
    conference in the names: fetch_program_<sub>.py, process_program_<sub>.py,
    data_requirements_<sub>.txt, conference_data_<sub>.json, ids_<sub>.json,
    and whatever else a downloader kept. Now all of that is in <sub>/builder/,
    under names without the conference. data/ is where it always was.

    This matters to a copy whose scripts have been brought up to date (by
    `git pull`, or by update_builders.py) while the files that are not in the
    repository stayed where they were: the stored program and its ids, a
    downloader's browser profile. So everything in the directory but the
    built app and data/ is moved into builder/, renamed where it carried the
    conference's name. Nothing is deleted and
    nothing is overwritten: a file whose place in builder/ is already taken
    (the up-to-date script, say, beside the older one left behind) is moved
    there with ".old" added to its name. Only Python's own cache
    (__pycache__) is thrown away.

    A directory that is not a conference in either layout is left alone, and
    so is one with nothing of the earlier layout in it: a file of the user's
    own beside the app is not, by itself, a reason to move anything."""
    if not subdir.is_dir():
        return []
    builder_dir = _builder_dir(subdir)
    scripts_here = _has_builder_scripts(subdir)
    if not (scripts_here or _has_builder_scripts(builder_dir)):
        return []
    keep = set(_built_app_names(subdir.name)) | {BUILDER_DIRNAME, DATA_DIRNAME}
    try:
        entries = sorted(p for p in subdir.iterdir() if p.name not in keep)
    except OSError:
        return []
    renamed = _old_layout_names(subdir.name)
    if not (scripts_here or any(e.name in renamed for e in entries)):
        return []
    moved: list[str] = []
    try:
        builder_dir.mkdir(exist_ok=True)
        for entry in entries:
            if entry.name == "__pycache__" and entry.is_dir():
                shutil.rmtree(entry, ignore_errors=True)
                continue
            target = builder_dir / renamed.get(entry.name, entry.name)
            if target.exists():
                target = builder_dir / (entry.name + ".old")
                if target.exists():
                    print(f"[make] WARNING: {entry} was left where it is: "
                          f"{target.name} already exists in "
                          f"{subdir.name}/{BUILDER_DIRNAME}/.", flush=True)
                    continue
            shutil.move(str(entry), str(target))
            moved.append(f"{entry.name} -> {BUILDER_DIRNAME}/{target.name}")
    except OSError as e:
        print(f"[make] WARNING: could not finish moving {subdir.name}'s files "
              f"into {BUILDER_DIRNAME}/: {e}", flush=True)
    if moved:
        print(f"[make] {subdir.name}: moved {len(moved)} file(s) and "
              f"folder(s) from the earlier layout into {BUILDER_DIRNAME}/.",
              flush=True)
    return moved


def _discover_conferences() -> list[str]:
    """Return the names of all valid conference subdirectories under
    CONFERENCES_DIR and under its private directory, sorted.

    A subdirectory qualifies when _is_valid_conference() is true (its
    builder/ has both a fetch*.py and a process*.py). Hidden directories
    (names starting with '.') are skipped. This backs the 'all' command-line
    argument."""
    names = set()
    for parent in (CONFERENCES_DIR, CONFERENCES_DIR / PRIVATE_DIRNAME):
        if not parent.is_dir():
            continue
        names.update(
            p.name for p in parent.iterdir()
            if p.is_dir() and not p.name.startswith(".")
            and _is_valid_conference(p)
        )
    return sorted(names)


def _conference_dir(name: str) -> Path:
    """The directory of the conference called `name`: CONFERENCES_DIR/<name>,
    or CONFERENCES_DIR/private/<name> for one kept out of version control."""
    found = [d for d in ((CONFERENCES_DIR / name).resolve(),
                         (CONFERENCES_DIR / PRIVATE_DIRNAME / name).resolve())
             if d.is_dir()]
    if not found:
        _die(f"conference subdirectory not found: {name!r} is neither in "
             f"{CONFERENCES_DIR} nor in its {PRIVATE_DIRNAME}/ directory.")
    if len(found) > 1:
        _die(f"two conferences are called {name!r}: {found[0]} and {found[1]}. "
             "Rename or remove one.")
    # Keep the resolved subdir inside CONFERENCES_DIR (so 'cleo2026' works but
    # '../x' or an absolute path can't wander off).
    if CONFERENCES_DIR not in found[0].parents:
        _die(f"{name!r} does not resolve to a subdirectory of "
             f"{CONFERENCES_DIR}.")
    return found[0]


# -----------------------------------------------------------------------------
# data_requirements.txt parsing + required-file checking.
# -----------------------------------------------------------------------------
def _parse_requirements(req_path: Path) -> tuple[list[dict], str]:
    """Parse a data_requirements.txt into a list of file-requirement dicts and
    the manual_steps_written date string.

    Each requirement dict has: pattern, required (bool), produced_by, description,
    manual. The format is the simple line-oriented one documented in the file's
    own header: "[file: <pattern>]" blocks with "key: value" lines, where the
    "manual"/"description" values may wrap onto indented continuation lines.
    Lines beginning with '#' are comments; blank lines are ignored except that
    they terminate a wrapping value."""
    reqs: list[dict] = []
    date_written = ""
    cur: dict | None = None
    cur_key: str | None = None     # which key a continuation line extends

    def _flush():
        nonlocal cur
        if cur is not None:
            reqs.append(cur)
            cur = None

    for raw in req_path.read_text(encoding="utf-8").splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped:
            cur_key = None
            continue
        if stripped.startswith("#"):
            continue

        header = None
        if stripped.startswith("[file:") and stripped.endswith("]"):
            header = stripped[len("[file:"):-1].strip()
        if header is not None:
            _flush()
            cur = {"pattern": header, "required": True,
                   "produced_by": "", "description": "", "manual": ""}
            cur_key = None
            continue

        # Continuation line: indented (starts with whitespace in the raw line)
        # and we're currently accumulating a value.
        is_indented = raw[:1] in (" ", "\t")
        if is_indented and cur is not None and cur_key is not None:
            cur[cur_key] = (cur[cur_key] + " " + stripped).strip()
            continue

        # Otherwise expect "key: value".
        if ":" not in stripped:
            cur_key = None
            continue
        key, _, value = stripped.partition(":")
        key = key.strip().lower()
        value = value.strip()

        if cur is None:
            # Top-level metadata (outside any [file:] block).
            if key == "manual_steps_written":
                date_written = value
            continue

        if key == "required":
            cur["required"] = value.strip().lower() not in ("no", "false", "0")
            cur_key = None
        elif key in ("produced_by", "description", "manual"):
            cur[key] = value
            cur_key = key
        else:
            cur_key = None

    _flush()
    return reqs, date_written


def _missing_required(data_dir: Path, reqs: list[dict]) -> list[dict]:
    """Return the requirement dicts whose pattern matches NO file in data_dir.
    Only requirements with required=True are considered."""
    missing: list[dict] = []
    for r in reqs:
        if not r.get("required", True):
            continue
        if not any(data_dir.glob(r["pattern"])):
            missing.append(r)
    return missing


def _report_missing(missing: list[dict], data_dir: Path,
                    date_written: str, req_name: str) -> None:
    """Pretty-print the missing files and their manual-download instructions."""
    print(f"[make] {len(missing)} required input file(s) missing from "
          f"{data_dir}:", flush=True)
    for r in missing:
        print(f"  - {r['pattern']}"
              + (f"  — {r['description']}" if r.get("description") else ""),
              flush=True)
        if r.get("manual"):
            print(f"      manual download: {r['manual']}", flush=True)
    if date_written:
        print(f"  (manual steps in {req_name} were written "
              f"{date_written}; re-verify if the site has changed since.)",
              flush=True)


# -----------------------------------------------------------------------------
# Hashing the data/ directory, to decide whether processing can be skipped.
# -----------------------------------------------------------------------------
def _hash_data_dir(data_dir: Path) -> str:
    """Return a hex digest summarizing the contents of `data_dir`.

    Every regular file under data_dir (recursively) contributes its relative
    path and its bytes to the digest, so adding, removing, renaming, or editing
    any input file changes the result. Two files are deliberately excluded so
    the cache isn't perturbed by our own bookkeeping:
      - the stored hash file itself (DATA_HASH_NAME), and
      - a legacy affiliation map (AFFILIATION_MAP_NAME) that an older build may
        have left in data/ — it was an output, not a processor input. The
        current builder no longer produces it.
    Files are processed in sorted relative-path order for a stable digest."""
    import hashlib

    excluded = {DATA_HASH_NAME, AFFILIATION_MAP_NAME}
    h = hashlib.sha256()
    files = sorted(
        (p for p in data_dir.rglob("*") if p.is_file()),
        key=lambda p: p.relative_to(data_dir).as_posix(),
    )
    for p in files:
        rel = p.relative_to(data_dir).as_posix()
        # Exclude by relative path so e.g. data/affiliation_map.txt is ignored
        # but a same-named file deeper in a subfolder would still count.
        if rel in excluded:
            continue
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        with p.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        h.update(b"\0")
    return h.hexdigest()


def _hash_processor(processor: Path) -> str:
    """Return a hex digest of the processor script, so that a processor that
    has been edited or updated is run again on data that has not changed.

    Line endings are left out of it: a checkout that turns LF into CRLF, or
    back, has not changed the script."""
    import hashlib

    return hashlib.sha256(
        processor.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _read_stored_hash(data_dir: Path) -> tuple[str | None, str | None]:
    """Return the hashes stored on the previous run, (data/, processor), each
    None if absent or unreadable.

    DATA_HASH_NAME holds the data/ hash on its first line and, on its second,
    "processor <hash>". A file written before the processor was hashed has
    only the first."""
    hp = data_dir / DATA_HASH_NAME
    if not hp.is_file():
        return None, None
    try:
        lines = hp.read_text(encoding="utf-8").split("\n")
    except OSError:
        return None, None
    data = lines[0].strip() or None
    processor = None
    for line in lines[1:]:
        key, _, value = line.strip().partition(" ")
        if key == "processor" and value.strip():
            processor = value.strip()
    return data, processor


def _write_stored_hash(data_dir: Path, digest: str,
                       processor_digest: str) -> None:
    """Persist the two hashes into data/ as DATA_HASH_NAME (best-effort)."""
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        (data_dir / DATA_HASH_NAME).write_text(
            f"{digest}\nprocessor {processor_digest}\n", encoding="utf-8")
    except OSError as e:
        print(f"[make]   note: could not write data hash "
              f"({DATA_HASH_NAME}): {e}", flush=True)


# -----------------------------------------------------------------------------
# Running a child script (downloader / processor) with live-streamed output.
# -----------------------------------------------------------------------------
def _papers_present(conference_json: Path, data_dir: Path) -> bool:
    """Return True iff at least one talk in `conference_json` carries a
    `paper` reference whose source file resolves (relative to `data_dir`)
    to a file on disk.

    A `paper` is an object {"file": "<name>", "pages": [first, last]};
    `file` is the source PDF the builder slices the page range out of.
    A missing JSON, a JSON without talks, no `paper` fields at all, or
    every referenced file being absent → False. The dual build is
    triggered only when there's at least one real source to embed, so a
    conference that doesn't ship a book of papers gets the same
    single-output build as before this feature."""
    import json

    if not conference_json.is_file():
        return False
    try:
        data = json.loads(conference_json.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    for s in data.get("sessions") or []:
        for t in s.get("talks") or []:
            ref = t.get("paper")
            if not isinstance(ref, dict):
                continue
            name = ref.get("file")
            if name and (data_dir / name).is_file():
                return True
    return False


def _run_script(path: Path, cwd: Path) -> None:
    """Run a .py file as a fresh child Python process from `cwd`, streaming its
    output here live. Used for the downloader and the processor so their verbose
    logs show up and their module-level state never collides with this process
    or the builder's."""
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    proc = subprocess.Popen(
        [sys.executable, str(path)],
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    assert proc.stdout is not None
    for line in proc.stdout:
        sys.stdout.write(line)
        sys.stdout.flush()
    rc = proc.wait()
    if rc != 0:
        _die(f"{path.name} exited with code {rc}.")


def _import_module(path: Path, mod_name: str):
    """Import a .py file as a uniquely-named module (used for the builder).

    Each call gets a fresh module, so calling twice — once for the normal
    build and once for the papers-embedded build with a different env var
    set — re-executes the builder top-to-bottom both times. The builder
    reads its inputs at import time, so a fresh import is the simplest
    way to get a clean second build without restructuring the builder."""
    parent = str(path.parent)
    if parent not in sys.path:
        sys.path.insert(0, parent)
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        _die(f"couldn't load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _run_builder(mod_name: str, env_overrides: dict | None = None) -> None:
    """Run the shared builder once. Imports it fresh under `mod_name` so
    a repeat call with different env vars re-executes the builder
    top-to-bottom and re-reads the staged JSON. The builder's main()
    writes BUILT_HTML_NAME alongside itself in SCRIPTS_DIR."""
    saved_argv = sys.argv
    saved_env: dict[str, str | None] = {}
    if env_overrides:
        for k, v in env_overrides.items():
            saved_env[k] = os.environ.get(k)
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    sys.argv = [str(BUILDER)]
    try:
        bld = _import_module(BUILDER, mod_name)
        bld.main()
    finally:
        sys.argv = saved_argv
        for k, prev in saved_env.items():
            if prev is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = prev


# -----------------------------------------------------------------------------
# Main
# -----------------------------------------------------------------------------
def _build_one(subdir_name: str, force_download: bool, force_process: bool) -> "None":
    """Build a single conference's app for the subdirectory `subdir_name`.

    This is the per-conference body; main() calls it once per subdirectory named
    on the command line. Step labels below remain "Step N/5" for each individual
    conference's build."""
    # Let the (possibly CLI-overridden) value drive the step-3 cache check below,
    # which reads the module-level FORCE_PROCESS.
    global FORCE_PROCESS
    FORCE_PROCESS = force_process

    subdir = _conference_dir(subdir_name)
    # A conference still in the earlier layout is moved into builder/ first.
    _adopt_old_layout(subdir)
    builder_dir = _builder_dir(subdir)
    if not builder_dir.is_dir():
        _die(f"{subdir} has no {BUILDER_DIRNAME}/ directory: a conference's "
             f"downloader, processor and manifest go in "
             f"{subdir.name}/{BUILDER_DIRNAME}/.")
    # How messages name that directory, e.g. "cleo2026/builder".
    where = f"{subdir.name}/{BUILDER_DIRNAME}"

    data_dir = subdir / DATA_DIRNAME
    req_name = REQUIREMENTS_NAME
    req_path = builder_dir / req_name
    final_html_name = _built_app_names(subdir.name)[0]

    downloader = _find_one(builder_dir, "fetch", "downloader")
    processor = _find_one(builder_dir, "process", "processor")

    # The program as the processor last wrote it, e.g.
    # cleo2025/builder/conference_data.json. It is what we look for to decide
    # whether processing can be skipped, and the file we stage into
    # SCRIPTS_DIR for the builder.
    conference_json_name = DATA_JSON_NAME
    conference_json = builder_dir / conference_json_name
    staged_json = SCRIPTS_DIR / DATA_JSON_NAME
    built_html = SCRIPTS_DIR / BUILT_HTML_NAME
    final_html = subdir / final_html_name

    # Requirements manifest is what tells us which files must exist in data/.
    reqs: list[dict] = []
    date_written = ""
    if req_path.exists():
        reqs, date_written = _parse_requirements(req_path)
    else:
        print(f"[make] WARNING: no {req_name} in {builder_dir}; cannot "
              "verify required inputs. Proceeding without that safety check.",
              flush=True)

    print(f"[make] === Building '{subdir.name}' "
          f"(FORCE_DOWNLOAD={force_download}, "
          f"FORCE_PROCESS={force_process}) ===", flush=True)

    # ----------------------------------------------------------- 1. download?
    # Decide whether to download. With FORCE_DOWNLOAD on we always do. With it
    # off we download only if the requirements manifest reports something
    # missing; if everything's present we skip the slow browser step.
    if force_download:
        do_download = True
        print("[make] === Step 1/5: FORCE_DOWNLOAD is on — downloading ===",
              flush=True)
    else:
        data_dir.mkdir(parents=True, exist_ok=True)
        missing = _missing_required(data_dir, reqs) if reqs else []
        if reqs and not missing:
            do_download = False
            print("[make] === Step 1/5: all required inputs present — "
                  "SKIPPING download ===", flush=True)
        else:
            do_download = True
            if reqs:
                print("[make] === Step 1/5: required inputs missing — "
                      "downloading ===", flush=True)
                _report_missing(missing, data_dir, date_written, req_name)
            else:
                print("[make] === Step 1/5: no requirements manifest — "
                      "downloading to be safe ===", flush=True)

    if do_download:
        print(f"[make] running downloader {downloader.name} …", flush=True)
        _run_script(downloader, cwd=builder_dir)

    # ------------------------------------------- 2. verify required files
    # Regardless of whether we downloaded or skipped, the required inputs must
    # now be present before we try to process. This catches a download that
    # silently failed to produce a file, as well as a skip premised on a stale
    # or incomplete data/ directory.
    print("[make] === Step 2/5: verifying required input files ===", flush=True)
    if reqs:
        missing = _missing_required(data_dir, reqs)
        if missing:
            _report_missing(missing, data_dir, date_written, req_name)
            why = ("The downloader ran but did not produce them"
                   if do_download else "No download was attempted")
            _die(f"required input file(s) still missing from {data_dir} after "
                 f"the download step. {why}; fetch them (see the manual steps "
                 "above) or run with --force-download.")
        print(f"[make] all required input files present in "
              f"{data_dir.name}/.", flush=True)
    else:
        print(f"[make] (no {req_name}; skipping verification.)",
              flush=True)

    # ------------------------------------------------------------- 3. process
    # Decide whether we can skip the processor. We can skip when: FORCE_PROCESS
    # is off, the conference's conference_data.json already exists in its
    # builder/ directory, hashes were stored on a previous run, and fresh hashes of
    # data/ and of the processor script match them (i.e. the inputs are
    # byte-for-byte unchanged, and so is what reads them). Otherwise we run the
    # processor. In ALL cases we (re)store the hashes afterwards so the next
    # run can use them.
    print(f"[make] === Step 3/5: processing with {processor.name} ===",
          flush=True)

    current_hash = _hash_data_dir(data_dir)
    processor_hash = _hash_processor(processor)
    stored_hash, stored_processor_hash = _read_stored_hash(data_dir)

    if FORCE_PROCESS:
        do_process = True
        print("[make] FORCE_PROCESS is on — processing.", flush=True)
    elif not conference_json.exists():
        do_process = True
        print(f"[make] no existing {conference_json_name} in {where}/ — "
              "processing.", flush=True)
    elif stored_hash is None:
        do_process = True
        print(f"[make] no stored data hash ({DATA_HASH_NAME}) — processing.",
              flush=True)
    elif stored_hash != current_hash:
        do_process = True
        print("[make] data/ has changed since the last run — processing.",
              flush=True)
    elif stored_processor_hash != processor_hash:
        # Also the case when the stored file predates the processor's hash:
        # whether the processor has changed since is then not known.
        do_process = True
        print(f"[make] {processor.name} has changed since the last run — "
              "processing.", flush=True)
    elif _predates_nested_talks(conference_json):
        do_process = True
        print(f"[make] {conference_json_name} predates talks being nested "
              "under their sessions — processing.", flush=True)
    else:
        do_process = False
        print(f"[make] data/ and {processor.name} unchanged and "
              f"{conference_json_name} present — SKIPPING processing, "
              "reusing existing JSON.", flush=True)

    if do_process:
        _run_script(processor, cwd=builder_dir)
        # The processor writes conference_data.json beside itself.
        if not conference_json.exists():
            _die(f"processor finished but no {conference_json_name} was "
                 f"produced in {where}/.")
        # The processor may have rewritten files in data/; recompute so the
        # stored hash reflects the post-processing state of the inputs.
        current_hash = _hash_data_dir(data_dir)

    # Store the hashes either way: after a real run they capture the current
    # inputs and processor; after a skip they (re-)affirm the cache (e.g. if the
    # hash file was missing for some other reason it gets written, though a
    # missing hash forces a run above — this mainly normalizes the stored value).
    _write_stored_hash(data_dir, current_hash, processor_hash)

    # --------------------------------------------- 4. stage JSON + build
    # The builder reads conference_data.json from beside itself in SCRIPTS_DIR,
    # so copy the conference's there (backing up any copy already there first).
    print(f"[make] === Step 4/5: staging {where}/{conference_json_name} into "
          f"scripts/ and building with {BUILDER.name} ===", flush=True)
    backup_json = None
    if staged_json.exists():
        backup_json = SCRIPTS_DIR / (DATA_JSON_NAME + ".make_bak")
        print(f"[make] a {DATA_JSON_NAME} already exists in scripts/; "
              f"backing it up to {backup_json.name}", flush=True)
        shutil.move(str(staged_json), str(backup_json))
    shutil.copy2(str(conference_json), str(staged_json))

    # The papers-embedded variant: <slug>_app_papers.html — `_papers`
    # appended before the extension. Built in addition to the normal
    # output when at least one talk has a `paper` field that resolves to
    # a file on disk.
    final_html_papers = subdir / _built_app_names(subdir.name)[1]
    do_papers_build = _papers_present(conference_json, data_dir)
    n_steps = 6 if do_papers_build else 5

    try:
        # The builder reads conference_data.json at IMPORT time, so the JSON
        # must already be staged in scripts/ before we import it — which it is now.
        ids_env = {IDS_FILE_ENV: str(builder_dir / IDS_NAME),
                   DATA_DIR_ENV: str(data_dir)}
        _run_builder("make_builder", env_overrides=ids_env)
        if not built_html.exists():
            _die(f"builder finished but {built_html} was not produced.")

        # --------------------------------- 5. move results into subdirectory
        print(f"[make] === Step 5/{n_steps}: moving result to "
              f"{final_html.name} in {subdir.name}/ ===", flush=True)
        if final_html.exists():
            final_html.unlink()
        shutil.move(str(built_html), str(final_html))
        # (The builder keeps the affiliation map in memory and writes no
        # affiliation_map.txt, so there is nothing else to move here.)

        # ----------------------------- 6. papers-embedded build (optional)
        if do_papers_build:
            print(f"[make] === Step 6/{n_steps}: per-talk papers detected — "
                  f"building {final_html_papers.name} with embedded blobs "
                  "===", flush=True)
            _run_builder(
                "make_builder_papers",
                env_overrides={
                    PAPERS_MODE_ENV: "1",
                    PAPERS_DATA_DIR_ENV: str(data_dir),
                    **ids_env,
                })
            if not built_html.exists():
                _die(f"papers builder finished but {built_html} "
                     "was not produced.")
            if final_html_papers.exists():
                final_html_papers.unlink()
            shutil.move(str(built_html), str(final_html_papers))
    finally:
        # Always clean up the staged JSON copy and restore any backup.
        if staged_json.exists():
            staged_json.unlink()
        if backup_json and backup_json.exists():
            shutil.move(str(backup_json), str(staged_json))

    print(f"[make] DONE -> {final_html}", flush=True)
    if do_papers_build:
        size_mb = final_html_papers.stat().st_size / (1024 * 1024)
        print(f"[make] DONE -> {final_html_papers} ({size_mb:.1f} MB)",
              flush=True)


def main() -> "None":
    subdir_names, force_download, force_process = _parse_args()

    if not BUILDER.exists():
        _die(f"builder not found: {BUILDER} "
             "(expected build_conference_app.py in scripts/)")

    if len(subdir_names) == 1:
        _build_one(subdir_names[0], force_download, force_process)
        return

    # Multiple subdirectories: build each in turn. One conference's failure
    # (via _die -> SystemExit) would abort the whole run, so catch SystemExit
    # per conference, keep going, and report a summary at the end.
    print(f"[make] ===== building {len(subdir_names)} conferences: "
          f"{', '.join(subdir_names)} =====", flush=True)
    failures: list[tuple[str, str]] = []
    for i, name in enumerate(subdir_names, 1):
        print(f"[make] ===== conference {i}/{len(subdir_names)}: "
              f"{name} =====", flush=True)
        try:
            _build_one(name, force_download, force_process)
        except SystemExit as e:
            # _die() raises SystemExit after printing its own ERROR line.
            failures.append((name, str(e.code)))
            print(f"[make] ===== {name} FAILED — continuing with the rest "
                  "=====", flush=True)
        print(flush=True)

    built = len(subdir_names) - len(failures)
    print(f"[make] ===== summary: {built}/{len(subdir_names)} built "
          "successfully =====", flush=True)
    if failures:
        for name, _code in failures:
            print(f"[make]   FAILED: {name}", flush=True)
        raise SystemExit(1)


if __name__ == "__main__":
    main()