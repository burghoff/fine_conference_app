#!/usr/bin/env python3
"""update_builders.py — bring this copy's builders up to date with GitHub.

    python scripts/update_builders.py            # update
    python scripts/update_builders.py --check    # only say what it would do

"Builders" are what make_app.py runs: each conference's downloader, processor
and requirements manifest, and the shared scripts they are built with. This
script compares them with the main branch of the project on GitHub, adds the
files this copy does not have (a conference curated since, say) and replaces
the ones that have changed there. make_app_gui.py does the same from its
"Update conference builders" button.

What it will not do:

  - Replace a file that was changed here. A file that differs from GitHub's
    is replaced only if its contents are a version GitHub has had, which is
    to say an older one, untouched. Anything else was edited on this machine:
    it is kept, and named.
  - Delete anything. A conference GitHub has dropped stays here.
  - Touch what is not a builder: data/, the built programs and apps, and
    conferences/private/ are never in the repository, and the tests and the
    documentation are left out.
  - Work in a git clone, where `git pull` is the way to update.

Whether a file is an untouched older version is asked of GitHub, by the hash
of its contents, which is all of a local file that ever leaves the machine.
GitHub answers only so many questions an hour, so the hashes it did not know
(the files changed here) are remembered in .update_builders_cache, beside
this script in scripts/, and not asked about again. The same file notes when this copy
was last brought up to date, for last_updated(). Deleting it costs a few more
requests the next time, and that date, nothing else.

All the files of an update are downloaded and checked before the first one is
written, so an update that fails part of the way has changed nothing.

It needs only the standard library, and no git.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

# The copy this script updates: it sits in that copy's scripts/.
ROOT = Path(__file__).resolve().parent.parent
REPO = "burghoff/fine_conference_app"
BRANCH = "main"
# What is updated: everything under these directories ...
UPDATED = ("scripts/", "conferences/")
# ... but for these, and for built apps (*_app.html), which are no builders.
LEFT_OUT = ("scripts/tests/", "scripts/docs/")
# A file that differs from GitHub's costs one request to tell whether it was
# changed here. GitHub allows a caller without an account 60 requests an
# hour, so no more than this many files are asked about in one run; the rest
# are kept as they are, and asked about the next time.
MAX_LOOKUPS = 20
# The hashes GitHub did not know: the contents of files changed here. Kept
# in the copy's scripts/ (see _cache_path).
CACHE_NAME = ".update_builders_cache"
TIMEOUT = 30                # seconds, for each request


class UpdateError(Exception):
    """The update cannot go ahead. The message is for the user."""


class TooManyRequests(UpdateError):
    """GitHub will answer no more requests from here for now."""


def blob_sha(data: bytes) -> str:
    """The name git gives a file with these contents."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def wanted(path: str) -> bool:
    """Is this path of the repository one an update keeps up to date?"""
    parts = path.split("/")
    if "\\" in path or ":" in path or any(p in ("", ".", "..") for p in parts):
        return False            # nothing that could land outside this copy
    if path.endswith("_app.html") or path.startswith(LEFT_OUT):
        return False
    return any(path == u or (u.endswith("/") and path.startswith(u))
               for u in UPDATED)


class GitHub:
    """The three things an update asks of GitHub."""

    def __init__(self, repo: str = REPO, branch: str = BRANCH):
        self.api = f"https://api.github.com/repos/{repo}"
        self.raw = f"https://raw.githubusercontent.com/{repo}/{branch}"
        self.branch = branch

    def _open(self, url: str, missing_ok: bool = False):
        req = urllib.request.Request(url, headers={
            "User-Agent": "fine-conference-app-builder",
            "Accept": "application/vnd.github+json"})
        try:
            return urllib.request.urlopen(req, timeout=TIMEOUT)
        except urllib.error.HTTPError as e:
            if e.code == 404 and missing_ok:
                return None
            if e.code in (403, 429) and e.headers.get("X-RateLimit-Remaining") == "0":
                raise TooManyRequests(
                    "GitHub has had as many requests from this network as it "
                    "allows in an hour. Try again later.") from None
            raise UpdateError(f"GitHub answered {e.code} {e.reason} for {url}") from None
        except (urllib.error.URLError, OSError) as e:
            raise UpdateError(
                f"Could not reach GitHub: {getattr(e, 'reason', e)}") from None

    def tree(self) -> dict:
        """Every file on the branch: {path: the git name of its contents}."""
        with self._open(f"{self.api}/git/trees/{self.branch}?recursive=1") as r:
            try:
                listing = json.load(r)
            except ValueError:
                raise UpdateError("GitHub's list of files could not be read.") from None
        if listing.get("truncated") or not isinstance(listing.get("tree"), list):
            raise UpdateError("GitHub's list of files is incomplete.")
        return {e["path"]: e["sha"] for e in listing["tree"]
                if e.get("type") == "blob" and e.get("mode") in ("100644", "100755")}

    def has_blob(self, sha: str) -> bool:
        """Has the repository ever held a file with these contents?"""
        r = self._open(f"{self.api}/git/blobs/{sha}", missing_ok=True)
        if r is None:
            return False
        r.close()               # the answer is in the status; the body is not read
        return True

    def file(self, path: str) -> bytes:
        with self._open(f"{self.raw}/{urllib.parse.quote(path)}") as r:
            return r.read()


@dataclass
class Plan:
    """What an update would do, as check() found it."""
    new: list = field(default_factory=list)       # not here yet
    changed: list = field(default_factory=list)   # here, older, untouched
    kept: list = field(default_factory=list)      # here, and changed here
    unasked: list = field(default_factory=list)   # differs; could not ask
    same: int = 0                                 # already as on GitHub
    shas: dict = field(default_factory=dict)      # path -> what to expect

    @property
    def todo(self) -> list:
        return self.new + self.changed


def is_clone(root: Path = ROOT) -> bool:
    return (root / ".git").exists()


def _cache_path(root: Path) -> Path:
    return root / "scripts" / CACHE_NAME


def _read_cache(root: Path) -> tuple:
    """What CACHE_NAME holds: (the hashes of the files changed here, when
    this copy was last brought up to date or None)."""
    try:
        text = _cache_path(root).read_text(encoding="ascii")
    except (OSError, ValueError):
        return set(), None
    shas, when = set(), None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("updated "):
            try:
                when = datetime.datetime.fromisoformat(line.split(None, 1)[1])
            except ValueError:
                pass
        elif line and not line.startswith("#"):
            shas.add(line)
    return shas, when


def _write_cache(root: Path, shas: set, when) -> None:
    """Best effort: a copy that cannot be written to just asks again."""
    try:
        if shas or when:
            _cache_path(root).parent.mkdir(parents=True, exist_ok=True)
            _cache_path(root).write_text(
                "# update_builders.py: when this copy was last updated, and "
                "the hashes of\n# the files changed on this computer. Safe "
                "to delete.\n"
                + (f"updated {when.isoformat(timespec='seconds')}\n"
                   if when else "")
                + "".join(s + "\n" for s in sorted(shas)), encoding="ascii")
        elif _cache_path(root).exists():
            _cache_path(root).unlink()
    except OSError:
        pass


def last_updated(root: Path = ROOT):
    """When this copy was last brought up to date with GitHub: an update
    went through, or a check found nothing to update. None if it never was,
    or does not remember."""
    return _read_cache(root)[1]


def _now():
    return datetime.datetime.now().replace(microsecond=0)


def check(root: Path = ROOT, hub: GitHub | None = None) -> Plan:
    """Compare this copy with GitHub. Changes no builder."""
    if is_clone(root):
        raise UpdateError("This copy is a git clone, which git keeps up to "
                          "date: run `git pull` in it instead.")
    hub = hub or GitHub()
    plan = Plan()
    differing = []
    for path, sha in sorted(hub.tree().items()):
        if not wanted(path):
            continue
        plan.shas[path] = sha
        try:
            data = (root / path).read_bytes()
        except FileNotFoundError:
            plan.new.append(path)
            continue
        except OSError as e:
            raise UpdateError(f"Could not read {path}: {e}") from None
        # A copy checked out on Windows may have the line ends of its text
        # files turned into CRLF; the same file with LF is still the same
        # file, and LF is how GitHub has it.
        as_is = blob_sha(data)
        text = b"\0" not in data and b"\r\n" in data
        with_lf = blob_sha(data.replace(b"\r\n", b"\n")) if text else as_is
        if sha in (as_is, with_lf):
            plan.same += 1
        else:
            differing.append((path, with_lf))

    # Of a file that differs: untouched, and merely older, if GitHub knows
    # its contents; changed here if not. The second answer is remembered.
    before, when = _read_cache(root)
    local, asked, refused = set(), 0, False
    for path, mine in differing:
        if mine in before:
            plan.kept.append(path)
            local.add(mine)
            continue
        if refused or asked >= MAX_LOOKUPS:
            plan.unasked.append(path)
            continue
        asked += 1
        try:
            known = hub.has_blob(mine)
        except TooManyRequests:
            refused = True
            plan.unasked.append(path)
            continue
        if known:
            plan.changed.append(path)
        else:
            plan.kept.append(path)
            local.add(mine)
    # With nothing to fetch and nothing left unasked, this copy is as
    # GitHub has it (but for what was changed here), as of now.
    current = not plan.todo and not plan.unasked
    if current or local != before:
        _write_cache(root, local, _now() if current else when)
    return plan


def apply(plan: Plan, root: Path = ROOT, hub: GitHub | None = None,
          say=lambda line: None) -> None:
    """Carry out a plan: download every file in it, check each against what
    GitHub listed, and only then write them."""
    hub = hub or GitHub()
    got = {}
    for path in plan.todo:
        say(f"downloading {path}")
        data = hub.file(path)
        if blob_sha(data) != plan.shas[path]:
            raise UpdateError(
                f"{path} is not the file GitHub listed a moment ago: the "
                "project was probably updated just now. Nothing was changed; "
                "try again.")
        got[path] = data
    for path, data in got.items():
        target = root / path
        fresh = target.with_name(target.name + ".new")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            fresh.write_bytes(data)
            os.replace(fresh, target)
        except OSError as e:
            raise UpdateError(f"Could not write {path}: {e}") from None
    _write_cache(root, _read_cache(root)[0], _now())


def report(plan: Plan, say) -> None:
    """Say what a plan holds, a line for each file it would touch or keep."""
    for path in plan.new:
        say(f"new: {path}")
    for path in plan.changed:
        say(f"updated on GitHub: {path}")
    for path in plan.kept:
        say(f"changed here, kept as it is: {path}")
    for path in plan.unasked:
        say(f"differs from GitHub's, kept for now: {path}")
    if plan.unasked:
        say(f"GitHub could not be asked about {len(plan.unasked)} file(s) "
            "this time; update again in an hour for those.")
    if not plan.todo:
        say("Nothing to update." if plan.kept or plan.unasked else
            "Everything is up to date.")


def main() -> None:
    args = sys.argv[1:]
    if any(a not in ("--check",) for a in args):
        print(__doc__)
        raise SystemExit(0 if set(args) <= {"-h", "--help"} else 1)

    def say(line):
        print(f"[update] {line}", flush=True)

    try:
        say(f"comparing with github.com/{REPO} ({BRANCH}) …")
        plan = check()
        report(plan, say)
        if plan.todo and "--check" not in args:
            apply(plan, say=say)
            say(f"{len(plan.new)} file(s) added, {len(plan.changed)} updated.")
    except UpdateError as e:
        say(f"ERROR: {e}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
