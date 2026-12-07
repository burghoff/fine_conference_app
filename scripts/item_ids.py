#!/usr/bin/env python3
"""
The ids the built app gives its sessions and talks, kept steady from one build
of a conference to the next.

A saved schedule, a note and a sync code all refer to items by id, so an item
has to keep its id when the program around it changes: when a placeholder title
is replaced by the real one, a typo is fixed, a talk moves to another slot or
another session, or other items are added and removed.

No property of an item survives all of that, so ids are REMEMBERED rather than
recomputed. Each build of a conference reads the ids file the previous build
left (one per conference, next to its data), works out which item of the new
program each remembered item has become, and hands the id on. An item that is
new gets a fresh id; one that has gone is kept in the file, so it gets its id
back if it returns.

What identifies an item, strongest first:

  1. its title, when it is a real one (not "TBA" and the like) -- exactly, or
     nearly so when one clear counterpart exists;
  2. for a session, the talks it holds;
  3. its presenter (a session's presider);
  4. its time slot and room;
  5. its place in the program, as a last resort: the items of a session (or
     slot) that nothing else tells apart keep their ids in program order, as
     long as there are as many of them as before.

A weaker key never overrules a stronger one: an item found by its slot or its
place is not the same item if its presenter is someone else, or if its real
title is a different one and nothing else speaks for it. Where several items
share a key (a presenter with two talks, six breaks with one title), the next
keys tell them apart, a talk's session among them.

With no ids file -- the first build of a conference -- every id is derived from
the item itself (see stable_ids).

The ids file holds program content (titles, names), so it stays out of version
control, like the data it sits beside. Deleting it starts the ids afresh.
"""
from __future__ import annotations

import difflib
import hashlib
import html
import json
import os
import re
import unicodedata
from collections import Counter
from pathlib import Path

_ID_LETTERS = "abcdefghijklmnopqrstuvwxyz"
_ID_LENGTH = 8

# Two real titles this alike (0..1) are one title, edited.
_ALIKE = 0.85
# Two real titles less alike than this are different titles.
_UNLIKE = 0.5
# A near match counts only if no rival comes within this of it.
_MARGIN = 0.08

# A title that says nothing yet. Matched against the title's words (lowercase,
# punctuation dropped).
_PLACEHOLDER_RE = re.compile(
    r"(?:tba|tbd|tbc|n a|na|untitled|pending"
    r"|to be (?:announced|determined|confirmed|decided|defined)"
    r"|(?:(?:invited|keynote|plenary|contributed|tutorial|poster) )?"
    r"(?:talk|presentation|lecture|speaker|title)"
    r"(?: \d+)?"
    r"(?: (?:tba|tbd|tbc|pending"
    r"|to be (?:announced|determined|confirmed|decided|defined)))?)")

_ROMAN = {"i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x", "xi",
          "xii", "xiii", "xiv", "xv"}


# =============================================================================
# Ids derived from the item itself (a conference's first build)
# =============================================================================
def title_key(title) -> str:
    """A title reduced to its letters and digits: entities decoded, accents,
    case, punctuation and spacing dropped."""
    text = unicodedata.normalize("NFKD", html.unescape(str(title or "")))
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def hash_id(prefix: str, *parts: str) -> str:
    """`prefix` + _ID_LENGTH lowercase letters hashed from `parts`."""
    n = int.from_bytes(
        hashlib.sha256("\x1f".join(parts).encode("utf-8")).digest()[:8], "big")
    letters = []
    for _ in range(_ID_LENGTH):
        n, r = divmod(n, len(_ID_LETTERS))
        letters.append(_ID_LETTERS[r])
    return prefix + "".join(letters)


def stable_ids(items: list, prefix: str,
               parents: list | None = None) -> tuple[list, dict]:
    """One id per item (same order as `items`), unique, and dependent on as
    little as possible:

      1. the title alone, when no other item has that title;
      2. the title and start time, for items that share a title;
      3. those and the parent (`parents`: one key per item, e.g. a talk's
         session), for items that share both -- placeholder talks and breaks
         running in parallel sessions;
      4. those and the place in program order among the items still tied.

    The tie-breaks are VALUES (the start time itself, not a rank by start
    time). Only step 4 is a rank, and only for items nothing else tells apart.
    Returns (ids, how many items were settled at each step)."""
    titles = [title_key(it.get("title")) for it in items]
    starts = [str(it.get("start_ts") or "") for it in items]
    ids = [hash_id(prefix, t) for t in titles]

    def clashes() -> list:
        groups: dict = {}
        for i, value in enumerate(ids):
            groups.setdefault(value, []).append(i)
        return [g for g in groups.values() if len(g) > 1]

    count = {"title": len(items), "start": 0, "parent": 0, "order": 0}
    for group in clashes():
        for i in group:
            ids[i] = hash_id(prefix, titles[i], starts[i])
        count["title"] -= len(group)
        count["start"] += len(group)
    last = "start"
    if parents is not None:
        for group in clashes():
            for i in group:
                ids[i] = hash_id(prefix, titles[i], starts[i], "in", str(parents[i] or ""))
            count["start"] -= len(group)
            count["parent"] += len(group)
        last = "parent"
    for group in clashes():
        for place, i in enumerate(group, 1):         # `group` is in program order
            ids[i] = hash_id(prefix, titles[i], starts[i], str(place))
        count[last] -= len(group)
        count["order"] += len(group)
    # What can be left: items tied on title and start in two parents at once
    # (step 4 numbers each parent's from 1), or two inputs hashing alike.
    # Re-roll those, numbered across all of them, until every id is distinct.
    salt = 0
    while clashes():
        salt += 1
        tied = sorted(i for group in clashes() for i in group)
        for place, i in enumerate(tied, 1):
            ids[i] = hash_id(prefix, titles[i], starts[i], str(place), str(salt))
    return ids, count


# =============================================================================
# What is known about one item: remembered from the last build, or read now
# =============================================================================
def _words(text) -> tuple:
    """The words of a title or a name: lowercase, accents and punctuation gone."""
    text = unicodedata.normalize("NFKD", html.unescape(str(text or ""))).casefold()
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return tuple(re.findall(r"[^\W_]+", text))


class _Item:
    __slots__ = ("id", "title", "words", "text", "key", "real", "who", "names",
                 "start", "end", "room", "session", "place", "gone",
                 "mate", "by")

    def __init__(self, title="", who="", start="", end="", room="", place=0,
                 session=None, id=None, gone=False):
        self.id = id
        self.title = str(title or "")
        self.words = _words(self.title)
        self.text = " ".join(self.words)
        self.key = title_key(self.title)
        self.real = bool(self.words) and not _PLACEHOLDER_RE.fullmatch(self.text)
        self.who = str(who or "")
        self.names = _words(self.who)
        self.start = str(start or "")
        self.end = str(end or "")
        self.room = " ".join(_words(room))
        self.session = session        # a talk's session, as that session's id
        self.place = place            # position in the program
        self.gone = bool(gone)        # remembered, but not in the last build
        self.mate = None              # the item it has been paired with
        self.by = ""                  # what paired them, when not evident

    def record(self, raw_room: str) -> dict:
        rec = {"title": self.title, "who": self.who, "start": self.start,
               "end": self.end, "room": raw_room, "place": self.place}
        if self.session is not None:
            rec["session"] = self.session
        return rec


def _presenter(talk: dict) -> str:
    for field in ("speaker", "presenter", "first_author"):
        value = talk.get(field)
        if isinstance(value, str) and value.strip():
            return value.strip()
    for author in talk.get("authors") or []:
        name = author.get("name") if isinstance(author, dict) else author
        return name.strip() if isinstance(name, str) else ""
    return ""


# =============================================================================
# How two items compare
# =============================================================================
def _labels(words: tuple) -> list:
    """The parts of a title that number it ("Part 2", "Session IV", "Poster
    Session B"): a different number is a different item, however alike the
    rest."""
    found = [w for w in words if w.isdigit() or (len(w) > 1 and w in _ROMAN)]
    if words and (len(words[-1]) == 1) and not words[-1].isdigit():
        found.append(words[-1])
    return sorted(found)


def _likeness(a: _Item, b: _Item) -> float:
    """How alike two titles are, 0..1."""
    if a.key == b.key:
        return 1.0
    if _labels(a.words) != _labels(b.words):
        return 0.0
    matcher = difflib.SequenceMatcher(None, a.text, b.text, autojunk=False)
    if matcher.real_quick_ratio() < _UNLIKE or matcher.quick_ratio() < _UNLIKE:
        return 0.0
    score = matcher.ratio()
    short, long = sorted((a.words, b.words), key=len)
    if len(short) >= 4 and long[:len(short)] == short:
        score = max(score, 0.9)       # one continues the other (a subtitle)
    return score


def _same_title(o: _Item, n: _Item):
    """True / False, or None when either title is a placeholder or the two are
    neither clearly alike nor clearly different."""
    if not (o.real and n.real):
        return None
    score = _likeness(o, n)
    return True if score >= _ALIKE else False if score < _UNLIKE else None


def _same_person(o: _Item, n: _Item):
    """True / False, or None when either is unnamed or the names only partly
    agree (a shared surname with different given names)."""
    a, b = o.names, n.names
    if not (a and b):
        return None
    if set(a) == set(b):
        return True
    shared = {w for w in set(a) & set(b) if len(w) > 1}
    if not shared:
        return False
    rest_a = [w for w in a if w not in shared]
    rest_b = [w for w in b if w not in shared]
    short, long = sorted((rest_a, rest_b), key=len)
    for w in short:                   # an initial stands for the full name
        if not any(w == v or (min(len(w), len(v)) == 1 and w[0] == v[0])
                   for v in long):
            return None
    return True


def _always(o: _Item, n: _Item) -> bool:
    return True


def _ok_by_person(o: _Item, n: _Item) -> bool:
    """Same presenter. A different real title is then a retitled talk only if
    it is still in the same session or at the same time."""
    if _same_title(o, n) is not False:
        return True
    return bool((o.session and o.session == n.session)
                or (o.start and o.start == n.start))


def _ok_by_place(o: _Item, n: _Item) -> bool:
    """Same slot, or same place in the program. Not the same item if someone
    else presents it, or if its real title is another and the presenter does
    not vouch for it."""
    person = _same_person(o, n)
    if person is False:
        return False
    return _same_title(o, n) is not False or person is True


# Keys: what a group of items is split by. A falsy value means "no such key".
def _k_title(x):    return x.key if x.real else None
def _k_person(x):   return "".join(x.names) or None
def _k_session(x):  return x.session or None
def _k_slot(x):     return (x.start, x.end, x.room) if x.start else None
def _k_start(x):    return x.start or None
def _k_room(x):     return x.room or None
def _k_dayroom(x):  return (x.start[:10], x.room) if x.start and x.room else None
def _k_day(x):      return x.start[:10] or None
def _k_wording(x):  return ("is", x.key)          # any title, a placeholder too
def _k_in_slot(x):  return (x.session,) + _k_slot(x) if x.session and x.start else None
def _k_in_start(x): return (x.session, x.start) if x.session and x.start else None


def _order(x):
    return (x.start, x.place)


# =============================================================================
# Pairing remembered items with the program's
# =============================================================================
def _free(items) -> list:
    return [x for x in items if x.mate is None]


def _pair(o: _Item, n: _Item, ok, by: str = "") -> None:
    if o.mate is None and n.mate is None and ok(o, n):
        o.mate, n.mate = n, o
        n.by = by


def _cells(olds, news, key) -> list:
    """`olds` and `news` split by `key`: one ([olds], [news]) per value that
    items on both sides have."""
    cells: dict = {}
    for side, group in enumerate((olds, news)):
        for item in group:
            value = key(item)
            if value:
                cells.setdefault(value, ([], []))[side].append(item)
    return [cell for cell in cells.values() if cell[0] and cell[1]]


def _settle(olds, news, keys, ok, deep: bool = True) -> None:
    """Pair remembered items with new ones that share keys[0]. A value held by
    exactly one item on each side pairs them. A value held by more is settled
    among those items by the rest of `keys` (unless not `deep`). Items that do
    not share keys[0] are never paired here. Every pairing has to pass `ok`."""
    for o_cell, n_cell in _cells(_free(olds), _free(news), keys[0]):
        if len(o_cell) == 1 and len(n_cell) == 1:
            _pair(o_cell[0], n_cell[0], ok)
        elif deep:
            _tell_apart(o_cell, n_cell, keys[1:], ok)


def _tell_apart(olds, news, keys, ok) -> None:
    """Pair items that already share a key, using each further key in turn to
    narrow them down. When the keys run out and as many are left on each side,
    they pair in program order."""
    for k, key in enumerate(keys):
        for o_cell, n_cell in _cells(_free(olds), _free(news), key):
            if len(o_cell) == 1 and len(n_cell) == 1:
                _pair(o_cell[0], n_cell[0], ok)
            else:
                _tell_apart(o_cell, n_cell, keys[k + 1:], ok)
    olds, news = _free(olds), _free(news)
    if olds and len(olds) == len(news):
        for o, n in zip(sorted(olds, key=_order), sorted(news, key=_order)):
            _pair(o, n, ok)


def _pair_alike(olds, news) -> None:
    """Pair items whose real titles are nearly the same, where each is the
    other's one clear counterpart."""
    olds = [o for o in _free(olds) if o.real]
    news = [n for n in _free(news) if n.real]
    if not olds or not news:
        return
    index: dict = {}
    for j, n in enumerate(news):
        for w in set(n.words):
            if len(w) >= 4:
                index.setdefault(w, []).append(j)
    scored = []
    for i, o in enumerate(olds):
        votes: Counter = Counter()
        for w in set(o.words):
            listed = index.get(w, ())
            if len(w) >= 4 and len(listed) <= 200:   # skip words found everywhere
                votes.update(listed)
        for j, _ in votes.most_common(12):
            score = _likeness(o, news[j])
            if score >= _ALIKE - _MARGIN:
                scored.append((score, i, j))
    rivals_o: dict = {}
    rivals_n: dict = {}
    for score, i, j in scored:
        rivals_o.setdefault(i, []).append(score)
        rivals_n.setdefault(j, []).append(score)
    for score, i, j in sorted(scored, key=lambda s: (-s[0], s[1], s[2])):
        if score < _ALIKE:
            break
        near = score - _MARGIN
        if (sum(s > near for s in rivals_o[i]) == 1
                and sum(s > near for s in rivals_n[j]) == 1):
            _pair(olds[i], news[j], _always)


def _pair_by_talks(olds, news, old_talks, new_talks, parent) -> None:
    """Pair sessions that hold the same talks. `news` is every new session, and
    new_talks[i] sits in news[parent[i]]. An old session pairs with the new one
    most of its talks are now in, when that new session got more talks from it
    than from any other and they are at least half of the smaller of the two."""
    open_old = {o.id: o for o in _free(olds)}
    if not open_old:
        return
    shared: Counter = Counter()
    for i, t in enumerate(new_talks):
        if (t.mate is not None and t.mate.session in open_old
                and news[parent[i]].mate is None):
            shared[(t.mate.session, parent[i])] += 1
    size_old = Counter(t.session for t in old_talks)
    size_new = Counter(parent)
    best_for_old: dict = {}
    best_for_new: dict = {}
    for (old_id, j), n in shared.items():
        best_for_old.setdefault(old_id, []).append((n, j))
        best_for_new.setdefault(j, []).append((n, old_id))

    def top(found):
        found = sorted(found, key=lambda f: -f[0])
        if len(found) > 1 and found[0][0] == found[1][0]:
            return None, 0
        return found[0][1], found[0][0]

    for old_id in sorted(best_for_old):
        j, n = top(best_for_old[old_id])
        if j is None or top(best_for_new[j])[0] != old_id:
            continue
        if 2 * n >= min(size_old[old_id], size_new[j]):
            _pair(open_old[old_id], news[j], _always, by="talks held")


def _match_sessions(olds, news, old_talks, new_talks, parent, last_resort: bool) -> None:
    _settle(olds, news, [_k_title, _k_person, _k_slot, _k_start, _k_dayroom, _k_day],
            _always)
    _pair_alike(olds, news)
    _pair_by_talks(olds, news, old_talks, new_talks, parent)
    _settle(olds, news, [_k_person, _k_slot, _k_start, _k_dayroom],
            _ok_by_person)
    _settle(olds, news, [_k_slot, _k_wording], _ok_by_place, deep=last_resort)
    if last_resort:
        # Sessions nothing else places: those worded alike, in program order.
        _settle(olds, news, [_k_wording, _k_day], _ok_by_place)


def _match_talks(olds, news, last_resort: bool) -> None:
    _settle(olds, news, [_k_title, _k_person, _k_session, _k_slot, _k_start, _k_room],
            _always)
    _pair_alike(olds, news)
    _settle(olds, news, [_k_person, _k_session, _k_slot, _k_start, _k_room],
            _ok_by_person)
    _settle(olds, news, [_k_in_slot, _k_wording], _ok_by_place, deep=last_resort)
    _settle(olds, news, [_k_in_start, _k_wording], _ok_by_place, deep=last_resort)
    _settle(olds, news, [_k_slot, _k_wording], _ok_by_place, deep=last_resort)
    if last_resort:
        # The talks still unplaced in a session: in program order, when as many
        # are left on each side (those worded alike first). With more on one
        # side there is no telling which is which, and they get new ids.
        _settle(olds, news, [_k_session, _k_wording], _ok_by_place)


def _how(n: _Item) -> str:
    """What a kept id was kept by, for the build's summary."""
    o = n.mate
    if o.real and n.real and o.key == n.key:
        return "title"
    if _same_title(o, n) is True:
        return "similar title"
    if n.by:
        return n.by
    if o.names and "".join(o.names) == "".join(n.names):
        return "presenter"
    if o.start and (o.start == n.start):
        return "time slot"
    return "position"


# =============================================================================
# The ids file
# =============================================================================
def _load(path: Path | None) -> dict:
    if path is None or not path.exists():
        return {"sessions": {}, "talks": {}}
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
        for kind in ("sessions", "talks"):
            if not all(isinstance(r, dict) for r in stored[kind].values()):
                raise ValueError(kind)
    except (OSError, ValueError, KeyError, AttributeError, TypeError) as exc:
        raise SystemExit(
            f"[error] cannot read the ids file {path} ({exc.__class__.__name__}: {exc}).\n"
            "It is what keeps saved schedules pointing at the right items. "
            "Restore it, or delete it to start the ids afresh.")
    return stored


def _remembered(records: dict) -> list:
    return [_Item(r.get("title"), r.get("who"), r.get("start"), r.get("end"),
                  r.get("room"), r.get("place") or 0, r.get("session"),
                  id=item_id, gone=r.get("gone"))
            for item_id, r in records.items()]


def _save(path: Path, stored: dict) -> None:
    lines = ["{"]
    for k, kind in enumerate(("sessions", "talks")):
        lines.append(f' "{kind}": {{')
        records = stored[kind]
        for i, (item_id, rec) in enumerate(records.items()):
            comma = "," if i < len(records) - 1 else ""
            lines.append(f"  {json.dumps(item_id)}: "
                         f"{json.dumps(rec, ensure_ascii=False)}{comma}")
        lines.append(" }" + ("," if k == 0 else ""))
    lines.append("}")
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, path)


# =============================================================================
# Entry point
# =============================================================================
def assign(sessions: list, talks: list, parent: list, session_place: list,
           talk_place: list, ids_file: Path | None = None) -> tuple[list, list, list]:
    """The id of every session and talk.

    `sessions`, `talks`: the program's items (dicts), in any order.
    `parent[i]`: the position in `sessions` of talks[i]'s session.
    `session_place[i]`, `talk_place[i]`: where sessions[i] / talks[i] sits in
    the program's own order.
    `ids_file`: where ids are remembered between builds; read if it exists,
    then rewritten. None: nothing is remembered, every id is derived afresh.

    Returns (session ids, talk ids, lines summarising what was done)."""
    new_s = [_Item(s.get("title"), s.get("presider"), s.get("start_ts"),
                   s.get("end_ts"), s.get("location"), session_place[i])
             for i, s in enumerate(sessions)]
    new_t = [_Item(t.get("title"), _presenter(t), t.get("start_ts"), t.get("end_ts"),
                   t.get("location") or sessions[parent[i]].get("location"),
                   talk_place[i])
             for i, t in enumerate(talks)]
    stored = _load(ids_file)
    old_s, old_t = _remembered(stored["sessions"]), _remembered(stored["talks"])
    live_s, gone_s = [o for o in old_s if not o.gone], [o for o in old_s if o.gone]
    live_t, gone_t = [o for o in old_t if not o.gone], [o for o in old_t if o.gone]

    # Talks with a title of their own first: sessions are told apart by them.
    _settle(live_t, new_t, [_k_title], _always, deep=False)
    _pair_alike(live_t, new_t)

    _match_sessions(live_s, new_s, live_t, new_t, parent, last_resort=True)
    _match_sessions(gone_s, new_s, live_t, new_t, parent, last_resort=False)
    session_ids = _hand_out(new_s, sessions, "S", None, stored["sessions"])

    for i, t in enumerate(new_t):
        t.session = session_ids[parent[i]]
    _match_talks(live_t, new_t, last_resort=True)
    _match_talks(gone_t, new_t, last_resort=False)
    talk_ids = _hand_out(new_t, talks, "T", [session_ids[p] for p in parent],
                         stored["talks"])

    notes = []
    had_file = bool(old_s or old_t)
    for label, new, old, ids in (("session", new_s, old_s, session_ids),
                                 ("talk", new_t, old_t, talk_ids)):
        if not had_file:
            notes.append(f"{len(ids)} {label} ids, all new (no earlier build "
                         "to carry ids over from).")
            continue
        kept = Counter(_how(n) for n in new if n.mate is not None)
        parts = [f"{kept[how]} by {how}" for how in
                 ("title", "similar title", "talks held", "presenter",
                  "time slot", "position") if kept[how]]
        back = sum(1 for n in new if n.mate is not None and n.mate.gone)
        fresh = sum(1 for n in new if n.mate is None)
        left = sum(1 for o in old if o.mate is None and not o.gone)
        notes.append(
            f"{len(ids)} {label} ids: {sum(kept.values())} kept"
            + (f" ({', '.join(parts)})" if parts else "")
            + f", {fresh} new, {left} no longer in the program"
            + (f", {back} of the kept had been gone" if back else "") + ".")

    if ids_file is not None:
        for kind, new, old, ids, raw in (
                ("sessions", new_s, old_s, session_ids, sessions),
                ("talks", new_t, old_t, talk_ids, talks)):
            records = {}
            for i, (n, item_id) in enumerate(zip(new, ids)):
                room = (raw[i].get("location") if kind == "sessions" else
                        raw[i].get("location") or sessions[parent[i]].get("location"))
                records[item_id] = n.record(str(room or ""))
            for o in old:
                if o.mate is None:
                    records[o.id] = dict(stored[kind][o.id], gone=True)
            stored[kind] = records
        _save(Path(ids_file), stored)
    return session_ids, talk_ids, notes


def _hand_out(new: list, raw: list, prefix: str, parents, remembered: dict) -> list:
    """Each new item's id: its mate's, or a fresh one that no item has ever
    had."""
    derived, _ = stable_ids(raw, prefix, parents)
    taken = set(remembered)
    ids = []
    for n, wanted in zip(new, derived):
        if n.mate is not None:
            ids.append(n.mate.id)
            continue
        fresh, salt = wanted, 0
        while fresh in taken:
            salt += 1
            fresh = hash_id(prefix, wanted, str(salt))
        taken.add(fresh)
        ids.append(fresh)
    return ids
