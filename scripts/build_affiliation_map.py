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

"""Build a conference affiliation -> canonical short-name map.

WHAT THIS MODULE DOES
The processor's conference_data.json contains affiliation text in several
different forms (long postal addresses, short institution names, presider
affiliations). This module gathers all of those raw strings, removes
duplicates, and produces one dict mapping each distinct raw string to a single
canonical short label. For example, all of these raw strings:
    "School of Physics, University of Bristol, Bristol, United Kingdom"
    "University of Bristol"
    "Univ. of Bristol"
map to the same short label "Bristol". The app then displays the short label
wherever that affiliation appears.

INPUT
Everything comes from conference_data.json's source-agnostic
"affiliation_sources" value. This module reads ONLY that JSON; the processor
does all of the upstream scraping/parsing. It is a single flat list of raw
affiliation strings that the processor has already pooled, de-duplicated, and
sorted. The strings come in several forms, differing only in where the
processor harvested them; they are treated identically here (each becomes a key
to canonicalize):
  - Long, multi-field postal-address lines, e.g.
        "4th Physical Institute, University of Göttingen, Göttingen, Germany".
  - Session-presider affiliations, usually already short, e.g.
        "KAUST" or "University of Florence".
  - Institution names the processor pre-extracted, usually already fairly
        short, e.g. "North Carolina State University". These mostly duplicate
        names already present in the full-address lines, but occasionally
        contribute an institution that never appears in one.
The processor splits any ';'-joined lists at the source, so every entry here is
a single affiliation string and this module needs no further splitting.

HOW A RAW STRING BECOMES A SHORT LABEL (see canonicalize())
Each raw string is run through these steps, in order, and the FIRST one that
produces an answer wins:
  1. RAW_OVERRIDES — an exact-match lookup table for a handful of strings the
     later steps get wrong (e.g. a typo no pattern can catch). Checked first so
     it can override everything else.
  2. ANCHORS — the main, ORDERED list of substring/regex "anchor" patterns,
     each mapping to a canonical short name. The first pattern found anywhere
     in the (normalized) string wins, so the list runs MORE-SPECIFIC patterns
     before MORE-GENERAL ones — e.g. "Johns Hopkins APL" -> "JHU APL" must come
     before plain "Johns Hopkins" -> "Johns Hopkins".
  3. LATE_ANCHORS — extra low-priority patterns tried only after every ANCHOR
     misses (kept separate so short/ambiguous tokens can't pre-empt the
     specific patterns above).
  4. fallback_shorten() — if nothing matched, an algorithm strips address/
     department clutter and shortens the leading institution segment
     (e.g. "X University" -> "X"; "University of X" -> "U X"). NOTE many common
     "University of X" names are given explicit ANCHORS so they resolve to the
     bare place name ("Bristol") instead of this fallback's "U X" form.
     A fallback name of 30 or more characters gives way to the acronym the
     string itself puts in parentheses after that name ("<Long Name> (ABC)").
     The fallback also reads past a misspelt "University", drops a job
     title printed straight in front of the employer ("Chief Executive
     Officer <Company>"), and takes the university from "University of
     <Place> School of <Subject>".

A university system whose campuses all go by "<System> <Campus>" has one
campus anchor ("UC {campus}", see _CAMPUS) in place of one per campus. A
company's regional arm ("<Company> Europe", "<Company> <Country> GmbH") is
shortened to the company by the fallback.

An anchor earns its place only by naming something the fallback cannot work
out: an acronym, a parent institution, a translation, a namesake to tell
apart. One that gives the name the fallback would give anyway is clutter.

Misspellings are absorbed by the anchor patterns (a pattern matching the
substring "ublin" catches both "Dublin" and the typo "Dunlin"), or by a
RAW_OVERRIDES entry when an anchor can't be coaxed into matching.
"""

from __future__ import annotations

import argparse
import re
import unicodedata
from pathlib import Path

# NOTE: this module reads only the source-agnostic affiliation_sources list of
# the processor's data JSON: one flat, de-duplicated list of raw affiliation
# strings (full-address lines, presider affiliations, and institution names are
# all pooled together by the processor, which also splits any ';'-joined lists
# at the source). This module just canonicalizes each string into a short label.


# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------

# Punctuation-folding table applied inside normalize(): maps every cosmetic
# dash/quote variant seen in the source data to a single canonical ASCII form.
# Built once at import time and reused via str.translate (cheap, table-driven).
#   dashes/minus  -> "-"   apostrophes/quotes -> "'"
# This is what lets anchors keyed on punctuation be written ONCE in ASCII
# instead of one needle per glyph. NFKC alone does not collapse these.
_DASH_VARIANTS = (
    '\u2010'  # hyphen
    '\u2011'  # non-breaking hyphen
    '\u2012'  # figure dash
    '\u2013'  # en dash
    '\u2014'  # em dash
    '\u2015'  # horizontal bar
    '\u2212'  # minus sign
)
_APOS_VARIANTS = (
    '\u2018'  # left single quotation mark
    '\u2019'  # right single quotation mark (typographer's apostrophe)
    '\u201b'  # single high-reversed-9 quotation mark
    '\u02bc'  # modifier letter apostrophe
    '\u00b4'  # acute accent
    '\u0060'  # grave accent
)
_PUNCT_FOLD = {ord(c): '-' for c in _DASH_VARIANTS}
_PUNCT_FOLD.update({ord(c): "'" for c in _APOS_VARIANTS})


def normalize(s: str) -> str:
    """Lowercase + fold cosmetic punctuation + fold diacritics + collapse whitespace.

    Used only for matching against the anchor patterns; the raw key is what
    actually goes into the output dict.
    """
    s = unicodedata.normalize('NFKC', s)
    s = s.lower()
    # Fold punctuation that varies cosmetically across the source data to a
    # single canonical ASCII form, BEFORE any anchor/fallback sees the string.
    # NFKC does NOT unify these (an en dash, a hyphen, and a straight vs. curly
    # apostrophe all survive NFKC distinct), so without this every anchor would
    # otherwise need a duplicate needle per glyph (e.g. "friedrich-alexander"
    # AND "friedrich–alexander"; "dell'insubria" AND "dell’insubria"). Folding
    # here lets each such anchor be written once, in plain ASCII punctuation.
    #   - all Unicode dash/hyphen/minus variants -> ASCII hyphen-minus "-"
    #   - all curly/grave/acute single-quote variants -> ASCII apostrophe "'"
    # Anchors keyed on punctuation should therefore use ASCII "-" and "'".
    s = s.translate(_PUNCT_FOLD)
    # Fold diacritics to their base ASCII letters (université -> universite,
    # universität -> universitat, münchen -> munchen, méxico -> mexico), again
    # BEFORE any anchor sees the string. The source data is inconsistent about
    # accents (the same institution shows up both accented and unaccented), so
    # without this every accented anchor needs a duplicate unaccented twin. With
    # it, each anchor is written ONCE in plain ASCII and matches either spelling.
    # NFD splits a precomposed letter into base + combining mark; we drop the
    # marks and recombine. Anchors should therefore be written unaccented.
    # (Safe w.r.t. the "university" misspelling fixes below: the foreign stems
    # universita/universite/universitat lack the 'r' those typo patterns key on.)
    s = ''.join(c for c in unicodedata.normalize('NFD', s)
                if not unicodedata.combining(c))
    s = unicodedata.normalize('NFC', s)
    # Normalize common MISSPELLINGS of the English word "university" up front,
    # so every downstream anchor/fallback sees the canonical word and we don't
    # need a bespoke anchor per typo. Word-boundary anchored and limited to an
    # explicit list of unambiguous English-typo spellings, so it never touches
    # real foreign forms (universidad, universita`/università, universitat/
    # universität, universite/universite', universidade, universitet,
    # universiteit) nor the legit abbreviations (univ, the "universit" stem).
    s = re.sub(r'\buniversity?of\b', 'university of', s)   # "universityof" (missing space)
    s = re.sub(r'\b(?:univeristy|univerisity|univrsity|universty|'
               r'universiy|universityy|universitry|universitity|univerce|'
               r'uniwersity|niversity)\b',
               'university', s)
    # Fold the "Univ." abbreviation to the full word — every "university of <X>"
    # / "<X> university" anchor below then matches the abbreviated form for
    # free, instead of needing a per-string RAW_OVERRIDE for each "Univ. of X"
    # the source data uses. The trailing dot is consumed so the result is a
    # clean " university " (or "university") boundary; "univ" without a dot is
    # NOT touched (it's a legal abbreviation token in foreign forms like
    # "Univ Politec.").
    s = re.sub(r'\buniv\.', 'university', s)
    # The same abbreviation written without its dot, in the two English shapes
    # where it cannot be anything else: "Univ of <X>" and a trailing "<X> Univ"
    # (before a comma, a parenthesis or the end). Other dotless uses are left
    # alone, as above.
    s = re.sub(r'\buniv(?= of\b)', 'university', s)
    s = re.sub(r'\buniv(?=\s*(?:[,(]|$))', 'university', s)
    # And the dotless form anywhere else ("<Name> Univ in <City>", "Technische
    # Univ <City>"), which some programs print throughout.
    s = re.sub(r'\buniv\b(?!\.)', 'university', s)
    # "Ctr." / "Ctr" is "Center" the same way, so that an anchor written with
    # the word matches the abbreviation too.
    s = re.sub(r'\bctr\b\.?', 'center', s)
    # Folks sometimes ASCII-fy the German umlaut as "ae" (Universitaet for
    # Universität); fold to the diacritic-stripped form normalize() already
    # produces from the accented spelling, so a single anchor catches both.
    s = re.sub(r'\buniversitaet\b', 'universitat', s)
    # Same idea for misspellings of "technology" that sit in an institution
    # token an anchor keys on (e.g. "...Science and Technogy" -> KIST,
    # "...Science and Techcnology" -> SUSTech). Explicit list, word-boundary
    # anchored, so it never touches the legit forms (technology, technologies,
    # technological, technische, technical, tech, technion). (Note: "technsche"
    # is a typo of German "technische", not "technology", so it's excluded —
    # it already resolves correctly via the PTB anchor.)
    s = re.sub(r'\b(?:technogy|techcnology|techenology|technologygy|technolog|'
               r'thechnology)\b',
               'technology', s)
    # "Politechnico" is a recurring typo of the Italian "Politecnico" (the
    # English "technology" stem leaking in). Folding here means every
    # "Politecnico di X" anchor matches both spellings without duplication.
    s = re.sub(r'\bpolitechnico\b', 'politecnico', s)
    # Same idea for other tokens that several anchors key on. Each list is
    # explicit (not pattern-based) and word-boundary anchored, so foreign-stem
    # near-misses don't get touched — e.g. Italian "istituto"/"istituti",
    # Spanish "instituto", Italian "ricerca", Catalan "recerca", Spanish
    # "nacional", Portuguese "universidade", Danish "universitet" — none of
    # these appear in the lists below, so they pass through unchanged.
    s = re.sub(r'\b(?:institue|institite|insitute|insttute|intitute)\b',
               'institute', s)
    s = re.sub(r'\b(?:laborator|labortory|labratory)\b', 'laboratory', s)
    s = re.sub(r'\b(?:naitional|natioal)\b', 'national', s)
    s = re.sub(r'\breasearch\b', 'research', s)
    s = re.sub(r'\bmetropokitan\b', 'metropolitan', s)
    s = re.sub(r'\bpolytechinic\b', 'polytechnic', s)
    # Misspellings of "California", which every UC campus anchor (and Caltech,
    # USC, ...) keys on: without this "University of Calfornia, <Campus>" misses
    # them all and the fallback shortens it to the misspelt word.
    s = re.sub(r'\b(?:calfornia|califonia|califronia|califorina|californa|'
               r'callifornia|caifornia)\b',
               'california', s)
    # City/location MISSPELLINGS that change which campus anchor a string
    # resolves to. Explicit and word-boundary anchored, like the lists above, so
    # a legit token is never touched. "los angles" -> "los angeles" lets the UCLA
    # campus anchor match instead of falling back to a bare "UC". (Only typos
    # that feed an ANCHOR belong here; a misspelling with no anchor — e.g.
    # "Shenzen" for "Shenzhen" — is shortened from the raw string by the fallback
    # and can't be folded here.)
    s = re.sub(r'\blos angles\b', 'los angeles', s)
    s = re.sub(r'\b(california\W+)berkley\b', r'\1berkeley', s)
    s = re.sub(r'\bmassachus+et+s\b', 'massachusetts', s)
    # The Indian IITs are often written "Indian Institute of Technology, <City>"
    # / "IIT, <City>" with a comma before the campus. Drop that comma so the
    # per-campus anchors below (which key on "... technology delhi" etc.) match
    # the comma form too, instead of falling through to the bare-IIT anchor.
    s = re.sub(r'\b(indian institute of technology|iit),', r'\1', s)
    s = re.sub(r'\s+', ' ', s)
    return s.strip()


# A "needle" can be either:
#   - a plain substring (default)
#   - a regex string, indicated by starting with "re:" — useful when a short
#     acronym like "ARL" or "LLE" would falsely match inside longer words
#     ("Arlington", "Melbourne", "Bouville").
#
# A plain needle that is one short word ("cisco", "riken", "nyu", "aston,") must
# start at the start of a word: as a bare substring it also matched inside
# unrelated words ("San Francisco", "Laserfabriken", "Qianyuan", "Easton,"). A
# very short one ("ibm") must end at the end of a word too ("IBMD"). Longer and
# multi-word needles stay plain substrings, since many are written as stems on
# purpose ("oak ridge national lab" for Laboratory/Laboratories) and some source
# strings glue a footnote letter or a missing space onto the name.
_SHORT_NEEDLE = 8        # one word of at most this many characters: whole-word start
_TINY_NEEDLE = 4         # ... and at most this many letters/digits: whole-word end too


def _match_spans(needle: str, norm: str):
    """Yield (start, end) for each place the needle matches in the normalized
    string, in order."""
    if needle.startswith('re:'):
        for m in re.finditer(needle[3:], norm, flags=re.IGNORECASE):
            yield m.start(), m.end()
        return
    core = needle.strip()
    one_word = bool(core) and len(core) <= _SHORT_NEEDLE and not re.search(r'\s', core)
    tiny = one_word and sum(c.isalnum() for c in core) <= _TINY_NEEDLE
    i = norm.find(needle)
    while i != -1:
        j = i + len(needle)
        ok = True
        if one_word and needle[0].isalnum() and i > 0 and norm[i - 1].isalnum():
            ok = False
        if ok and tiny and needle[-1].isalnum() and j < len(norm) and norm[j].isalnum():
            ok = False
        if ok:
            yield i, j
        i = norm.find(needle, i + 1)


# "<Name> University" / "<Name> College" / "<Name> Institute of Technology": an
# institution written name-first. What follows it after a comma is its address,
# not a campus (unlike "University of <State>, <Campus>").
_NAMED_INSTITUTION_RE = re.compile(
    r'^(?!(?:the\s+)?(?:university|college|institute)\b).*\S\s+'
    r'(?:university|college|institute of technology)$')


def _address_parts(norm: str) -> list[tuple[int, int, str]]:
    """The comma-separated parts of the normalized string that are the address
    of an institution named before them: (start, end, text) for each part that
    comes after a "<Name> University/College/Institute of Technology" part and
    has at least one more part after it (the state or country). Empty for most
    strings.

    An anchor that matches only such a part is naming the city, not the
    institution ("<Name> College, Columbia, MD" is not Columbia University), so
    _canonicalize() skips it there.
    """
    if ',' not in norm:
        return []
    # Blank out parentheticals, keeping every position, so a comma inside one
    # ("(korea, republic of)") does not split a part.
    flat = re.sub(r'\([^()]*\)', lambda m: ' ' * len(m.group(0)), norm)
    # A part that carries a parenthetical ("<Name> Univ. (<Country>)") belongs
    # to a list of affiliations, not to an address: it neither names the
    # institution the address is of, nor is it part of one.
    parts = []
    pos = 0
    for piece in flat.split(','):
        plain = '(' not in norm[pos:pos + len(piece)]
        parts.append((pos, pos + len(piece), piece.strip(), plain))
        pos += len(piece) + 1
    named = next((k for k, (_, _, t, plain) in enumerate(parts)
                  if plain and _NAMED_INSTITUTION_RE.match(t)), None)
    if named is None:
        return []
    return [part[:3] for k, part in enumerate(parts)
            if named < k < len(parts) - 1 and part[2] and part[3]]


_NOT_A_CAMPUS = frozenset((
    'the and of for at in on usa us u.s.a u.s united states department dept '
    'school college faculty division institute center centre lab laboratory '
    'hospital medical health science sciences cancer system campus university '
    'main research graduate md observatory').split())


def _campus_label(needle: str, short: str, norm: str) -> str | None:
    """The label of a campus anchor (see _CAMPUS) for the normalized string,
    or None when the anchor does not match or what it caught is no campus."""
    for m in re.finditer(needle[3:], norm):
        words = m.group('campus').strip(" .'").split()
        if (words and not any(w.strip('.') in _NOT_A_CAMPUS for w in words)
                and ' '.join(words) not in _PLACE_WORDS()):
            return short.format(campus=' '.join(w.capitalize() for w in words))
    return None


def _anchor_label(needle: str, short: str, norm: str,
                  address: list | None = None) -> str | None:
    """The short name the anchor gives the normalized string, or None."""
    if '{campus}' in short:
        return _campus_label(needle, short, norm)
    return short if _anchor_matches(needle, norm, address) else None


def _anchor_matches(needle: str, norm: str, address: list | None = None) -> bool:
    """True when the needle matches the normalized string. With `address` (from
    _address_parts), a match that is exactly one address part does not count."""
    for start, end in _match_spans(needle, norm):
        if not address:
            return True
        hit = norm[start:end].strip(' ,')
        if not any(a_start <= start and end <= a_end + 1 and hit == text
                   for a_start, a_end, text in address):
            return True
    return False


# Separator between a state-university name and its campus/branch qualifier.
# In the source data the same campus shows up joined several different ways:
#   "University of California, Irvine"   (comma)
#   "University of California Irvine"     (plain space)
#   "University of California at Irvine"  (the word "at")
#   "University of California - Irvine"   (spaced hyphen; normalize() has
#                                          already folded all dash glyphs to "-")
# A campus anchor written with this separator matches every variant with ONE
# pattern, so a stray punctuation form can't slip past a specific campus anchor
# and fall through to the bare flagship label. Anchored with leading/trailing
# spaces so it always consumes at least one separator character (never matches
# an empty gap, which would let "californiairvine"-style runs through).
_UC_SEP = r'(?:\s*,\s*|\s+(?:at|in)\s+|\s*-\s*|\s+)'

# The campus itself, for a system whose campuses all go by "<System> <Campus>":
# an anchor written "re:<system name>" + _UC_SEP + _CAMPUS with the label
# "<System> {campus}" names every campus of the system, present and future, so
# only the campuses known by another name need an anchor of their own (before
# it). One to three words, ending where the string, a comma, a parenthesis or
# a unit of the campus ("... School of Medicine") begins; _campus_label()
# rejects what is no campus (a country, a department).
_CAMPUS = (r"(?P<campus>[a-z][a-z'.]*(?: [a-z][a-z'.]*){0,2}?)"
           r"(?=\s*(?:[,;/(]|$)|\s+-\s|\s+(?:and|&)\s"
           r"|\s+(?:school|college|department|dept|faculty|division|institute|"
           r"center|centre|lab|laboratory|hospital|medical|health|campus)\b)")


# ---------------------------------------------------------------------------
# Anchor patterns: ordered list of (needle_lowercase, canonical_short).
#
# The first matching needle wins, so order list from MORE-SPECIFIC to
# LESS-SPECIFIC. Matching is plain substring on the normalized key.
#
# These were extracted by clustering the existing map's outputs. Patterns are
# deliberately broad enough to absorb typos ("dunlin"/"dublin", "techenology"/
# "technology") that don't actually destroy the anchor word ("hopkins" still
# says "hopkins" even when misspelled around it).
# ---------------------------------------------------------------------------

_ANCHORS_SRC: list = [
    # ---- Disambiguation: DIFFERENT institutions that share a city/name and
    # would otherwise collapse to the same short via the generic shortener
    # (e.g. "Miami University" in Ohio vs "University of Miami" in Florida).
    # Each is pinned to its standard distinct short. Placed first so a specific
    # "<Place> University of Technology/Science…" wins over a later, broader
    # anchor for the bare flagship (e.g. NTUST before the NTU-Taiwan anchor).
    # A broader anchor further down would give each of these to another
    # institution: a campus to its flagship, a namesake to the better-known one.
    ('university of texas rio grande valley', 'UTRGV'),
    (r're:university (?:of )?texas' + _UC_SEP + r'san antonio', 'UTSA'),
    ('western washington university', 'Western Washington'),      # vs WashU
    ('indian institute of science education and research thiruvananthapuram',
     'IISER TVM'),
    (r're:indian institute of science education and research' + _UC_SEP + _CAMPUS,
     'IISER {campus}'),
    ('indian institute of science education and research', 'IISER'),  # vs IISc
    (['helmholtz zentrum muenchen', 'helmholtz zentrum munchen'], 'Helmholtz Munich'),
    ('hereon', 'Hereon'),
    ('helmholtz-zentrum berlin', 'HZB'),
    ('medical university of south carolina', 'MUSC'),
    ('liberty high school', 'Liberty High School'),
    ('helmholtz-zentrum dresden-rossendorf', 'HZDR'),
    ('national institute of physics, university of the philippines', 'UP Diliman'),
    ('hamamatsu university', 'Hamamatsu Medical'),                # vs the company
    ("xi'an jiaotong-liverpool", 'XJTLU'),                        # vs Xi'an Jiaotong
    (['vrije university brussel', 'vrije universiteit of brussels'], 'VUB'),
    (r're:vrije universiteit \(vu\) amsterdam', 'VU Amsterdam'),
    ('notre dame de chartres', 'Notre Dame de Chartres Hospital'),  # vs Notre Dame (US)
    (r're:(?:^|, )(?:the )?national university hospital', 'NUH Singapore'),
    (r're:national university of ireland(?!,? (?:galway|maynooth|cork|dublin))',
     'NUI'),
    ('science and technology politehnica bucharest', 'Politehnica din Bucuresti'),
    ('information technology university', 'ITU Punjab'),
    ('indiana university school of medicine', 'IU Medicine'),  # vs IU Bloomington
    ('german university in cairo', 'GUC'),
    ('may university in cairo', 'MUC'),
    # A university's hospital goes by the university's name.
    (['inselspital', 'inelspital'], 'Bern'),
    ('university hospitals coventry', 'UHCW'),
    ('university hospital southampton', 'Southampton'),
    ('klinikum rechts der isar', 'TU Munich'),
    # A university better known by its town than by the person it is named
    # for, as the rest of the German ones are shortened.
    ('georg-august', 'Göttingen'),
    ('heinrich-heine', 'Düsseldorf'),
    (['justus-liebig', 'justus liebig university'], 'Giessen'),
    (['philipps universitat', 'philipps-university'], 'Marburg'),
    ('leibniz university', 'Leibniz U Hannover'),
    (['hannover centre for optical technologies', 'hannover center for optical technologies',
      'hannoversches zentrum fur optische technologien'], 'Leibniz U Hannover'),
    # One institution that the fallback wrote several ways, or cut short.
    ('federal university of sao carlos', 'Federal de São Carlos'),
    ('autonomous university of madrid', 'Autónoma de Madrid'),
    ('medical university of innsbruck', 'MedUni Innsbruck'),
    ('medical university of gdansk', 'Gdansk Medical'),
    ('polytechnic university, bari', 'PoliBa'),
    (['fern university hagen', 'fernuniv'], 'FernUni Hagen'),
    ('deutsches zentrum fur luft', 'DLR'),
    (r're:\bvsb\b', 'VSB Ostrava'),
    ("l'oreal", "L'Oréal"),
    ('nacional autonoma de mexico', 'UNAM'),
    (['peng cheng lab', 'pengcheng lab'], 'PCL Shenzhen'),
    ('libre de bruxelles', 'ULB'),
    (['polytechnic university of valencia', 'politecnica de valencia'],
     'Universitat Politecnica de Valencia'),
    ('university of defence', 'UNOB Brno'),
    (r're:universi\w+ de la republica', 'República'),
    ('asan medical center', 'Asan Medical Ctr'),
    ('university of ulsan', 'Ulsan'),
    ('aschaffenburg', 'Aschaffenburg'),
    ('lightera somerset', 'Lightera'),
    ('bari aldo moro', 'Bari'),
    ('british colombia', 'British Columbia'),
    ('university of mayland', 'Maryland'),
    ('lulea university', 'Luleå'),
    ('publica de navarra', 'Pública de Navarra'),
    (r're:^[^()]*food and drug administration', 'FDA'),
    (['leibniz institute of photonic technolog',
      'leibniz-institut fur photonische technologien'], 'Leibniz IPHT'),
    ('physik des lichts', 'MPI Light'),
    ('science for life lab', 'SciLifeLab'),
    (r're:international cent(?:er|re) for translational eye research', 'ICTER'),
    (r're:\bphix\b', 'PHIX'),
    ('ukasiewicz - imif', 'Lukasiewicz IMiF'),
    ('applied materials', 'Applied Materials'),
    ('american university in cairo', 'AUC'),
    ('national technical university of athens', 'NTUA'),
    ('auckland university of technology', 'AUT'),
    ('cyprus university of technology', 'CUT'),
    ('fukui university of technology', 'Fukui Tech'),
    ('university of jinan', 'UJN'),  # Shandong — distinct from Jinan Univ. (Guangzhou)
    # Miami: "University of Miami" (FL) and "Miami University" (Ohio) are
    # different schools; "Miami" alone is ambiguous, so pin each distinctly.
    # "U Miami" is kept verbatim (see _POLISH_KEEP) rather than reduced to "Miami".
    ('university of miami', 'U Miami'),   # Florida
    ('miami university', 'Miami Ohio'),   # Ohio
    (['national taiwan university of science', 'ntust'], 'NTUST'),
    ('national taiwan university of sport', 'NTU Sport'),
    ('missouri university of science and technology', 'Missouri S&T'),
    ('queensland university of technology', 'QUT'),  # vs Univ. of Queensland
    ('shenzhen university of information technology', 'SZIIT'),  # vs Shenzhen Univ.
    # Vrije Universiteit Amsterdam (VU) — distinct from Univ. of Amsterdam (UvA),
    # which keeps the bare "Amsterdam". Covers the Dutch spelling and the folded
    # "Vrije University Amsterdam" form (normalize turns "Univ." -> "university").
    ('vrije university amsterdam', 'VU Amsterdam'),
    ('george washington', 'GW'),  # GWU (DC) — must beat the "washington university" -> WashU anchor
    # More pairs of different institutions that came out under one short name.
    # Each keeps the bare name for the one the programs name most and gives the
    # other its own acronym, or the name with its country.
    (r"re:queen'?s university,? (?:of )?belfast", 'Queen’s Belfast'),   # vs Queen's (Canada)
    (r're:(?<!new )\byork university\b', 'York Canada'),                # vs Univ. of York (UK)
    (r're:university of newcastle\b.*\b(?:australia|callaghan|nsw)\b', 'Newcastle Australia'),  # vs Newcastle (UK)
    (r're:northeastern university(?: at qinhuangdao| \(china\)|, (?:shenyang|qinhuangdao))', 'NEU China'),  # vs Northeastern (US)
    ('national sun yat-sen', 'NSYSU'),        # Taiwan, vs Sun Yat-sen (China)
    ('american university of the middle east', 'AUM'),                  # vs American Univ. (US)
    ('san francisco state university', 'San Francisco State'),          # first-listed, ahead of any later name
    ('vilnius gediminas technical', 'Vilnius Tech'),                    # vs Vilnius Univ.
    (r're:national \(?metsovi\w+\)? technical university of athens', 'NTUA'),  # vs Univ. of Athens
    (r're:bilkent university\s*-\s*unam', 'Bilkent'),                   # its institute, vs UNAM (Mexico)
    ('guangdong technion', 'GTIIT'),                 # vs Technion (Israel)
    ('tokyo university of technology', 'Tokyo Technology'),  # vs Univ. of Tokyo
    # University of Texas system: the campus rule further down names a campus
    # "UT <Campus>", so the ones known by another name are pinned first.
    ('university of texas m.d. anderson', 'MD Anderson'),
    ('university of texas, md anderson', 'MD Anderson'),
    ('university of texas md anderson', 'MD Anderson'),
    (r're:university (?:of )?texas' + _UC_SEP + r'el paso', 'UTEP'),
    ('university of texas southwestern', 'UT Southwestern'),
    ('university of texas medical branch', 'UTMB'),
    ('university of texas health science center at san antonio', 'UT Health San Antonio'),
    ('university of texas health science center at houston', 'UTHealth Houston'),
    ('university of texas school of dentistry', 'UTHealth Houston'),

    # ---- Well-known institutes whose full name is long but has a standard
    # acronym the generic shortener can't derive. ----
    (['sante et de la recherche medicale', r're:\binserm\b'], 'INSERM'),
    (['microelectronique et de nanotechnologie', r're:\biemn\b'], 'IEMN'),
    ('national institute of child health', 'NICHD'),
    ('national institute of biomedical imaging', 'NIBIB'),
    (['physique et de chimie industrielles', r're:\bespci\b'], 'ESPCI Paris'),
    ('american institute for manufacturing integrated photonics', 'AIM Photonics'),
    # NOTE: IQUIST and QuICS are research centers hosted INSIDE a university, so
    # they are LATE_ANCHORS (low priority) — when the parent university (UIUC /
    # Maryland) is also in the string, it wins; the center acronym is only used
    # for a standalone mention.
    ('organic chemistry and biochemistry of the cas', 'IOCB'),
    ('transformative meta-optical systems', 'TMOS'),

    # ---- US national labs (specific names before generic) ------------------
    ('los alamos national lab', 'LANL'),
    ('lawrence livermore', 'LLNL'),
    ('lawrence berkeley', 'LBNL'),
    ('oak ridge national lab', 'Oak Ridge'),
    ('pacific northwest national', 'PNNL'),
    ('brookhaven', 'Brookhaven'),
    ('argonne', 'Argonne'),
    ('sandia', 'Sandia'),
    # CINT (Center for Integrated Nanotechnologies) is a Sandia/Los Alamos
    # user facility; map it to Sandia. Some CINT strings carry no "Sandia"
    # token (just the center name + city), so they'd otherwise fall through
    # to the fallback shortener and keep the long center name.
    ('center for integrated nanotechnologies', 'Sandia'),
    (['air force research lab', 'afrl munitions', r're:\bafrl$'], 'AFRL'),
    ('naval research lab', 'NRL'),
    ('naval air warfare', 'Naval Air Warfare Center'),
    (['mit lincoln', 'mitll', 'lincoln laboratory, massachusetts institute',
      'massachusetts inst of tech lincoln lab'], 'MIT Lincoln Lab'),
    ('mitre', 'MITRE'),
    (r're:\bnist\b', 'NIST'),
    # Abbreviated short-forms from the institution strings. The anchors above
    # only match the fully spelled-out name ("Institute" / "and"); these catch
    # the "Inst" / "&" contractions.
    (['national inst of standards', 'national institute of standards'], 'NIST'),
    # JPL rule: anything mentioning "JPL" OR the spelled-out "Jet Propulsion
    # Laboratory" (NASA's JPL, regardless of whether "NASA" is also present)
    # → 'JPL'.
    ([r're:\bjpl\b', 'jet propulsion lab'], 'JPL'),
    ('nasa goddard', 'NASA Goddard'),
    ('nasa', 'NASA'),
    ('noaa', 'NOAA'),
    ('slac', 'SLAC'),
    ('jila', 'JILA'),
    ('laboratory for laser energetics', 'Rochester'),
    ('darpa mto', 'DARPA'),
    ('army research lab', 'ARL'),
    # The US Army Combat Capabilities Development Command: the spelled-out name,
    # its former "CCDC" acronym, and the current "DEVCOM" branding are all the
    # same command, so they fold to one short. (The ARL anchor above still wins
    # for the "…Development Command Army Research Laboratory" strings.) Note the
    # unrelated Chinese "CCDC Drilling …" institute carries neither "us army" nor
    # "combat capabilities" and is handled by its own anchor far below.
    (['us army ccdc', 'combat capabilities development command', 'devcom'], 'DEVCOM'),
    ('hrl', 'HRL'),
    ('johns hopkins applied physics', 'JHU APL'),

    # ---- US elite private universities ------------------------------------
    (['massachusetts institute of technology', ', mit,'], 'MIT'),
    # Tolerate the 'Insttute' (missing-i) misspelling seen in the ground
    # truth, consistent with the typo-absorbing philosophy above.
    (['re:california inst[i]?tute of technology', 'caltech'], 'Caltech'),
    ('stanford', 'Stanford'),
    ('harvard', 'Harvard'),
    ('princeton', 'Princeton'),
    ('yale', 'Yale'),
    ('cornell', 'Cornell'),
    ('university of pennsylvania', 'UPenn'),
    ('johns hopkins', 'Johns Hopkins'),
    ('duke university', 'Duke'),
    (['vanderbilt', 'vandertbilt'], 'Vanderbilt'),
    ('northwestern polytechnical', 'NWPU'),
    ('carnegie mellon', 'Carnegie Mellon'),
    ('baylor', 'Baylor'),
    (['washington university', 'washu'], 'WashU'),
    ('tufts', 'Tufts'),
    # Word-anchored: the bare substring fires inside "Memory" (memory
    # companies and labs).
    (r're:(?<![a-z])emory(?![a-z])', 'Emory'),
    ('boston university', 'BU'),
    (['new york university', 'nyu'], 'NYU'),
    # Saint Louis University (the private Jesuit university), distinct from
    # University of Missouri-St. Louis (UMSL). Anchor on the full institution
    # name (not the bare city "St. Louis") so it can't fire on address lines.
    ('saint louis university', 'SLU'),

    # ---- UC system ---------------------------------------------------------
    # Every campus is "UC <Campus>" by the campus rule below; the campuses
    # known by another name come first. The campus may be joined to
    # "california" by a comma, the word "at", a spaced hyphen or just a space
    # (_UC_SEP).
    (r're:university of california' + _UC_SEP + r'san francisco', 'UCSF'),
    # La Jolla is UC San Diego's town; some strings give only the city
    # ("University of California, La Jolla") with no "San Diego" token, so pin
    # it explicitly before the bare "UC" fallback.
    (r're:university of california' + _UC_SEP + r'la jolla', 'UC San Diego'),
    ('ucsb', 'UC Santa Barbara'),
    ('uc davis', 'UC Davis'),
    # (Misspellings of "California" are folded in normalize().)
    (r're:university of california' + _UC_SEP + r'los angeles', 'UCLA'),
    ('david geffen school of medicine', 'UCLA'),   # named without its campus
    ('ucla', 'UCLA'),
    (r're:university of california' + _UC_SEP + _CAMPUS, 'UC {campus}'),
    (r're:\buc ' + _CAMPUS, 'UC {campus}'),
    ('university of california', 'UC'),  # fallback bare form
    ('university of southern california', 'USC'),

    # ---- Other big US state schools ---------------------------------------
    # UMBC has irregular ground-truth treatment; most variants → UMBC, but
    # specific RAW_OVERRIDES preserve the verbatim/Maryland exceptions.
    # Separator-tolerant: "Baltimore County" (and the bare "Baltimore" form,
    # which in this dataset also refers to UMBC, not the UMB medical campus) is
    # joined to "maryland" by a space OR a comma. Must precede the bare
    # "university of maryland" anchor so it doesn't degrade to "Maryland".
    (r're:university of maryland' + _UC_SEP + r'baltimore', 'UMBC'),
    (['laboratory for physical sciences, college park',
      'laboratory for telecommunication science'], 'LPS Maryland'),
    # IREAP and the Institute for Physical Science and Technology are
    # both at Maryland College Park.
    ([
        'institute for research in electronics',
        'institute for physical science and technology', 'university of maryland',
    ], 'Maryland'),
    # University of Michigan-Dearborn and -Flint are separate campuses, not the
    # Ann Arbor flagship. Separator-tolerant and listed before the bare
    # "university of michigan" anchor so they don't degrade to "Michigan".
    (r're:university of michigan' + _UC_SEP + r'dearborn', 'UM-Dearborn'),
    ('university of michigan', 'Michigan'),
    # UT Dallas campus — listed before the bare flagship fallback below.
    (r're:university (?:of )?texas' + _UC_SEP + r'dallas', 'UT Dallas'),
    # Every other campus is "UT <Campus>"; "University of Texas" with no
    # campus is the flagship.
    (r're:university (?:of )?texas' + _UC_SEP + _CAMPUS, 'UT {campus}'),
    (r're:university (?:of )?texas\b', 'UT Austin'),
    (['university of central florida', 'creol'], 'UCF'),
    ('university of florida', 'Florida'),
    ('wyant college', 'Arizona'),
    ('arizona state university', 'ASU'),
    (r're:university of colorado' + _UC_SEP + r'boulder', 'CU Boulder'),
    ('cu boulder', 'CU Boulder'),
    # CU Denver and CU Colorado Springs are separate campuses, not the Boulder
    # flagship. Separator-tolerant, before the bare "university of colorado".
    (r're:university of colorado' + _UC_SEP + r'denver', 'CU Denver'),
    (r're:university of colorado' + _UC_SEP + r'colorado springs', 'UCCS'),
    ('university of colorado', 'Colorado'),
    ('colorado school of mines', 'Colorado School of Mines'),
    ('university of washington', 'UW Seattle'),
    # UW-Milwaukee is a separate campus; pin it before the flagship anchors so
    # it can't be swallowed by the bare "university of wisconsin" form below.
    (r're:university of wisconsin' + _UC_SEP + r'milwaukee', 'UW-Milwaukee'),
    # Flagship Madison campus → "Wisconsin" (preferred over "UW-Madison").
    # Covers the explicit "-Madison" form and the bare "University of Wisconsin"
    # (no other campus besides Milwaukee appears in the data, and that's caught
    # above), so the campus-less form resolves to the flagship.
    ('university of wisconsin', 'Wisconsin'),
    # UIC (Chicago campus) must precede the bare-Illinois fallback below so it
    # isn't swallowed by it. Covers the "at chicago" and bare "illinois chicago"
    # spellings and the "UIC," initialism.
    (['university of illinois at chicago', 'university of illinois chicago'], 'UIC'),
    # Bare "University of Illinois" (no campus qualifier) -> the flagship UIUC.
    # The Urbana-Champaign and Chicago campus anchors above already win for those
    # spellings; only the campus-less form reaches here.
    ('university of illinois', 'UIUC'),
    # The Beckman Institute for Advanced Science and Technology is UIUC's; its
    # affiliation strings often omit "University of Illinois", and the name is
    # unambiguous (distinct from Caltech's "Beckman Institute" and City of Hope's
    # "Beckman Research Institute"), so map the full phrase to UIUC.
    ('beckman institute for advanced science and technology', 'UIUC'),
    ('purdue', 'Purdue'),
    ('university of minnesota', 'Minnesota'),
    ('michigan technological', 'Michigan Tech'),
    # Penn State. The main campus is "University Park, PA 16802", so some
    # affiliations name only the campus town / ZIP (e.g. an institute line like
    # "Materials Research Institute, University Park, PA 16802") without the
    # words "Penn State". Catch those campus forms here — up at the early anchor
    # position so they win over the generic bare "university park" anchor far
    # below (which would otherwise degrade them to "University Park"). The
    # "university park" needles are PA-qualified / ZIP-qualified so they don't
    # also grab the unrelated "University Park, TX" (SMU's town).
    ('pennsylvania state', 'Penn State'),
    ('north carolina state', 'NC State'),
    (r're:university of north carolina(?: at|,)? charlotte', 'UNC Charlotte'),
    (r're:university of north carolina(?: at|,)? chapel hill', 'UNC Chapel Hill'),
    (['north carolina agricultural and technical state', 'north caorlina agriculture and technology'], 'NC A&T'),
    (['georgia institute of technology', 'georgia tech'], 'Georgia Tech'),
    ('virginia polytechnic', 'Virginia Tech'),
    ('university of virginia', 'UVA'),
    ('pittsburgh, ', 'Pittsburgh'),
    ('rensselaer', 'RPI'),
    ('rochester institute of technology', 'RIT'),
    (['university of rochester', 'laboratory of laser and energetics'], 'Rochester'),
    ('sydor technologies', 'Sydor'),
    ('photonect', 'Photonect'),
    ('texas a&m', 'Texas A&M'),
    ('university of arkansas', 'Arkansas'),
    # UAB (Birmingham) and UAH (Huntsville) are separate campuses, not the
    # Tuscaloosa flagship. They're joined by "at"/"in"/comma/hyphen, so allow
    # "in" in addition to the usual _UC_SEP separators. Listed before the bare
    # "university of alabama" flagship anchor.
    (r're:university of alabama(?:' + _UC_SEP + r'|\s+in\s+)birmingham', 'UAB'),
    (r're:university of alabama(?:' + _UC_SEP + r'|\s+in\s+)huntsville', 'UAH'),
    # UT Chattanooga is a separate campus from the Knoxville flagship.
    (r're:university of tennessee' + _UC_SEP + r'chattanooga', 'UT Chattanooga'),
    ('university of tennessee', 'U Tennessee'),
    ('university of louisiana at lafayette', 'U Louisiana Lafayette'),
    # University of Missouri-Kansas City (UMKC) and -St. Louis (UMSL) are
    # separate campuses from the Columbia flagship.
    (r're:university of missouri' + _UC_SEP + r'kansas city', 'UMKC'),
    ('university of missouri', 'Missouri'),
    ('university of hawaii', 'Hawaii'),
    ('university of new mexico', 'UNM'),
    # Every campus is "UMass <Campus>", however it is joined to the name
    # ("University of Massachusetts-Amherst", "..., Lowell").
    (r're:university of massachusetts' + _UC_SEP + _CAMPUS, 'UMass {campus}'),
    ('university of massachusetts', 'UMass'),
    # Dartmouth College — placed AFTER the UMass Dartmouth anchors above, so the
    # bare 'dartmouth' token can't hijack "UMass Dartmouth" (a different school).
    ('dartmouth', 'Dartmouth'),
    ('stony brook', 'SUNY Stony Brook'),
    ('university at albany', 'SUNY Albany'),
    # "University at Buffalo" has "at" where the fallback expects "of", so it
    # was shortened to "at Buffalo"; with the SUNY forms it is one campus.
    (['university at buffalo', 'suny at buffalo'], 'SUNY Buffalo'),
    # CUNY: all "CUNY" variants → CUNY per ground truth; the bare
    # "Physics and Astronomy, College of Staten Island, Staten Island, NY"
    # (no CUNY in string) maps to 'Staten Island' via the LATE anchor.
    (['cuny advanced science research center', 'cuny,', 'cuny graduate center',
      'the graduate center,', 'graduate center cuny', 'city university of new york'], 'CUNY'),
    ('city college of new york', 'CCNY'),
    ('rutgers', 'Rutgers'),
    ('stevens', 'Stevens'),
    (['indiana university,', 'indiana university '], 'IU Bloomington'),
    ('florida international university', 'FIU'),
    ('florida state university', 'FSU'),
    ('university of toronto', 'U Toronto'),
    ('university of ottawa', 'U Ottawa'),
    ('universite laval', 'Laval'),
    ('universite de montreal', 'U Montreal'),
    ('universite de sherbrooke', 'Sherbrooke'),
    ('institut national de la recherche scientifique', 'INRS'),
    ('simon fraser', 'SFU'),
    ('queens college', 'CUNY'),
    (r"re:queen'?s university", 'Queen’s University'),
    ([
        'polytechnique montreal', 'ecole polytechnique de montreal',
    ], 'Polytechnique Montreal'),

    # ---- US "private mid-major" + research orgs ---------------------------
    ('boeing', 'Boeing'),
    # BAE Systems, incl. the "SMS" and spelled-out "Space and Missions Systems"
    # (Boulder, CO) sub-unit forms, all fold to the parent "BAE Systems".
    ('bae systems', 'BAE Systems'),
    (['meta platforms', 'meta,'], 'Meta'),
    ('microsoft', 'Microsoft'),
    ('amazon', 'Amazon'),
    ('intel ', 'Intel'),
    ('nvidia', 'Nvidia'),  # most are lowercase nv...; existing map also has NVDIA typo - handle specifically below
    ('ibm', 'IBM'),
    (['hewlett packard enterprise', 'hewlett packard labs'], 'HPE Labs'),
    ('cisco', 'Cisco'),
    ('nokia bell labs', 'Nokia Bell Labs'),
    ('bell labs', 'Bell Labs'),
    ('nokia', 'Nokia'),
    ('honeywell', 'Honeywell'),
    ('northrop grumman', 'Northrop Grumman'),
    (['coherent corp', 'coherent,'], 'Coherent'),
    ('thorlabs', 'Thorlabs'),
    ('newport', 'Newport'),
    ('corning', 'Corning'),
    ('globalfoundires', 'GlobalFoundries'),
    # "Marvell Technologies (formerly Polariton Technologies AG)" — substring
    # anchor on the parent name catches both the bare "Marvell" form and the
    # parenthetical-former-name form.
    ('marvell', 'Marvell'),
    ('stmicro', 'STMicro'),
    ('samsung', 'Samsung'),
    ('texas instruments', 'Texas Instruments'),
    ('tektronix', 'Tektronix'),
    ('amentum', 'Amentum'),
    ('johnson & johnson', 'Johnson & Johnson'),
    ('lionix', 'LioniX International'),  # also LiX BV; handled later
    ('ligentec', 'Ligentec'),
    ('imra', 'IMRA'),
    ('toptica', 'Toptica'),
    ('vescent', 'Vescent'),
    ('xanadu', 'Xanadu'),
    ('quera', 'QuEra'),
    ('cablelabs', 'Cablelabs'),
    ('hamamatsu', 'Hamamatsu'),
    # Chi 3 Optics (Boulder, CO) shows up as "Chi 3 Optics", "Chi-3 Optics",
    # and "Chi3 Optics LLC". The hyphen is already folded to "-" by normalize(),
    # so one regex tolerating an optional space/hyphen between "chi" and "3"
    # catches all forms; canonical label uses the spaced form.
    (['center for microsystem technology', 'imec'], 'imec'),

    # ---- UK ----------------------------------------------------------------
    ('university of oxford', 'Oxford'),
    ('university of cambridge', 'Cambridge'),
    ('university college london', 'UCL'),
    # normalize() folds curly apostrophes to ASCII, so one needle covers both
    # "King's" and "King’s".
    ('strathclyde', 'Strathclyde'),
    ('university of southampton', 'Southampton'),
    # The Optoelectronics Research Centre (ORC) is at the University of
    # Southampton; standalone mentions (no "University of Southampton" token)
    # fold to the same short.
    ('optoelectronics research centre', 'Southampton'),
    # Aston: all Aston University / Aston Institute of Photonic Technologies
    # variants collapse to the single short label 'Aston'.
    ('aston institute of photonic', 'Aston'),
    ('plymouth', 'Plymouth'),
    ('national physical lab', 'NPL UK'),
    ('stfc', 'STFC'),
    ('epsrc centre for doctoral training in applied photonics', 'EPSRC CDT Photonics'),
    ('nihr biomedical research', 'NIHR Biomedical Research Centre'),

    # ---- Ireland -----------------------------------------------------------
    (r're:trinity college du[bn]lin', 'Trinity College Dublin'),  # absorbs "Dunlin" misspelling
    ('university college cork', 'University College Cork'),
    ('university college dublin', 'University College Dublin'),
    ('tyndall', 'Tyndall'),

    # ---- Germany -----------------------------------------------------------
    (['max planck institute for the science of light',
      'max-planck institute for the science of light'], 'MPI Light'),
    ('max planck institute of microstructure', 'MPI Microstructure'),
    (['max planck institute for multidisciplinary sciences',
      'multidisziplinare naturwissenschaften'], 'MPI Multidisc Sci'),
    (['max-planck-institut fur quantenoptik', 'max planck institute of quantum optics',
      'max-planck institute of quantum optics', 'max-planck-institute of quantum optics'],
     'MPQ'),
    ('max plank for multidisciplinary sciences', 'MPI Multidisc Sci'),
    (['max born institute', 'max-born institute', 'max-born-institut'], 'Max Born'),
    ('max planck', 'Max Planck'),
    ('fraunhofer hhi', 'Fraunhofer HHI'),
    ('fraunhofer ilt', 'Fraunhofer ILT'),
    ('fraunhofer ims', 'Fraunhofer IMS'),
    ('fraunhofer iof', 'Fraunhofer IOF'),
    ('fraunhofer', 'Fraunhofer'),
    ('forschungszentrum julich', 'FZJ'),
    ('helmholtz center dresden-rossendorf', 'HZDR'),
    ('hzdr', 'HZDR'),
    # GSI (Darmstadt) — must be matched BEFORE the broad 'helmholtz' catch-all
    # below, which would otherwise swallow GSI's German name ("GSI
    # Helmholtzzentrum für Schwerionenforschung") and English name ("GSI
    # Helmholtz Centre for Heavy Ion Research") into 'Helmholtz Jena'.
    ('gsi helmholtz', 'GSI'),
    ('helmholtz', 'Helmholtz Jena'),
    ('rwth aachen', 'RWTH Aachen'),
    ([
        'ludwig-maximilians', 'ludwig maximilians',
        'ludwig maximilian university',
        # LIFE Center (Laser- und Immunologie-Forschungs-Einrichtungen Zentrum)
        # is an LMU Munich facility; the dashes are folded to "-" by normalize().
        'immunologie-forschungs-einrichtungen',
    ], 'LMU Munich'),
    ([
        'technical university of munich', 'technische universitat munchen',
        # "Technische Univ. München" arrives as "technische university munchen"
        # (Univ.->university folded, ü->u diacritic-stripped by normalize()).
        'technische university munchen',
    ], 'TU Munich'),
    ('tu berlin', 'TU Berlin'),
    ('tu darmstadt', 'TU Darmstadt'),
    ('tu dresden', 'TU Dresden'),
    (['karlsruhe institute of technology', 'karlsruher institut fur technologie'], 'KIT'),
    (['humboldt-universitat', 'humbholdt'], 'Humboldt'),
    (['friedrich-schiller', 'friedrich schiller'], 'Jena'),
    (['university of stuttgart', 'university of stuttgrt'], 'Stuttgart'),
    ('institute for microelectronics stuttgart', 'IMS CHIPS'),
    ('university of mainz', 'Mainz'),
    ('regensburg center for ultrafast', 'Regensburg'),
    ('leibniz universitat hannover', 'Leibniz U Hannover'),
    ('leibniz-institut fur oberflachenmodifizierung', 'IOM'),
    # IFW Dresden — Leibniz Institute for Solid State and Materials Research
    # (German "Leibniz-Institut für Festkörper- und Werkstoffforschung"). Cover
    # the English and German names plus the standard "IFW Dresden" acronym.
    (['leibniz institute for solid state and materials research', 'ifw dresden'],
     'IFW Dresden'),
    ('european x-ray free electron laser', 'European XFEL'),
    ('deutsches elektronen-synchrotron', 'DESY'),
    ('picoquant', 'PicoQuant GmbH'),
    ('trumpf', 'Trumpf'),
    ('bosch', 'Bosch'),
    ('marvel fusion', 'MARVEL Fusion GmbH'),
    (['weierstraß-institut', 'weierstrass-institut'], 'WIAS Berlin'),
    ('paderborn', 'Paderborn'),
    # German city Münster (accent-folded to "munster"), but NOT Ireland's
    # "Munster Technological University" (Cork) — the bare substring would grab
    # it once accents are folded, so exclude that one specific institution and
    # let it fall through to the fallback shortener, which keeps its full name.
    (['re:munster(?! technological)', 'university of muenster'], 'Münster'),
    ('saot', 'SAOT Erlangen'),
    # FAU Erlangen-Nürnberg: all Friedrich-Alexander spellings (hyphen,
    # en-dash, no-hyphen, English "Erlangen-Nuremberg") collapse to 'FAU'.
    # normalize() folds the en-dash to an ASCII hyphen, so the hyphen needle
    # below covers the en-dash spelling too; the no-hyphen form still needs its
    # own needle.
    # SAOT (graduate school) and MPI Light, both in Erlangen, are distinct
    # institutions handled by their own anchors above/below and are untouched.
    (['friedrich-alexander', 'friedrich alexander'], 'FAU'),
    (r're:\bchemnitz\b', 'TU Chemnitz'),
    ('brandenburgische technische', 'BTU Cottbus'),
    ('rheinland-pfalzische', 'RPTU'),
    ('christian-albrechts', 'Kiel'),
    ('otto-von-guericke', 'Magdeburg'),
    ('ferdinand-braun-institut', 'FBH'),
    (['physikalisch-technische bundesanstalt', 'physikalisch-technsche',
      'physikalisch technische bundesanstalt', 'physikalisch techniche bundesanstalt'], 'PTB'),
    ('phoenixd', 'Leibniz Hannover'),
    ('german aerospace center', 'DLR'),
    ('deeplight', 'DeepLight S.A./GmbH'),

    # Bare "ETH" is always ETH Zürich — there's no other ETH worth
    # distinguishing. Word-boundary regex so it doesn't fire inside
    # "Bethesda", "Methodist", etc.
    (r're:\beth\b', 'ETH Zürich'),
    ('eidgenossische technische hochschule', 'ETH Zürich'),
    # All of these are EPFL in Lausanne, Switzerland — distinct from
    # France's École Polytechnique (Paris) and Polytechnique Montréal.
    (['ecole polytechnique federale de lausanne',
      'swiss federal institute of technology lausanne',
      'swiss federal technology institute of lausanne', 'epfl'], 'EPFL'),
    ('paul scherrer', 'PSI'),
    # Bern University of Applied Sciences = Berner Fachhochschule, standard
    # short name BFH. Distinct from University of Bern ('U Bern'); match the
    # full applied-sciences phrase so the two never conflate.
    (['bern university of applied sciences', 'berner fachhochschule'], 'BFH'),
    ('centre suisse d', 'CSEM'),
    # IT'IS Foundation (Zurich) — Foundation for Research on Information
    # Technologies in Society.
    ('foundation for research on information technologies in society', "IT'IS"),

    # ---- France ------------------------------------------------------------
    ('institut d\'optique', 'Institut d\'Optique'),
    ('institut fresnel', 'Institut Fresnel'),
    # C2N (Centre de Nanoscience et Nanotechnologie) is at Paris-Saclay. Must
    # come BEFORE the generic paris-saclay anchor, since the C2N strings carry
    # "Université Paris-Saclay" in the address and would otherwise degrade to
    # plain "Paris-Saclay". The "(c2n)" token is distinctive to these strings.
    # Match both singular ("Nanotechnologie") and plural ("Nanotechnologies"),
    # the French ("Centre de … et [de] …") and English ("Center of … and …")
    # spellings, and the connecting "de"/"of" variants. All appear in the
    # source data (e.g. "Center of nanosciences and nanotechnologies, CNRS,
    # Univ. Paris Saclay" alongside the French forms).
    (r"re:cent(?:re|er) (?:de|of) nanoscience(?:s)? (?:et|and) (?:de )?nanotechnologie(?:s)?",
     'C2N Paris-Saclay'),
    # Accept both the hyphenated official form ("Paris-Saclay") and the space-
    # separated variant ("Paris Saclay") that appears in some affiliation strings
    # (e.g. "Université Paris Saclay" without the hyphen).
    ('paris-saclay', 'Paris-Saclay'),
    # The "Laboratoire de Physique de l'ENS / de l'École Normale Supérieure"
    # (LPENS) is the ENS physics department. Its affiliation strings list many
    # co-tutelles (ENS, PSL, CNRS, Sorbonne, Université Paris Cité) in varying
    # order, so without this specific anchor the generic Paris-Cité / Sorbonne /
    # CNRS anchors below would catch it inconsistently. Map the lab itself to
    # "ENS Paris". Placed before those generic anchors so it wins.
    (r"re:laboratoire de physique de l'(ens|ecole normale superieure)",
     'ENS Paris'),
    ('universite paris cite', 'U Paris Cité'),
    ('sorbonne', 'Sorbonne'),
    # Grenoble Alpes must come BEFORE CEA-LETI so combined strings with both
    # are attributed to Grenoble Alpes per ground truth. The "Univ." dotted
    # abbreviation is folded to "university" upstream in normalize(), so a
    # single "university grenoble alpes" anchor covers both spellings; the
    # no-dot "Univ Grenoble Alpes" form (untouched by the folder) keeps its
    # own anchor.
    (['universite grenoble alpes', 'university grenoble alpes', 'university of grenoble'],
     'Grenoble Alpes'),
    # CEA: combined CEA-Leti + CEA strings → CEA; pure CEA-LETI alone → CEA-Leti.
    ('cea-leti, cea,', 'CEA'),
    ('cea-leti', 'CEA-Leti'),
    ('cea,', 'CEA'),
    ('insa lyon', 'INSA Lyon'),
    # Université Marie et Louis Pasteur (Besançon) — formed 2025 from the
    # merger of UFC and UTBM. Must run BEFORE the generic 'cnrs' anchor so
    # joint strings like "Universite Marie et Louis Pasteur and CNRS" map to
    # UMLP rather than being swallowed by CNRS.
    ('marie et louis pasteur', 'UMLP'),
    # University of Burgundy (recently renamed "Université Bourgogne Europe")
    # and its physics lab "Laboratoire Interdisciplinaire Carnot de Bourgogne"
    # (ICB UMR 6303) all fold into 'Bourgogne'. These MUST precede the generic
    # 'cnrs' (and 'dijon') anchors so a joint string like "Université Bourgogne
    # Europe, CNRS, Laboratoire ... de Bourgogne" maps to Bourgogne, not CNRS.
    (['universite bourgogne europe', 'laboratoire interdisciplinaire carnot de bourgogne'],
     'Bourgogne'),
    ('cnrs', 'CNRS'),
    ('ecole normale superieure', 'ENS Paris'),
    # ULB's engineering faculty is literally named "École Polytechnique de
    # Bruxelles", so its affiliation strings contain "Ecole Polytechnique".
    # This must run BEFORE the generic Paris "ecole polytechnique," anchors
    # below, or the Brussels institution gets mislabelled "Polytechnique".
    (['ecole polytechnique,', 'institut polytechnique de paris'], 'IP Paris'),
    ('ecole centrale de lyon', 'Ecole Centrale de Lyon'),
    ('universite de montpellier', 'Université de Montpellier'),
    ('universite cote d', 'Université Cote d\'Azur'),
    ('xlim', 'XLIM'),
    ('iii-v lab', 'III-V Lab'),
    ('amplitude laser', 'Amplitude Laser'),
    ('luli', 'LULI'),
    ('thales', 'Thales'),
    ('centre national de la recherche scientifique', 'CNRS'),

    # ---- Italy -------------------------------------------------------------
    # ("Politechnico" misspelling is folded to "Politecnico" in normalize().)
    ('politecnico di milano', 'PoliMi'),
    ('politecnico di torino', 'PoliTo'),
    # PoliBa (Politecnico di Bari), distinct from Università di Bari ("Bari").
    ([
        'politecnico di bari', 'polytechnic university of bari',
    ], 'PoliBa'),
    ("sant'anna", "Scuola Superiore Sant'Anna"),
    ('sapienza', 'Sapienza'),
    # Florence. Cover the English name and the Italian "Università di Firenze"
    # plus the "Università degli Studi di Firenze" long form (the "degli studi di
    # firenze" needle is robust to the "Univ." abbreviation, which normalize()
    # folds to "university degli studi di firenze").
    (['universita di firenze', 'degli studi di firenze', 'university, florence'], 'Florence'),
    ('universita di pavia', 'Pavia'),
    ('university of padova', 'Padua'),
    # (Università della Campania is anchored later as 'UniCampania' — search
    # for "Luigi Vanvitelli" below.)
    ('istituto di fotonica e nanotecnologie', 'CNR-IFN'),
    ('cnit', 'CNIT'),
    ([
        'consiglio nazionale delle ricerche', 'cnr,',
        'national research council (cnr)',
    ], 'CNR Italy'),
    (['national institute of optics-national research council', 'cnr-ino'], 'CNR-INO'),
    ('sezione di perugia', 'Sezione di Perugia'),
    ('sezione di roma', 'Sezione di Roma'),
    ('osservatorio astrofisico di catania', 'INAF'),
    ('enrico fermi research center', 'Enrico Fermi Research Center (CREF)'),
    ("degli studi dell'aquila", 'University of L\'Aquila'),

    # ---- Spain -------------------------------------------------------------
    ('icfo', 'ICFO'),
    ('universitat politecnica de catalunya', 'UPC'),
    (['csic,', 'consejo superior de investigaciones'], 'CSIC'),
    ('instituto de ciencia de materiales de madrid', 'ICMM'),
    ('universitat rovira', 'URV'),
    # University of Zaragoza. The Aragón Institute of Engineering Research (I3A)
    # is a research institute hosted there; its strings carry "Universidad de
    # Zaragoza" after the institute name, but the comma-based fallback would keep
    # the leading institute segment, so anchor the university (Spanish + English)
    # and the institute name itself to the bare place name.
    ('donostia international physics center', 'DIPC'),
    # iPRONICS (Valencia) — drop the "Programmable Photonics" descriptor and the
    # "S.L." legal tail the fallback would otherwise keep.
    ('ipronics', 'iPRONICS'),

    # ---- Portugal ----------------------------------------------------------
    ('instituto de plasmas e fusao nuclear', 'IPFN'),
    ('instituto superior tecnico', 'IST Lisbon'),
    ('ciceco', 'Aveiro'),
    ('university of porto', 'Porto'),
    ('universidade de lisboa', 'Lisbon'),
    ('instituto de engenharia de sistemas e computadores', 'INESC MN'),
    ('glophotonics', 'GLOphotonics'),

    # ---- Netherlands -------------------------------------------------------
    ('eindhoven university of technology', 'TU Eindhoven'),
    ('delft university of technology', 'TU Delft'),
    ('university of twente', 'Twente'),
    ('university amsterdam', 'Amsterdam'),
    ('institute: amsterdam medical', 'Amsterdam UMC'),

    # ---- Belgium -----------------------------------------------------------
    ('ku leuven', 'KU Leuven'),
    ('vrije universiteit brussel', 'VUB'),
    # Ghent University, incl. the Dutch name ("Universiteit Gent"), the
    # "Gent University" half-translation, and the abbreviated "Univ. Gent" form
    # (which normalize() folds to "university gent"), all map to the English
    # short. (The University Hospital "UZ Gent" is a separate body and keeps its
    # own label — it carries neither "university" nor "ghent".)
    (['ugent', 'universiteit gent', 'gent university', 'university gent'], 'Ghent'),

    # ---- Nordics -----------------------------------------------------------
    ([
        'technical university of denmark', 'danmarks tekniske universitet',
        'denmark technical university', 'danmark technical university',
        'dtu copenhagen',
    ], 'DTU'),
    ('danish fundamental metrologi', 'DFM'),
    (['dtu electro', 'dtu,'], 'DTU'),
    (['niels bohr institute', 'university of copenhagen'], 'Copenhagen'),
    # KTH, incl. the Swedish name "Kungliga Tekniska Högskolan" (diacritics
    # already folded by normalize()).
    (['royal institute of technology', 'kungliga tekniska'], 'KTH'),
    ('chalmers', 'Chalmers'),
    ('linkoping', 'Linköping'),
    ('aalto', 'Aalto'),
    # VTT Technical Research Centre of Finland (the "Ltd."/"Oy" legal suffix and
    # the Centre/Center spelling both vary); the bare "VTT" acronym is the short.
    (r're:\bvtt\b', 'VTT'),

    # ---- Austria -----------------------------------------------------------
    ([
        'tu wien', 'technische universitat wien',
        # the "Univ." abbreviation folds to "university" in normalize(), so the
        # German "Technische Univ. Wien" arrives as "technische university wien".
        'technische university wien',
        'vienna university of technology',
    ], 'TU Vienna'),
    ('graz university of technology', 'TU Graz'),
    ('iqoqi', 'IQOQI'),
    ('institute of science and technology austria', 'IST Austria'),

    # ---- Eastern Europe ----------------------------------------------------
    ('czech technical university', 'Czech TU Prague'),
    ('charles university', 'Charles U Prague'),
    ('czech academy', 'Czech Academy'),
    ('eli beamlines', 'ELI-Beamlines'),
    (['eli-alps', 'eli alps'], 'ELI-ALPS'),
    ('cesnet', 'CESNET'),
    ('hilase', 'HiLASE Centre'),
    ('palacky university', 'Palacky University'),
    ('alexander dubcek', 'Alexander Dubček University of Trenčín'),
    ('jozef stefan', 'Jozef Stefan Institute'),
    # University of Warsaw, incl. the Polish name "Uniwersytet Warszawski".
    ('uniwersytet warszawski', 'Warsaw U'),
    ('warsaw university of technology', 'Warsaw UT'),
    # Łukasiewicz Institute of Microelectronics and Photonics (IMiF, Poland).
    # 2025 strings appear as "Łukasiewicz Research Network, Institute of
    # Microelectronics and Photonics" or the bare "Institute of Microelectronics
    # and Photonics" — neither contains "lukasiewicz institute of
    # microelectronics". Cover all forms here, and BEFORE both the bare
    # 'warsaw,' city anchor (so the ", Warsaw, Poland" address-tailed variants
    # don't degrade to 'Warsaw') and the Singapore A*STAR "institute of
    # microelectronics" anchor further below (so they aren't mislabelled A*STAR).
    (['lukasiewicz research network', 'institute of microelectronics and photonics'],
     'Lukasiewicz IMiF'),
    ('warsaw,', 'Warsaw'),
    # Wroclaw University of Science and Technology -> Wroclaw. Match the full
    # institution phrase so the separate "Gekko Photonics, Wroclaw" company
    # (which only carries the CITY token) is never swept up. Cover the
    # accented "Wrocław" spelling too.
    ('wrocław university of science and technology', 'Wroclaw'),
    ('uniwersytet mikolaja kopernika', 'Nicolaus Copernicus'),
    ('polish academy', 'Polish Academy'),
    # FTMC's English name; place before bare 'vilnius,' so it wins for the
    # address-bearing variant ("..., Vilnius, Lithuania") too.
    ('center for physical sciences', 'FTMC Vilnius'),
    ('slovak centre of scientific', 'SCSTI Slovakia'),
    ('iict', 'IICT'),
    ('national hellenic research', 'NHRF'),
    ('aristotle', 'Aristotle'),
    ('thessaloniki', 'Thessaloniki'),
    ('university of athens', 'U Athens'),
    # Koç University, Istanbul (Turkish "Koç Üniversitesi"; the ç/ü are folded by
    # normalize(), so the ASCII needle covers both spellings).
    ('koc universitesi', 'Koç'),
    ('middle east technical', 'METU'),

    # ---- Israel ------------------------------------------------------------
    ('technion', 'Technion'),
    ('weizmann', 'Weizmann'),
    (['tel aviv university', 'tel-aviv university'], 'TAU'),
    ('hebrew university', 'Hebrew U'),
    (['bar-ilan', 'bar ilan'], 'Bar-Ilan'),
    ('hadassah-hebrew-university', 'Hebrew U'),

    # ---- Russia / former Soviet --------------------------------------------
    ('ioffe institute', 'Ioffe'),
    ('a.v. rzhanov institute', 'Rzhanov ISP'),
    ('moscow institute of physics and technology', 'MIPT'),
    ('moscow state university', 'Moscow State'),
    ('tomsk state university of control systems', 'TUSUR'),
    ('v.e. zuev institute', 'Zuev Institute'),
    ('kutateladze inst', 'Kutateladze Institute'),
    ('russian quantum', 'Russian Quantum Ctr'),
    ('russian academy of science', 'RAS'),
    ('nas ra institute of chemical physics', 'NAS RA Institute of Chemical Physics'),

    # ---- China: top universities (specific city/name BEFORE generic) ------
    # Many Chinese universities have multiple full-name spellings and abbrev.
    # HUST's Shenzhen satellite ("Shenzhen Huazhong University of Sci. and
    # Technol. Research Institute") is a distinct branch from the Wuhan
    # flagship — same parent name, different city, separate institute. Pin
    # the Shenzhen variant first so the bare-Huazhong anchor below doesn't
    # swallow it the way it would otherwise.
    ('shenzhen huazhong', 'HUST Shenzhen'),
    (['huazhong university of scien', 'hust,'], 'Huazhong'),
    ('tsinghua university', 'Tsinghua'),
    (['beijing national research center for information science and technology',
      'beijing national research center for information and technology'], 'BNRist'),
    # "Peking University Yangtze Delta Institute of Optoelectronics" is a
    # separate campus/institute (Nantong, Jiangsu) and keeps its own label;
    # it must be matched BEFORE the generic "peking universit" anchor.
    ('peking university yangtze delta', 'Peking U Yangtze Delta'),
    (['peking university', 'pku'], 'Peking U'),
    ('beijing institute of technology', 'BIT'),
    ('beihang', 'Beihang'),
    (['beijing university of posts and telecom', 'beijing university of posts & telecom'],
     'BUPT'),
    ('beijing university of technology', 'BJUT'),   # bare "Beijing" names no one university
    ('beijing normal university', 'BNU'),
    ('fudan', 'Fudan'),
    (['shanghai jiao tong', 'shanghai jiaotong'], 'SJTU'),
    ('sjtu-pinghu institute', 'SJTU-Pinghu'),
    ('shanghaitech', 'ShanghaiTech'),
    # CAS sub-institutes are split by campus/institute rather than collapsed to
    # a single "CAS". Each institute is detected whether or not the string also
    # carries "Chinese Academy of Sciences" / "CAS", so these run BEFORE the
    # generic 'chinese academy of sciences' anchor below. Bare strings that name
    # no specific institute fall through to that generic anchor and stay 'CAS'.
    #   IOP   Institute of Physics, Beijing (+ Beijing Natl Lab for Condensed Matter)
    #   IOS   Institute of Semiconductors, Beijing
    #   IME   Institute of Microelectronics, Beijing (CAS — distinct from A*STAR IME)
    #   ICT   Institute of Computing Technology, Beijing
    #   AIR   Aerospace Information Research Inst / Natl Key Lab of Microwave Imaging
    #   SIMIT Shanghai Institute of Microsystem and Information Technology
    #   SIOM  Shanghai Institute of Optics and Fine Mechanics
    #   FJIRSM Fujian Institute of Research on the Structure of Matter, Fuzhou
    #   XIOPM Xi'an Institute of Optics and Precision Mechanics
    #   UCAS  University of Chinese Academy of Sciences (the CAS-affiliated university)
    ([
        'beijing national laboratory for condensed matter physics',
        'institute of physics, cas', 'institute of physics, chinese',
    ], 'CAS IOP Beijing'),
    # "Institute of Physics, Beijing, ..." (no "CAS"/"Chinese Academy" token,
    # only the city) is the CAS Institute of Physics in Beijing — confirmed by
    # its co-affiliation with UCAS in the data. Anchor the city-tailed form
    # specifically; IoP *departments* of named universities (EPFL, Mainz,
    # Amsterdam, Belgrade, …) carry their parent's name and resolve via that
    # parent's anchor/the fallback, so they are unaffected. The bare,
    # location-less "Institute of Physics" alt-name is pinned via RAW_OVERRIDES.
    ('institute of physics, beijing', 'CAS IOP Beijing'),
    # Institute of Semiconductors at CAS (Beijing). Require the CAS context
    # ("Chinese Academy" or ", CAS") so the same-named institute at the *Henan*
    # Academy of Sciences is NOT swept in (it stays 'Henan Academy of Sciences').
    ([
        'institute of semiconductors, chinese academy',
        'institute of semiconductors,chinese academy',
        'institute of semiconductors, cas',
    ], 'CAS IOS Beijing'),
    ([
        'institute of microelectronics, chinese academy',
        'institute of microelectronics of the chinese academy',
    ], 'CAS IME Beijing'),
    ('institute of computing technology, chinese academy', 'CAS ICT Beijing'),
    ('aerospace information research institute', 'CAS AIR Beijing'),
    ('shanghai institute of microsystem', 'SIMIT'),
    ('shanghai institute of optics and fine mechanics', 'SIOM'),
    ('fujian institute of research on the structure of matter', 'FJIRSM'),
    (r"re:xi'an institute of optics and precision mechanics", 'CAS XIOPM'),
    (['university of chinese academy', 'niversity ofchinese academy'], 'UCAS'),
    ('shanghai institute of ceramics', 'SICCAS'),
    ('shanghai engineering research center of energy efficient', 'SERC-EECAI Shanghai'),
    (['zhejiang university', 'zju-hangzhou'], 'Zhejiang'),
    ('zhejiang lab', 'Zhejiang Lab'),
    ('nanjing university of aeronautics', 'NUAA'),
    ('nanjing university of posts and telecommunications', 'NUPT'),
    ('southeast university', 'Southeast U'),
    ('purple mountain lab', 'Purple Mountain Lab'),
    ('nankai', 'Nankai'),
    # NOTE: no bare-city "xi'an," anchor here. It was dead code before
    # normalize() folded punctuation (the source data's curly apostrophe in
    # "Xi’an," never matched an ASCII needle), and once the fold makes it live
    # it does the wrong thing — matching the CITY in an address tail and
    # clobbering the real institution (e.g. "QXP Technology Inc, Xi'an, China"
    # -> "Xi'an"). Same bare-city mistake the Rochester/Sydor LATE anchors were
    # removed for; specific Xi'an institutions (Jiaotong, Xidian, XIOPM) have
    # their own anchors above, and everything else should fall through to the
    # fallback shortener, which keeps the leading institution name.
    (['university of electronic science and technology',
      'university electronic sci. & tech. of china', 'university of electronic science & tech',
      'uestc'], 'UESTC'),
    (['university of science and technology of china',
      'university of science and technology of chin,'], 'USTC'),
    (['chinese academy of science', 'chinese academic of science'], 'CAS'),
    ('chinese academy of medical sciences', 'CAMS-PUMC'),
    ('south china normal', 'South China Normal University'),
    ('south china university of technology', 'SCUT'),
    ('south china academy of advanced opto', 'SCAAO'),
    ('shenzhen technology', 'Shenzhen Tech U'),
    ('southern university of science and technology', 'SUSTech'),
    # HK: order matters — more-specific first.
    ('hong kong university of sci', 'HKUST'),
    (r're:^hong kong university(?! of)', 'HKU'),
    (['city university of hong kong', 'city university hong kong'], 'CityU HK'),
    (['chinese university of hong kong (shenzhen)', 'chinese university of hong kong, shenzhen'],
     'CUHK Shenzhen'),
    ('chinese university of hong kong', 'CUHK'),
    ('hong kong polytechnic', 'PolyU HK'),
    ('hong kong baptist', 'HK Baptist'),
    (['university of hong kong', 'the university of hongkong'], 'HKU'),
    ('pui ching middle school macau', 'Pui Ching Middle School Macau'),
    # National Taiwan University (NTU). NTUST ("… of Science and Technology") is a
    # SEPARATE school, handled earlier as 'NTUST'; keep only the plain-NTU forms
    # here (incl. a common misspelling) so NTUST no longer leaks in as 'NTU Taiwan'.
    ('national taiwan university', 'NTU Taiwan'),
    (['national tsing hua', 'national tsing-hua'], 'NTHU'),
    ([
        'national yang ming chiao tung', 'national ang ming chiao tung',
        'national yaming chiaotung',
    ], 'NYCU'),
    ('national cheng kung', 'NCKU'),
    ('chengdu', 'Chengdu'),
    # Its other campuses fall to the late "CUP" entry.
    ('university of petroleum (beijing)', 'CUP Beijing'),
    ('national university of defense technology', 'NUDT'),
    ([
        'national engineering research center for next generation internet access',
        'national engineering research center of next generation internet access-system',
    ], 'NERC-NGIAS Wuhan'),
    ('chongqing university', 'CQU'),
    ('guangdong laboratory of artificial intelligence', 'GDLAB AI SZ'),
    ('guangdong university of technology', 'Guangdong U Tech'),
    ('harbin institute of technology', 'HIT'),
    ('hefei national laboratory', 'Hefei Natl Lab'),
    ('ningbo ori-chip', 'Ningbo Ori-chip'),
    ('henan academy', 'Henan Academy of Sciences'),
    ('henan normal university', 'Henan Normal University'),
    ('hebei,', 'Hebei University'),
    ('hubei optical fundamental', 'HUST'),
    ('fujian science', 'Fujian S&T Innovation Lab'),
    ('optics valley lab', 'Optics Valley Lab'),
    ('zte ', 'ZTE'),
    ('hanjiang national laboratory', 'Hanjiang National Lab'),
    ('china mobile xiong', 'China Mobile Xiong’an'),
    ('china mobile research', 'China Mobile'),
    ('china telecom research', 'China Telecom'),
    ('china academy of electronics', 'CAEIT'),
    ('accelink', 'Accelink'),
    ('state key laboratory of optical fiber and cable', 'YOFC'),
    ('huawei', 'Huawei'),
    ('berxel photonics', 'Berxel Photonics'),
    (['liobate technology', 'liobate technologies'], 'Liobate'),
    (['zhangjiang lab', 'zhang jiang laboratory'], 'Zhangjiang Laboratory'),
    ('ccdc drilling', 'CCDC Drilling Research Institute'),
    ('national key laboratory of advanced micro and nano manufacture', 'National Key Lab AMNM'),
    ('bangladesh university of engineering', 'BUET'),
    ('consorzio nazionale interuniversitario per le telecomunicazioni', 'CNIT Italy'),
    ('icrea', 'ICREA'),
    ('vereshchagin institute', 'Vereshchagin IHPP'),
    ('state key laboratory for artificial microstructure', 'Peking U'),
    ('state key laboratory of information photonics and optical communications', 'BUPT'),
    ('state key laboratory of photonics and communications', 'SKL Photonics & Comm'),
    ('state key laboratory of transient optics and photonics', 'CAS XIOPM'),
    ('laboratory of solid state optoelectronics', 'CAS IOP Beijing'),

    # ---- Japan -------------------------------------------------------------
    ('the university of tokyo', 'U Tokyo'),
    ('tokyo university of science', 'Tokyo U Science'),
    ('tokyo institute of technology', 'Tokyo Tech'),
    ('tokyo metropolitan university', 'Tokyo Metropolitan University'),
    ('tokyo university of agriculture and technology', 'TUAT'),
    ('university of electro-communications', 'U Electro-Comm Tokyo'),
    ('graduate institute for advanced studies', 'SOKENDAI'),
    (['okinawa institute of science', 'okinawa inst of science'], 'OIST'),
    ('chitose institute of science', 'Chitose'),
    ('toyota research institute of north america', 'TRINA'),
    # AIST (Japan's Natl. Inst. of Advanced Industrial Science and Technology).
    # Use \b word boundaries so the short "aist" token can't fire inside
    # "KAIST" (Korea) or "NAIST" (Nara), which are different institutions
    # handled by their own anchors below — \b doesn't match between letters,
    # so "kaist" / "naist" can't trigger this. The boundary anchor matches
    # the bare token too ("AIST" / "AISt" with nothing after), so the special
    # exact-match RAW_OVERRIDES for those forms are not needed.
    ([r're:\baist\b', 'natl inst of adv industrial'], 'AIST Japan'),
    (['nict ', 'national inst of information & comm tech'], 'NICT'),
    ('riken', 'RIKEN'),
    ('mitsubishi electric', 'Mitsubishi Electric'),
    ('toshiba', 'Toshiba'),
    ('furukawa fitel', 'Furukawa FITEL Optical Components'),
    ('nec ', 'NEC'),
    ('ntt innovative devices', 'NTT Innovative Devices Corporation'),
    ('nippon telegraph & telephone', 'NTT Japan'),
    # NTT: the bare "NTT Inc., <city>" parent-company form and all other NTT
    # subdivisions collapse to 'NTT' (company suffix dropped). Named NTT spin-out
    # corporations with a distinct identity (e.g. NTT Innovative Devices) keep
    # their own label above.
    (['ntt,', 'ntt '], 'NTT'),
    ('kddi', 'KDDI'),
    ('samusng r&d japan', 'Samsung'),  # "Samusng" is a typo for Samsung
    ('joint attosecond science laboratory', 'Joint Attosecond Science Laboratory'),
    ('tokushima', 'Tokushima'),
    ('nara institute of science and technology', 'NAIST'),
    ('functional nanosystems', 'Functional Nanosystems'),

    # ---- Korea -------------------------------------------------------------
    (['korea advanced institute of science', 'korea advanced inst of science'], 'KAIST'),
    # Daegu Gyeongbuk Institute of Science & Technology — the "&" and spelled-out
    # "and" forms both fold to DGIST.
    ('daegu gyeongbuk', 'DGIST'),
    ('yonsei', 'Yonsei'),
    # "Korea University of Science and Technology" (UST, Daejeon) must be matched
    # BEFORE the generic "korea university" below — otherwise that substring
    # mislabels UST as Korea University (Seoul), an unrelated school. One base
    # needle covers the bare form and the "(UST)"/"(KIST)" campus variants.
    ('korea university of science and technology', 'UST'),
    # "Korea" alone is the country, so this one keeps its designator (see
    # _POLISH_KEEP).
    ('korea university', 'Korea Univ'),
    ('pohang university of science and technology', 'POSTECH'),
    (['gist', 'gwangju institute of science and technology'], 'GIST'),
    # \b so it doesn't fire inside accent-folded Portuguese "elétrica" ->
    # "eletrica" (contains the substring "etri").
    ([r're:\betri\b', 'electronics and telecommunications research institute'], 'ETRI'),
    ('kist ', 'KIST'),
    ('korea institute of science and technology', 'KIST'),
    ([
        'kriss', 'korea research institute of standards and science',
        'korea research institute of standard and science',
    ], 'KRISS'),

    # ---- Singapore / SE Asia ----------------------------------------------
    ('nanyang technological university', 'NTU Singapore'),
    ('national university of singapore', 'NUS'),
    ('singapore university of technology and design', 'SUTD'),
    (['a*star', 'agency for science, technology and research'], 'A*STAR'),
    # A*STAR Singapore sub-institutes fold into 'A*STAR'. By the time we reach
    # here the conflicting same-named institutes have already been routed away:
    #   - "Institute of Microelectronics, Chinese Academy of Sciences" -> CAS IME Beijing
    #   - Łukasiewicz "Institute of Microelectronics and Photonics" (Poland) -> Lukasiewicz IMiF
    # so the remaining "Institute of Microelectronics" strings are Singapore.
    # We deliberately do NOT use a bare "institute of microelectronics" anchor
    # (too greedy — it swept up the Polish/Henan institutes); the "(ime)" and
    # trailing-comma forms are what the Singapore strings actually carry.
    (['institute of microelectronics (ime)', 'institute of microelectronics,',
      'institute for infocomm research'], 'A*STAR'),
    ('maritime', 'Maritime Port Authority'),
    ('singtel', 'Singtel'),
    ('nstic', 'NSTIC Singapore'),
    ('silterra malaysia', 'SilTerra Malaysia'),
    ('silterra', 'SilTerra'),
    # Bare/abbreviated Nanyang (Singapore) forms. CDPT, SPMS and EEE are all
    # NTU Singapore units, and "Nanyang Technological Institute" is a typo for
    # the University. These fold into 'NTU Singapore'. Placed in the Singapore
    # section, AFTER the Taiwan anchors (NTU Taiwan / NYCU / NTHU) and the
    # Athens anchor (NTUA) have already run, so they can't capture those.
    (['nanyang technological institute', r're:\bntu\b'], 'NTU Singapore'),
    ('university of the philippines', 'UP Visayas'),

    # ---- India -------------------------------------------------------------
    # Every campus is "IIT <Campus>" by the campus rule; first the ones written
    # by another name for the campus, or with something in between.
    ('indian institute of technology (bhu)', 'IIT BHU'),
    ('indian institute of technology (indian school of mines)', 'IIT ISM Dhanbad'),
    ('indian institute of technology new delhi', 'IIT Delhi'),
    ('indian institute of technology chennai', 'IIT Madras'),
    ('indian institute of technology kharagour', 'IIT Kharagpur'),
    ('indian institute of technology (iit) indore', 'IIT Indore'),
    (r're:indian institute of technology' + _UC_SEP + _CAMPUS, 'IIT {campus}'),
    (r're:\biit ' + _CAMPUS, 'IIT {campus}'),
    ('indian institute of information technology', 'IIIT'),
    ('indian institute of science', 'IISc Bangalore'),
    ('tata institute of fundamental research', 'TIFR'),
    (['hyderabad,', 'university of hyderabad'], 'UoH'),
    ('punjab engineering college', 'Punjab Engineering College'),

    # ---- Australia / NZ ----------------------------------------------------
    ('australian national university', 'ANU'),
    ('university of sydney', 'Sydney'),
    ('university of new south wales', 'UNSW'),
    (['university of melbourne', 'the university of mlebourne'], 'Melbourne'),
    ('monash', 'Monash'),
    (['royal melbourne institute of technology', 'rmit'], 'RMIT'),
    ('university of western australia', 'UWA'),
    (r're:university of technology' + _UC_SEP + r'sydney', 'UTS Sydney'),
    ('macquarie', 'Macquarie'),
    # COMBS Centre (ARC Centre of Excellence in Optical Microcombs for
    # Breakthrough Science): a distributed centre with no single host university
    # (members span Sydney, Monash, Swinburne, Adelaide, ANU), so every spelling
    # canonicalizes to the centre's own short label "COMBS Australia" rather than
    # any one university. Covers the British/American "Centre/Center", "in/for",
    # the "COMBS and Optical Sciences Centre" and bare "COMBS Centre of
    # Excellence" variants, and the "(COMBS)" acronym form. MUST precede the
    # bare-university anchors below (e.g. "swinburne"): a string like
    # "…Microcombs… (COMBS), Swinburne University…" should resolve to the centre,
    # not to whichever member university happens to appear in the same line.
    (['optical microcombs', 'combs and optical sciences centre', 'combs centre of excellence'],
     'COMBS Australia'),
    ('swinburne', 'Swinburne'),
    ('ozgrav', 'OzGrav'),
    ('victoria university of wellington', 'Victoria U Wellington'),
    ('dodd-walls', 'Dodd-Walls Centre'),

    # ---- Canada ------------------------------------------------------------
    ('national research council canada', 'NRC Canada'),
    ('defence research and development canada', 'DRDC'),

    # UNAM — Universidad Nacional Autónoma de México (National Autonomous
    # University of Mexico). "UNAM" is the standard short name. Cover the
    # Spanish name, the English translation, and the bare acronym.
    (['national autonomous university of mexico', r're:\bunam\b'], 'UNAM'),
    ('universidade federal de pernambuco', 'UFPE'),
    # Federal University of Alagoas (UFAL) — English and Portuguese spellings
    # are the same institution → 'Alagoas'. The Federal *Institute* of Alagoas
    # (IFAL) is a separate body and keeps its own label (anchor below).
    (['universidade federal de alagoas', 'federal university of alagoas'], 'Alagoas'),
    ('federal institute of alagoas', 'Federal Institute of Alagoas'),
    (['universidade estadual de campinas', 'unicamp'], 'Unicamp'),
    ('university of sao paulo', 'São Paulo'),
    ('usp - instituto de fisica de sao carlos', 'São Paulo'),
    ('centro brasileiro de pesquisas fisicas', 'CBPF'),
    ('south african astronomical observatory', 'SAAO'),

    # ---- Middle East -------------------------------------------------------
    ('king abdullah university of science', 'KAUST'),
    ('king fahd university of petroleum', 'KFUPM'),
    ('expec advanced research', 'EXPEC ARC'),
    ('technology innovation institute', 'TII Abu Dhabi'),

    # ---- Cross-cutting US specialty ---------------------------------------
    ('augustana', 'Augustana'),
    (r're:\bwilliams\b', 'Williams'),   # not "Williamsburg"
    ('middle tenesse state', 'Middle Tennessee State'),
    ('staten island', 'Staten Island'),
    ('farmingdale state college', 'Farmingdale State College'),
    (['byu,', 'brigham young'], 'BYU'),
    ('iowa state', 'Iowa State'),
    # NOTE: there is intentionally no bare ('university park', ...) anchor here.
    # "University Park" is a campus town, not an institution: it's Penn State's
    # main campus (handled by the PA-/ZIP-qualified needles on the Penn State
    # anchor above) and also SMU's town ("University Park, TX"). A bare token
    # anchor mislabeled both as "University Park"; without it, any unqualified
    # leftover falls through to the fallback shortener instead.
    ('center for optical materials science and engineering', 'Clemson'),
    ('usra research institute for advanced computer science', 'USRA RIACS'),
    ('institut interdisciplinaire d', '3IT Sherbrooke'),  # Institut Interdisciplinaire d'Innovation Technologique
    ('triangle regional research', 'TRRDC'),
    ('ipg photonics', 'IPG Photonics'),
    ('ansys', 'Ansys'),
    ('comsol', 'Comsol Multiphysics'),
    ('axiomatic-ai', 'Axiomatic-AI'),
    ('adtech optics', 'AdTech Photonics'),
    ('national center for atmospheric research', 'NCAR'),
    ('lawrence semiconductor', 'LSRL'),
    ('postdoctoral research associate', 'NRC Postdoc'),
    ('qioptiq', 'Qioptiq Ltd.'),

    # ---- Misc / very specific institutions ---------------------------------
    ('advanced fiber resources milan', 'AFR Milan'),
    ('iberian nanotechnology lab', 'INL'),
    # Generic department abbreviations like "EE," and "ECE," are too brittle —
    # they catch unrelated strings ("Fort Lee, NJ", "Singapore, Singapore"
    # post a 'NTU, EEE,' prefix). Removed; the fallback shortener can do better.
    ('joint quantum institute', 'Maryland'),
    ('hpe ', 'HPE Labs'),
    ('core4ce', 'Core4ce'),

    # ---- Lebanon -----------------------------------------------------------

    # ---- Other catch-all institutes ----------------------------------------
    ('av inc.', 'AV Inc.'),

    # ---- Ad-hoc rarities ---------------------------------------------------
    ('notre dame', 'Notre Dame'),
    ('binghamton', 'Binghamton'),
    ('university of cologne', 'U Cologne'),
    # ---- bare-name short forms (prefer the plain place/proper name) --------
    # These institutions are routinely referred to without a "U"/"University"
    # qualifier in the field, and the bare form is unambiguous here.
    ('university of campinas', 'Unicamp'),
    ('university of kaiserslautern', 'Kaiserslautern'),
    # Konstanz: the data carries a misspelling ("Kostanz"). Anchor both the
    # correct and the typo'd spelling to the canonical bare name so neither
    # falls through to a "U Kostanz" fallback.
    ('university of kostanz', 'Konstanz'),
    # ---- special relabels --------------------------------------------------
    # "University of Los Angeles" is a mangled "University of California, Los
    # Angeles"; there is no separate UCLA-less institution by that name.
    ('university of los angeles', 'UCLA'),
    # Università della Campania "Luigi Vanvitelli".
    (['university of campania', 'universita della campania'], 'UniCampania'),
    # Diamond SA (fiber-optic connector maker, Losone, Switzerland). The raw
    # string is "Diamond Company"; map to its proper short name.
    ('diamond company', 'Diamond SA'),
    # ---- cross-year / variant-phrasing merges -----------------------------
    # Same institution written different ways across the 2025/2026 programs.
    # Fold each alternate phrasing onto the canonical (bare, per house style)
    # label its other spelling already resolves to.
    ('imperial college', 'Imperial'),          # bare "Imperial College" (no London)
    # Case-only typos in acronyms.
    # SJTU lowercase form.
    ('sjtu', 'SJTU'),
    # Ruhr University Bochum: many hyphen/spelling variants -> one label.
    (['ruhr-universitat-bochum - puls group', 'ruhr-universitat bochum',
      'ruhr universitat bochum', 'ruhr-university bochum', 'ruhr-university-bochum',
      'ruhr university bochum'], 'RUB'),
    # ---- garbled / typo'd source strings ----------------------------------
    # These raw spellings are mangled enough that the normal anchors miss them;
    # fold each onto the correct institution. Substrings (not exact overrides)
    # so the address-tailed variants ("…, Bath, United Kingdom") match too.
    ('colorado university of boulder', 'CU Boulder'),  # scrambled CU Boulder

    # (Tokyo Metropokitan University typo is folded to "metropolitan" in
    # normalize(), so the main 'tokyo metropolitan university' anchor catches it.)
    ('standford university', 'Stanford'),
    ('pennslvania state university', 'Penn State'),
    ('technical university muncih', 'TU Munich'),
    (['philipps-universitat marburg', 'phillips-university marburg'], 'Marburg'),
    # The "universit'a" form is a mangled "università" (the à arrived as a
    # quote+a), a LETTER corruption normalize() can't fix, so it keeps its own
    # needle. The two real "università dell'insubria" spellings differ only by
    # apostrophe glyph, which normalize() folds, so one ASCII needle covers both.
    ("universit'a dell'insubria", 'Insubria U'),
    ('universita di pisa', 'U Pisa'),
    ('university of kansas', 'U Kansas'),

    # Laboratoire Pierre Aigrain / former UPMC Paris 6 — the ENS Paris physics
    # lab; fold the historical Pierre-et-Marie-Curie / Paris 6 form to ENS Paris.
    ('pierre et marie curie', 'ENS Paris'),
    # "Institute of Quantum Electronics Zurich (ETHZ)" and similar ETH Zürich
    # spellings -> ETH Zürich (matches the existing ETH handling).
    (r're:\bethz\b', 'ETH Zürich'),
    (['university wurzburg', 'university wuerzburg'], 'Würzburg'),
    ('european laboratory for non-linear spectroscopy', 'LENS'),
    ('ernst ruska-centre', 'Ernst Ruska Centre'),
    # NEST = the CNR-Istituto Nanoscienze + Scuola Normale Superiore lab in Pisa,
    # written with the "(NEST)" tag in some forms and as a leading "NEST" in
    # others; both fold to NEST.
    ('nest cnr-istituto nanoscienze', 'NEST'),
    ('nrc post-doctoral research associate', 'NRL'),
    ('ihp-leibniz institut', 'IHP'),
    # Peter Grünberg Institute (all spellings: "Gruenberg"/"Grünberg"->"grunberg"
    # after diacritic folding, hyphenated or not) is part of Forschungszentrum
    # Jülich; map every form there so the various long "Peter[- ]Grünberg-
    # Institute (PGI-N)" spellings all collapse to it.
    (r're:peter[- ]gr(?:ue|u)nberg', 'FZJ'),
    ('paul drude institute', 'Paul Drude Institute'),
    # German-language form of the same institute (Paul-Drude-Institut für
    # Festkörperelektronik); normalize() has already folded the diacritics and
    # dashes, so the needle is plain ASCII.
    ('paul-drude-institut', 'Paul Drude Institute'),
    ('mohammed vi polytechnic', 'Mohammed VI'),
    # Wroclaw (some sources use the typo "Universityof").
    (r're:\binstitut universitaire de france\b', 'IUF'),
    ('celare quantum communications', 'Celare'),
    ('austrian institute of technology', 'AIT'),
    # "Dipartimento di Scienze, Università degli Studi Roma" = Roma Tre's
    # science dept; and the explicit "Università Roma Tre" form.
    ('universita degli studi roma', 'Roma Tre'),
    # Note: "Institut Polytechnique de Paris" -> "IP Paris" and "Silicon Austria
    # Labs GmbH" -> "Silicon Austria Labs" are applied by editing their existing
    # curated anchors earlier in this list.
    ('de vinci higher education', 'De Vinci'),
    ('vigo photonics', 'Vigo Photonics'),                # drops trailing "SA"
    ('nextnano', 'nextnano'),   # "nextnano Lab" / "nextnano GmbH" -> "nextnano"
]

# Append more late patterns AFTER the above big batch (lower priority).
# These are short tokens that should only trigger if nothing earlier did.
# They use word-boundary regex to avoid matching inside larger words.
_LATE_ANCHORS_SRC: list = [
    # Bare-city LATE anchors removed — they wrongly turned "Sydor Technologies,
    # Rochester, NY" into "Rochester" and similar. The fallback shortener
    # produces "Sydor Technologies" instead.
    #
    # The `re:\buniversity,` -> 'University' catch-all was also removed: it
    # collapsed any affiliation containing the word "university," to the
    # useless bare label "University" (e.g. "…, Beijing Information Science
    # and Technology University, Beijing, China"). The fallback shortener
    # extracts the real institution name instead.

    # Research centers hosted inside a university: low priority so the parent
    # university wins when it's present in the string (e.g. "IQUIST, University
    # of Illinois at Urbana-Champaign" -> UIUC), but a standalone mention of the
    # center still resolves to its acronym.
    ('illinois quantum information science and technology', 'IQUIST'),
    ('joint center for quantum information and computer science', 'QuICS'),

    # Universities whose name, with the designator dropped, is no name at all
    # (a country, an adjective, a subject). Each gets its usual acronym, or
    # keeps its designator. Late, so that a more specific anchor above still
    # wins for a string that names something else as well.
    ('china university of geosciences', 'CUG'),
    ('china university of mining', 'CUMT'),
    (['catholic university of korea', r're:catholic university \(korea'], 'CUK'),
    (r're:\bamerican university\b(?! (?:of|in)\b)', 'American Univ'),
    (['state university of new york polytechnic', 'suny poly'], 'SUNY Poly'),
    ('state university of new york', 'SUNY'),
    ('institut university de france', 'IUF'),
    ('princess margaret cancer', 'Princess Margaret Cancer Centre'),   # known by its own name
    ('university health network', 'UHN'),
    (['hospitalier university vaudois', 'hospitalier universitaire vaudois'], 'CHUV'),
    (r're:\bcrchum\b', 'CRCHUM'),
    ("hospitalier de l'university de montreal", 'CHUM'),
    ('klinikum der university munchen', 'LMU Klinikum'),
    ('ospedaliera university careggi', 'AOU Careggi'),
    ('institut fur lasertechnologien in der medizin', 'ILM Ulm'),
    ('pontifical catholic university of chile', 'Católica de Chile'),
    (r're:university of ss\.? cyril and meth?odius', 'UCM Trnava'),   # vs Ss. Cyril and Methodius (Skopje)

    # One institution written two ways, or misspelt, in strings that no anchor
    # above matches. The fallback shortens from the raw text, so each spelling
    # would otherwise be a short name of its own.
    ('university of abeerden', 'Aberdeen'),
    ('shenzen university', 'Shenzhen'),
    ('technische university illmenau', 'TU Ilmenau'),
    (['elettra-sincrotrone', 'elettra sinchrotrone'], 'Elettra Sincrotrone Trieste'),
    ('fiona stanely hospital', 'Fiona Stanley Hospital'),
    (['macronicx', 'macronix'], 'Macronix'),
    ('niccolo cusano', 'Niccolò Cusano'),
    (['quantum valley ideas lab', 'quantum vally ideas lab'], 'Quantum Valley Ideas Lab'),
    (r're:\brise[ -]research institutes? of sweden', 'RISE'),
    ('walter schottky institut', 'Walter Schottky Institute'),
    (r're:\b(?:ams|asm)[ -]osram', 'ams-OSRAM'),
    ('nstitut de recherche interdisciplinaire de grenoble', 'CEA-IRIG'),
    ('interuniversity microelectronics cent', 'imec'),
    ('la luce crystallina', 'La Luce Cristallina'),
    (r're:\bempa\b', 'Empa'),
    ('femto-st', 'FEMTO-ST'),
    (r're:\bnanoplus\b', 'nanoplus'),
    (r're:\bsk hynix\b', 'SK hynix'),

    # Institutions written after one of their own units, in a form the
    # fallback reads as a city or a second unit.
    (r're:graduate (?:center|ctr\.?),\s*cuny\b', 'CUNY'),
    (r're:\binstitute of science,? tokyo\b', 'Tokyo Tech'),

    # ---- Long names -------------------------------------------------------
    # Strings that reach the fallback and come out of it 40 or more characters
    # long: an institute spelled out in full, a unit printed without its parent,
    # a job title printed in front of the employer. Each gets the acronym the
    # institution itself goes by, or the short name its parent already has.
    # They sit last, so every anchor above still wins.

    # A job title in front of the employer, with nothing to split on.
    ('teledyne vision solutions', 'Teledyne Vision Solutions'),
    ('engineers india', 'Engineers India'),      # the country is in its name
    ('zeiss microoptics', 'ZEISS Microoptics'),
    ("children's national", "Children's National"),
    ('trioptics', 'TRIOPTICS'),
    ('radiant opto-electronics', 'Radiant Opto-Electronics'),
    (r're:\bdelo\b', 'DELO'),
    ('element six', 'Element Six'),
    ('goertek optical technology', 'Goertek Optical Technology'),
    ('cadence design systems', 'Cadence'),
    ('magic leap', 'Magic Leap'),
    ('gdnano', 'GDNANO'),
    (r're:research consultant\b|^consultant for\b', 'Consultant'),
    (r're:, exponent\b', 'Exponent'),

    # China.
    ('optoelectronic devices and systems of ministry of education and guangdong', 'Shenzhen'),
    ('wide bandgap semiconductor devices and integrated technology', 'Xidian'),
    (['fiber optic sensing technology and networks',
      'wuhan university of technology'], 'Wuhan Tech'),
    ('precision space-time information sensing', 'Tsinghua'),
    ('solid-state microwave devices and circuits', 'NEDI Nanjing'),
    ('science and technology on vacuum electronics, school of', 'UESTC'),
    ('national information optoelectronics innovation center', 'NOEIC'),
    ('china information and communication technologies group', 'CICT'),
    ('beijing academy of quantum information science', 'BAQIS'),
    ('suzhou institute of nano-tech and nano-bionics', 'SINANO'),
    ('suzhou institute of biomedical engineering and technology', 'SIBET'),
    (r're:shenzhen institutes? of advanced technology', 'SIAT'),
    ('southern marine science and engineering guangdong lab', 'Southern Marine Lab'),
    (['quantum science center of guangdong', 'quantum science center of greater bay area'],
     'Quantum Science Center GBA'),
    ('beijing information science and technology university', 'BISTU'),
    ('13th research institute of china electronics technology group', 'CETC 13'),
    ('wuhan institute of physics and mathematics', 'WIPM'),
    ('wuhan national lab', 'WNLO'),
    ('national center for nanoscience and technology', 'NCNST'),
    (r're:yangtze optical fib(?:re|er) and cable', 'YOFC'),
    ('northwest institute of nuclear technology', 'NINT'),
    ('guangdong institute of intelligence science and technology', 'GDIIST'),
    ('tsinghua shenzhen international graduate school', 'Tsinghua'),
    ('research center of opto-electronic sensing', 'Tsinghua'),
    ('college of integrated circuits and optoelectronic chips', 'Shenzhen Tech'),
    ('pla general hospital', 'PLA General Hospital'),
    ('peking union medical college hospital', 'PUMCH'),
    ('peking union medical college', 'PUMC'),
    ('cerebro-cardiovascular health engineering', 'COCHE'),
    ('center for perceptual and interactive intelligence', 'CPII'),
    ('ai chip center for emerging smart systems', 'ACCESS'),
    ('frontiers science center for nano-optoelectronics', 'Peking'),
    ('state grid information & telecommunication', 'State Grid'),
    ('elctronic science and technology of china', 'UESTC'),
    (['photonic technology for integrated sensing and communication',
      'key lab. of information photonics technology'], 'Guangdong Tech'),
    ('britton chance center for biomedical photonics', 'Huazhong'),
    ('yangtze delta institute of optoelectronics', 'Peking Yangtze Delta'),
    ('institute of advanced science facilities', 'IASF Shenzhen'),
    ('shenzhen international quantum academy', 'SIQA'),
    ('shanghai institute of technical physics', 'SITP'),
    ('chinese unviersity of hong kong', 'CUHK'),
    ("people's hospital, tongji university", 'Tongji'),
    ('university of shanghai for science and technology', 'USST'),
    # Taiwan.
    ('taiwan instrument research institute', 'TIRI'),
    ('taiwan semiconductor manufacturing', 'TSMC'),
    ('center for emergent functional matter science', 'NYCU'),
    ('taiwan consortium of emergent crystalline materials', 'TCECM'),
    ('national synchrotron radiation research center', 'NSRRC'),
    ('academia sinica', 'Academia Sinica'),
    ('industrial technology research institute', 'ITRI'),
    (r're:graduate inst(?:itute)? of photonics and optoelectronics', 'NTU Taiwan'),

    # Japan and Korea.
    (r're:national institut?e for materials science', 'NIMS'),
    ('national institute of advanced industria', 'AIST Japan'),
    ('national institute of information and co', 'NICT'),
    ('national institutes for quantum science and technology', 'QST'),
    ('japan synchrotron radiation research institute', 'JASRI'),
    ('japan agency for marine-earth science and technology', 'JAMSTEC'),
    ('high energy accelerator research organization', 'KEK'),
    ('national astronomical observatory of japan', 'NAOJ'),
    ('japan society for the promotion of science', 'JSPS'),
    ('graduate school for the creation of new photonics industries', 'GPI Hamamatsu'),
    ('research center for development of far-infrared region', 'Fukui'),
    ('advanced institute for materials research', 'Tohoku'),
    ('electronic navigation research institute', 'ENRI'),
    ('korea research institute of chemical technology', 'KRICT'),
    ('korea institute of ceramic engineering and technology', 'KICET'),
    ('korea electrotechnology research institute', 'KERI'),
    ('korea institute of industrial technology', 'KITECH'),
    (r're:korea institute of machinery (?:&|and) materials', 'KIMM'),
    ('lg electronics', 'LG Electronics'),
    ('korea photonics technology institute', 'KOPTI'),
    ('korea atomic energy research institute', 'KAERI'),
    ('korea electronics technology institute', 'KETI'),
    ('korea institute of energy technology', 'KENTECH'),
    (r're:ulsan national inst\S* of science', 'UNIST'),
    ('institute for basic science', 'IBS Korea'),
    ('nippon telegraph and telephone', 'NTT'),
    ('agency for defense development', 'ADD Korea'),

    # Singapore and India.
    (['institute of materials research and engineering',
      'institute of material research and engineering',
      'singapore institute of manufacturing technology', r're:\bastar\b'], 'A*STAR'),
    ('national semiconductor translation and innovation center', 'NSTIC'),
    (r're:^school of electrical and electronic engineering \(singapore\)', 'NTU Singapore'),
    ('jawaharlal institute of postgraduate medical education', 'JIPMER'),
    ('jawaharlal nehru center for advanced scientific research', 'JNCASR'),
    ('indian association for the cultivation of science', 'IACS'),
    ('indian institute of space science and technology', 'IIST'),
    ('national institute of technology tiruchirappalli', 'NIT Tiruchirappalli'),
    ('raja ramanna center for advanced technology', 'RRCAT'),
    ('central scientific instruments organisation', 'CSIR CSIO'),
    ('central electronics engineering research institute', 'CSIR CEERI'),
    ('central glass & ceramic research institute', 'CSIR CGCRI'),
    (r're:council (?:of|for) scientific (?:&|and) industrial research', 'CSIR'),
    ('birla institute of technology and science', 'BITS Pilani'),
    ('thapar institute of engineering', 'Thapar'),
    ('international institute of information technology, bhubaneswar', 'IIIT Bhubaneswar'),
    (r're:^institute of nano science and technology \(india\)', 'INST Mohali'),
    ('defence institute of advanced technology', 'DIAT'),
    ('central institute of fisheries technology', 'CIFT'),
    (r're:\bcense\b', 'CeNSE'),
    ('singapore eye research institute', 'SERI'),
    ('institute of liver and biliary sciences', 'ILBS'),
    ('koneru lakshmaiah', 'Koneru Lakshmaiah'),

    # Germany, Austria, Switzerland.
    ('max-planck-institut fur mikrostrukturphysik', 'MPI Microstructure'),
    ('max-planck-institut for quantum optics', 'MPQ'),
    ('mpi for multidisciplinary sciences', 'MPI Multidisc Sci'),
    ('max-planck-', 'Max Planck'),
    ('leibniz-institut fur polymerforschung', 'IPF Dresden'),
    ('leibniz-institut fur innovative mikroelektronik', 'IHP'),
    ('leibniz-institut fur neurobiologie', 'LIN Magdeburg'),
    (['leibniz institute of vegetable and ornamental crops', 'gemuse- und zierpflanzenbau'], 'IGZ'),
    ('leibniz institut fur astrophysik potsdam', 'AIP Potsdam'),
    ('leibniz-zentrum fur photonik in der infektionsforschung', 'LPI Jena'),
    ('halbleiteroptik und funktionelle grenzflachen', 'Stuttgart'),
    ('deutsches institut fur ernahrungsforschung', 'DIfE'),
    ('bundesanstalt fur materialforschung', 'BAM'),
    ('deutsches zentrum fur herz-kreislauf-forschung', 'DZHK'),
    (r're:nationales centrum fur tumorerkrankungen dresden|'
     r'national center for tumor diseases.{0,8}dresden', 'NCT Dresden'),
    ('hertie-institut fur klinische hirnforschung', 'Hertie Institute'),
    ('kekule-institut', 'Bonn'),
    ('heinz nixdorf lehrstuhl', 'TU Munich'),
    ('niedersachsisches zentrum fur biomedizintechnik', 'NIFE'),
    (r're:sicherheits.?integrierte|safety-integrated and infection-reactive', 'SIIRI'),
    ('zentrum fur mechatronik und automatisierungstechnik', 'ZeMA'),
    ('zentrum fur medizinische physik und biomedizinische technik', 'MedUni Wien'),
    ('institut fur neurowissenschaften und medizin', 'FZJ'),
    ('institut fur theorie der statistischen physik', 'RWTH Aachen'),
    ('institut fur produktentwicklung und geratebau', 'Leibniz Hannover'),
    (['georg-simon-ohm', 'georg simon ohm'], 'TH Nürnberg'),
    (r're:^ostfalia\b', 'Ostfalia'),
    ('hochschule fur angewandte wissenschaften munchen', 'Hochschule München'),
    ('zurcher hochschule fur angewandte wissenschaften', 'ZHAW'),
    ('haute ecole specialisee de suisse occidentale', 'HES-SO'),
    ('ostbayerische technische hochschule regensburg', 'OTH Regensburg'),
    ('hochschule aalen', 'Aalen'),
    (['uas zwickau', 'an der whz', 'westsachsische hochschule zwickau'], 'WH Zwickau'),
    ('zentrum fur optische quantentechnologien', 'Hamburg'),
    ('munich center for quantum science and technology', 'MCQST'),
    ('stuttgart research center of photonic engineering', 'Stuttgart'),
    ('european neuroscience institute gottingen', 'ENI Göttingen'),
    ('frankfurt institute for advanced studies', 'FIAS'),
    ('european institute for molecular imaging', 'EIMI Münster'),
    (['cis forschungsinstitut', 'cis research institute'], 'CiS Forschungsinstitut'),
    (['freiburger materialforschungszentrum', 'microsystems engineering - imtek',
      'livmats'], 'Freiburg'),
    ('institute of solid state theory and optics', 'Jena'),
    (', universitatsklinikum jena', 'Jena'),
    ('hamburg-eppendorf', 'UKE'),
    ('austria technologie & systemtechnik', 'AT&S'),
    ('research center for non destructive testing', 'RECENDT'),
    ('institute for quantum optics and quantum information', 'IQOQI'),
    ('european institute for biomedical imaging research', 'EIBIR'),
    ('institute of tissue medicine and pathology', 'Bern'),
    (['center for free-electron laser science', 'center for free electron laser science'], 'CFEL'),
    ('european molecular biology lab', 'EMBL'),
    ('institute for photonic quantum systems', 'Paderborn'),
    ('laboratory for emerging nanometrology', 'TU Braunschweig'),

    # France.
    (r"re:physico-chimie pour l'environn?e?ment et les materiaux", 'IPREM'),
    ("ecole nationale superieure d'ingenieurs de caen", 'ENSICAEN'),
    ('institut franche-comte electronique', 'FEMTO-ST'),
    ('biomecanique et mecanique des chocs', 'LBMC Lyon'),
    (r're:complexe de recherche interprof+essionnel en aerothermochimie', 'CORIA'),
    ('institut materiaux microelectronique nanosciences de provence', 'IM2NP'),
    ('quinze-vingts', 'Quinze-Vingts'),
    ("fonctions optiques pour les technologies de l'information", 'FOTON'),
    ('chimie physique electronique de lyon', 'CPE Lyon'),
    ("institut de chimie moleculaire et des materiaux d'orsay", 'ICMMO'),
    ('institut de chimie de la matiere condensee de bordeaux', 'ICMCB'),
    (['institut franco-allemand de recherches de saint-louis',
      'french-german research institute of saint-louis'], 'ISL'),
    ('etudes et de recherches lasers et applications', 'CERLA'),
    ('photonique electronique et ingenierie quantiques', 'CEA-IRIG'),
    ('physique des interfaces et des couches minces', 'LPICM'),
    ("institut superieur de l'aeronautique et de l'espace", 'ISAE-SUPAERO'),
    ('interdisciplinaire de nanoscience de marseille', 'CINaM'),
    ('saints-peres paris institute', 'SPPIN'),
    ('institut national des sciences appliquees de lyon', 'INSA Lyon'),
    ('institut national des sciences appliquees et de technologie', 'INSAT'),
    ('cristallographie et sciences des materiaux', 'CRISMAT'),
    ('hef groupe', 'HEF Groupe'),
    ("traitement et communication de l'information", 'Télécom Paris'),
    ('physique des 2 infinis irene joliot-curie', 'IJCLab'),
    ('institut de physique des 2 infinis de lyon', 'IP2I Lyon'),
    ("institut photovoltaique d'ile de france", 'IPVF'),
    (['centre des nanosciences et des nanotechnologies',
      'centre de nanosciences et de nanotechnol'], 'C2N Paris-Saclay'),
    ('pneumatiques michelin', 'Michelin'),
    (['french national center for scientific research',
      'center national de la recherche scientifique'], 'CNRS'),
    ('institut de sciences des materiaux de mulhouse', 'IS2M'),
    ('recherche en cancerologie de marseille', 'CRCM'),
    ('ecole nationale superieure de chimie de paris', 'Chimie ParisTech'),
    ('therapeutic applications of ultrasound', 'LabTAU'),
    ('institut de recherche mathematique de rennes', 'IRMAR'),
    ('technologies de la microelectronique', 'LTM Grenoble'),
    ('optique et micro-nanoelectronique des alpes', 'CROMA'),
    ('institut national polytechnique de toulouse', 'Toulouse INP'),
    ('institut de recherche pour le developpement', 'IRD'),
    ('utilisation des lasers intenses', 'LULI'),
    ('institut de recherche sur les ceramiques', 'IRCER'),
    ('integration du materiau au systeme', 'IMS Bordeaux'),
    ("ecole nationale d'ingenieurs de carthage", 'ENICarthage'),
    ('institut des nanotechnologies de lyon', 'INL Lyon'),
    ("institut d'electronique et des systemes", 'IES Montpellier'),
    ('onera - the french aerospace lab', 'ONERA'),

    # Italy.
    ('institute for photonics and nanotechnologies', 'CNR-IFN'),
    ('istituto di fisica applicata', 'CNR-IFAC'),
    ('national institute of optics/national research council', 'CNR-INO'),
    (['cnr nanotec', 'cnr-nanotec'], 'CNR-NANOTEC'),
    (['national research council of italy', 'italian national research council',
      "ingegneria dell'informazione e delle telecomunicazioni",
      'scienze applicate e sistemi intelligenti',
      'istituto per la microelettronica e microsistemi',
      'istituto di genetica e biofisica',
      "rilevamento elettromagnetico dell'ambiente",
      "materiali per l'elettronica ed il magnetismo",
      'istituto di scienze e tecnologie chimiche',
      'sintesi organica e la fotoreattivita',
      'protezione sostenibile delle piante',
      'chimica dei composti organometallici',
      'istituto di biologia e biotecnologia agraria',
      'istituto di biochimica e biologia cellulare'], 'CNR Italy'),
    ('istituto nazionale di fisica nucleare', 'INFN'),
    ('istituto nazionale di ricerca metrologica', 'INRiM'),
    ('consiglio per la ricerca in agricoltura', 'CREA'),
    ('trento institute for fundamental physics', 'TIFPA'),
    ('abdus salam international center for theoretical physics', 'ICTP'),
    ('mario negri', 'Mario Negri'),
    ('europeo di spettroscopie non-lineari', 'LENS'),
    ('neuroscience institute cavalieri ottolenghi', 'NICO'),
    ('polo solare organico', 'CHOSE'),
    (r're:istituto nazi(?:on|no)ale dei tumori', 'INT Milan'),
    (r're:^inaf\b', 'INAF'),
    ('istituto italiano di tecnologia', 'IIT Italy'),
    ('degli studi di padova', 'Padua'),

    # Spain, Portugal, Latin America.
    ('fisica e ingenieria del centro de la provincia de buenos aires', 'CIFICEN'),
    ('nacional del centro de la provincia de buenos aires', 'UNICEN'),
    ('investigaciones cientificas de la provincia de buenos aires', 'CIC Buenos Aires'),
    ('cientificas y tecnicas para la defensa', 'CITEDEF'),
    ('consejo nacional de investigaciones cientificas y tecnicas', 'CONICET'),
    ('investigacion veterinaria de tandil', 'CIVETAN'),
    ('quimica fisica de los materiales', 'INQUIMAE'),
    ('fisica aplicada a las ciencias y las tecnologias', 'Alicante'),
    ('fotonica aplicada a biologia celular', 'INFABiC'),
    ('educacion superior de ensenada', 'CICESE'),
    ('medical sciences and nutrition salvador zubiran', 'INCMNSZ'),
    ('investigacion en tecnoloxias da informacion', 'CiTIUS'),
    ('fisica interdisciplinar y sistemas complejos', 'IFISC'),
    ('sistemas optoelectronicos y microtecnologia', 'Politecnica de Madrid'),
    ('jimenez diaz', 'Fundación Jiménez Díaz'),
    ('emipharma', 'Emipharma'),
    (r're:^(?:the )?barcelona institute of science and technology', 'BIST'),
    ('tecnologic de telecomunicacions de catalunya', 'CTTC'),
    ('instrumentacion para imagen molecular', 'i3M'),
    ('institut de ciencia de materials de barcelona', 'ICMAB-CSIC'),
    (['institute of microelectronics of barcelona',
      'instituto de microelectronica de barcelona'], 'IMB-CNM'),
    ('center superior de investigaciones cientificas', 'CSIC'),
    ('institut de recerca en energia de catalunya', 'IREC'),
    ('instituto de microelectronica de sevilla', 'IMSE-CNM'),
    ('tecnologia nanofotonica de valencia', 'Politecnica de Valencia'),
    ('cic biomagune', 'CIC biomaGUNE'),
    (r're:\bicn2\b', 'ICN2'),
    ('institute for systems and computer engineering, technology', 'INESC TEC'),
    ('instituto superior de engenharia de lisboa', 'ISEL'),
    ('desenvolvimento da tecnologia nuclear', 'CDTN'),
    ('pesquisas energeticas e nucleares', 'IPEN'),
    ('renato archer', 'CTI Renato Archer'),
    ('ifsc/usp', 'São Paulo'),
    ('estadual paulista', 'UNESP'),
    ('nanotechnology national lab. for agriculture', 'Embrapa'),
    (r're:embrapii cimatec|senai cimatec', 'CIMATEC'),
    ('ingenieria y desarrollo industrial', 'CIDESI'),
    ('center for research and advanced studies', 'CINVESTAV'),
    ('centro de investigaciones en optica', 'CIO Mexico'),

    # Central and Eastern Europe, Greece, Turkey, Israel.
    ('extreme light infrastructure nuclear physics', 'ELI-NP'),
    ('institutul national pentru fizica laserilor', 'INFLPR'),
    ('iuliu hatieganu', 'UMF Cluj'),
    ('of the romanian academy', 'Romanian Academy'),
    ('interdisciplinary research institute in bio-nano-sciences', 'Babes-Bolyai'),
    ('centre for quantum optical technologies', 'Warsaw'),
    (['wojskowa akademia techniczna', 'military university of technology'], 'MUT Warsaw'),
    ('institute of low temperature and structure research', 'Polish Academy'),
    ('nencki institute', 'Nencki Institute'),
    ('institute of plasma physics and laser microfusion', 'IPPLM'),
    ('poznan supercomputing and networking', 'PSNC'),
    (['national academy of sciences of ukraine', r're:\bnasu\b', 'nas of ukraine'], 'NAS Ukraine'),
    ([r're:\bof the (?:sb )?ras\b', 'institute of automation and electrometry',
      'sadovsky institute'], 'RAS'),
    ('skolkovo institute of science and technology', 'Skoltech'),
    (['institute of photonics and electronics of the',
      'institute of scientific instruments of the cas',
      'institute of macromolecular chemistry cas'], 'Czech Academy'),
    ('bulgarian academy of science', 'Bulgarian Academy'),
    ('john atanasoff center', 'JAC BNP'),
    (r're:wigner (?:research|rcp)', 'Wigner RCP'),
    ('nanoscience and nanotechnology - nanocenter', 'CENN Nanocenter'),
    ('biomedical research foundation of the academy of athens', 'BRFAA'),
    ('foundation for research and technology-hellas', 'FORTH'),
    (r're:^institute of nanoscience and nanotechnology(?:, national| \(greece\))', 'NCSR Demokritos'),
    ('center for interdisciplinary research and innovation', 'Aristotle'),
    ('izmir international biomedicine and genome institute', 'Dokuz Eylül'),
    (r're:^tubitak\b', 'TÜBİTAK'),
    ('volcani', 'Volcani Institute'),
    ('jerusalem college of technology', 'JCT Jerusalem'),
    ('israel institute for biological research', 'IIBR'),

    # The Low Countries, the British Isles.
    (r're:^sron\b', 'SRON'),
    ('advanced research center for nanolithography', 'ARCNL'),
    ('princess maxima', 'Princess Máxima Center'),
    ('labpon', 'LabPON'),
    (['european space research and technology', 'european space agency', r're:^esa/'], 'ESA'),
    ('zbc multicare', 'ZBC Multicare'),
    ('royal belgian institute for space aeronomy', 'BIRA-IASB'),
    ('luxembourg institute of science and technology', 'LIST'),
    ('walton institute', 'Walton Institute'),
    ('barts and the london school of medicine', 'Queen Mary'),
    ('london school of economics', 'LSE'),
    ('royal united hospitals bath', 'Royal United Hospitals Bath'),
    ('hospitals bristol & weston', 'UH Bristol & Weston'),
    ('compound semiconductor applications catapult', 'CSA Catapult'),
    ('science and technology facilities council', 'STFC'),
    ('centre for craniofacial & regenerative biology', 'King’s College London'),
    ('christie hospital', 'Christie Hospital'),
    ('defence science and technology lab', 'Dstl'),
    ('william harvey research institute', 'Queen Mary'),

    # North America.
    ('dell medical school', 'UT Austin'),
    (r're:, mayo clinic(?! (?:florida|arizona))', 'Mayo Clinic'),
    (['edwards lifesciences foundation cardiovascular',
      'center for functional onco-imaging', 'beckman laser institute'], 'UC Irvine'),
    ("children's healthcare of atlanta", "Children's Healthcare of Atlanta"),
    ('hofstra/northwell', 'Hofstra/Northwell'),
    ('assistant secretary of the army', 'US Army'),
    ('louis stokes cleveland', 'Cleveland VA'),
    ('army medical research institute of infectious diseases', 'USAMRIID'),
    ('army research institute of environmental medicine', 'USARIEM'),
    ('army engineer research and development', 'ERDC'),
    ('army space and missile defense command', 'US Army SMDC'),
    ('janelia', 'HHMI Janelia'),
    ('howard hughes medical institute', 'HHMI'),
    ('colorado clinical and translational sciences institute', 'Colorado'),
    ('national center for advancing translational sciences', 'NCATS'),
    ('national institutes of health', 'NIH'),
    (['massachusetts general hospital', 'massachuestts general hospital',
      'martinos center'], 'MGH'),
    (['massachusetts eye and ear', 'mass. eye and ear'], 'Mass Eye and Ear'),
    (['koch institute for integrative cancer research',
      r're:^institute for medical engineering & science \(united states\)'], 'MIT'),
    (r're:nathan s\.? kline institute', 'Nathan Kline Institute'),
    ('sanford burnham prebys', 'Sanford Burnham Prebys'),
    ('thomas jefferson national accelerator facility', 'Jefferson Lab'),
    ('national institute of standard and technology', 'NIST'),
    (r're:^national institute of science and technology(?: \(united states\)|, boulder|$)', 'NIST'),
    ('lawerence berkeley', 'LBNL'),
    (['usc - information sciences institute', r're:^information sciences institute',
      'keck school of medicine of usc'], 'USC'),
    ('ut southwestern', 'UT Southwestern'),
    ('salk institute', 'Salk Institute'),
    ('worcester polytechnic institute', 'WPI'),
    ('florida institute of technology', 'Florida Tech'),
    ('air force institute of technology', 'AFIT'),
    ('united states military academy', 'West Point'),
    ('oak ridge associated universities', 'ORAU'),
    ("children's hospital of philadelphia", 'CHOP'),
    ('lbi-51', 'LBI-51'),
    (r're:^army fuze', 'US Army'),
    (['national research council of canada', 'national research counsil canada'], 'NRC Canada'),
    ('national center for supercomputing applications', 'NCSA'),
    ('cleveland clinic', 'Cleveland Clinic'),
    ('icahn school of medicine', 'Icahn Mount Sinai'),
    ('new york eye and ear infirmary', 'NYEE Mount Sinai'),
    ('new mexico institute of mining and technology', 'New Mexico Tech'),
    ('college of ceramics at alfred', 'Alfred'),
    ('bakar computational health sciences institute', 'UCSF'),
    ('roswell park', 'Roswell Park'),
    ('wisconsin institutes for medical research', 'Wisconsin'),
    ('greenebaum', 'Greenebaum Cancer Center'),
    ('defense advanced research projects agency', 'DARPA'),
    ('advanced research projects agency-energy', 'ARPA-E'),
    ('naval research enterprise internship program', 'NREIP'),
    ('nrc postdoctoral', 'NRC Postdoc'),
    (r're:national academ(?:y|ies) of sciences?,? engineering', 'National Academies'),
    ('institute for ultrafast spectroscopy and lasers', 'CCNY'),
    ('advanced materials and liquid crystal institute', 'Kent State'),
    ('bu photonics center', 'BU'),
    ('brown theoretical physics center', 'Brown'),
    (r're:^university of st andrews\b', 'St Andrews'),
    (r're:^cedars-sinai', 'Cedars-Sinai'),
    ('rainbow babies', 'UH Cleveland'),
    ('international collaboration on repair discoveries', 'ICORD'),
    ('quantum and nanotechnologies research centre', 'NRC Canada'),
    ('perimeter institute', 'Perimeter Institute'),
    ('toronto general hospital', 'Toronto General Hospital'),
    ('vancouver coastal health research institute', 'VCHRI'),
    ('british columbia cancer', 'BC Cancer'),
    ("bc children's hospital", "BC Children's Hospital"),
    ('british columbia institute of technology', 'BCIT'),

    # Australia and elsewhere.
    ('harry perkins institute', 'Harry Perkins Institute'),
    ('florey institute', 'Florey Institute'),
    ('westmead institute', 'Westmead Institute'),
    ('south australian health and medical research institute', 'SAHMRI'),
    (['commonwealth scientific and industrial research organisation', r're:^csiro\b'], 'CSIRO'),
    ('quantum computation & communication technology', 'CQC2T'),
    ('center of excellence for nanoscale biophotonics', 'CNBP'),
    ('king abdulaziz city for science and technology', 'KACST'),
    ("king mongkut's institute of technology ladkrabang", 'KMITL'),
    ('institute for advanced studies in basic sciences', 'IASBS'),
    (r're:millen+ium institute for research in optics', 'MIRO'),
    ('sri lanka institute of information technology', 'SLIIT'),
    ('kuwait college of science and technology', 'KCST'),
    ('moroccan foundation for advanced science', 'MAScIR'),
]


def _expand_anchors(src: list) -> list[tuple[str, str]]:
    """Flatten the authored anchor source into the (needle, short) pairs the
    matcher consumes, preserving order exactly.

    Two authoring forms are accepted and may be freely mixed, both reading
    needle(s) first, short label last:
      - ('needle', 'Short')           a single anchor
      - (['n1', 'n2', ...], 'Short')  several needles that all map to one Short,
                                      expanded in place to
                                      ('n1','Short'), ('n2','Short'), ...
    The grouped form just removes the repetition of writing the same Short label
    on every line; because each group expands at its own position, the resulting
    ordered list is identical to writing the pairs out individually. Order is
    load-bearing (first match wins, specific-before-general), so this must never
    reorder entries.
    """
    out: list[tuple[str, str]] = []
    for entry in src:
        key, val = entry
        if isinstance(key, (list, tuple)) and not isinstance(key, str):
            # Grouped form: ([needles], Short)
            for needle in key:
                out.append((needle, val))
        else:
            # Plain form: (needle, Short)
            out.append((key, val))
    return out


ANCHORS: list[tuple[str, str]] = _expand_anchors(_ANCHORS_SRC)
LATE_ANCHORS: list[tuple[str, str]] = _expand_anchors(_LATE_ANCHORS_SRC)


# ---------------------------------------------------------------------------
# Algorithmic fallback for affiliations no anchor matched.
# ---------------------------------------------------------------------------

# Words that imply "this comma-segment is a department, not the institution".
DEPT_HINT_WORDS = re.compile(
    r'\b(department|dept|school|institute of|laboratory|lab\.?|laboratoire|'
    r'group|center|centre|faculty|college of|division|division of|'
    r'graduate school|state key|key lab|research center|research centre|'
    # Common misspellings of "department" and the Spanish/Portuguese forms,
    # so a leading "Departament of Physics, <University>" segment is stripped
    # as clutter rather than mistaken for the institution.
    r'deparment|departament|deptartment|departmento|departamento|departemento|'
    r'departamento de|departement|'
    # Misspellings of "institute of" (the correct form is already covered
    # above); catch the dropped/transposed-letter variants too.
    r'insitute of|intitute of|intsitute of|institue of|instutite of)\b',
    re.IGNORECASE,
)

# Words that imply "this comma-segment IS the institution" (so the trailing
# 'drop a city' heuristic must not discard it). Deliberately narrow: only the
# unambiguous top-level institution nouns, NOT department words like
# "institute of" (which DEPT_HINT_WORDS owns).
INSTITUTION_HINT_WORDS = re.compile(
    r'\b(university|univ|universit[eé]|universidad|universidade|universität|'
    r'universitat|università|universita|universiteit|universitet|'
    r'college|polytechnic|politecnico|institute of technology|'
    r'national lab|national laboratory)\b',
    re.IGNORECASE,
)

# The institution words as they were before the "Univ." abbreviation and the
# unaccented foreign forms joined them. A string that lists several
# affiliations is still read with these, so its short name stays the one it had.
_SPELLED_INSTITUTION_RE = re.compile(
    r'\b(university|universit[eé]|universidad|universität|università|'
    r'college|polytechnic|politecnico|institute of technology|'
    r'national lab|national laboratory)\b',
    re.IGNORECASE,
)

# The same, without "college": the words that make a comma-segment a university
# in its own right, used to pick the university over a unit listed before it.
_UNIVERSITY_SEGMENT_RE = re.compile(
    r'\b(university|univ|universit[eé]|universidad|universidade|universität|'
    r'universitat|università|universita|universiteit|universitet|'
    r'polytechnic|politecnico|institute of technology)\b',
    re.IGNORECASE,
)
# A segment that is a hospital, or a company (it ends in a legal designator),
# is an affiliation of its own, not a unit of the university named after it.
_OWN_BODY_RE = re.compile(
    r'\b(hospital|hôpital|hopital|hospitalier|\w*spital|klinikum|klinik|clinic|'
    r'infirmary|(?:medical|cancer|cardiac) (?:center|centre|ctr)|'
    r'[eé]cole|institut sup[eé]rieur)\b', re.IGNORECASE)
# "Name (Country), Name (Country)": several affiliations in one string. The
# parenthetical is a country, not an acronym like "(INA)".
_SEVERAL_AFFILIATIONS_RE = re.compile(r'\((?![A-Z0-9+&-]{2,10}\))[^()]*\)\s*,')

# Bare department-name segments that imply they're a department label,
# not the institution. Matched on the whole segment (case-insensitive).
DEPT_BARE_NAMES = {
    'physics', 'physics & astronomy', 'physics and astronomy', 'astronomy',
    'mathematics', 'maths', 'math', 'chemistry', 'biology', 'biophysics',
    'biochemistry', 'biotechnology', 'computer science', 'cs',
    'electrical engineering', 'electrical and computer engineering',
    'mechanical engineering', 'civil engineering', 'chemical engineering',
    'aerospace engineering', 'materials science', 'materials science and engineering',
    'optics', 'photonics', 'optical engineering',
    'ee', 'ece', 'eee', 'me', 'engineering', 'physics department',
    'ece department', 'ee department', 'physics dept',
    'applied physics', 'engineering physics',
    'physics, applied physics, & astronomy', 'physics, applied physics and astronomy',
    'research', 'r&d', 'research and development',
}

# Country/region tokens — comma-segments matching these are addresses, not institutions.
COUNTRY_TOKENS = {
    'United States', 'USA', 'U.S.A.', 'U.S.', 'United Kingdom', 'UK',
    'Germany', 'France', 'Italy', 'Spain', 'Portugal', 'Netherlands',
    'Belgium', 'Switzerland', 'Austria', 'Sweden', 'Norway', 'Denmark',
    'Finland', 'Iceland', 'Ireland', 'Poland', 'Czech Republic', 'Czechia',
    'Slovakia', 'Hungary', 'Romania', 'Bulgaria', 'Greece', 'Turkey',
    'Russian Federation', 'Russia', 'Ukraine', 'Belarus', 'Lithuania',
    'Latvia', 'Estonia', 'Slovenia', 'Croatia', 'Serbia',
    'China', 'Japan', 'Korea (the Republic of)', 'Korea',
    'Taiwan', 'Hong Kong', 'Macau', 'Singapore', 'Malaysia', 'Thailand',
    'Vietnam', 'Indonesia', 'Philippines', 'India', 'Pakistan', 'Bangladesh',
    'Sri Lanka', 'Australia', 'New Zealand', 'Canada', 'Mexico', 'Brazil',
    'Argentina', 'Chile', 'Colombia', 'Peru', 'Venezuela', 'Cuba',
    'Israel', 'Egypt', 'Morocco', 'Tunisia', 'Algeria', 'Saudi Arabia',
    'United Arab Emirates', 'UAE', 'Qatar', 'Kuwait', 'Lebanon', 'Iran',
    'Iraq', 'Jordan', 'Pakistan', 'South Africa', 'Kenya', 'Nigeria',
    'Ethiopia', 'Ghana',
}

US_STATE_TOKENS = {
    'AL', 'AK', 'AZ', 'AR', 'CA', 'CO', 'CT', 'DE', 'FL', 'GA', 'HI',
    'ID', 'IL', 'IN', 'IA', 'KS', 'KY', 'LA', 'ME', 'MD', 'MA', 'MI',
    'MN', 'MS', 'MO', 'MT', 'NE', 'NV', 'NH', 'NJ', 'NM', 'NY', 'NC',
    'ND', 'OH', 'OK', 'OR', 'PA', 'RI', 'SC', 'SD', 'TN', 'TX', 'UT',
    'VT', 'VA', 'WA', 'WV', 'WI', 'WY', 'DC',
}

_PLACE_WORDS_CACHE: set = set()


def _PLACE_WORDS() -> set:
    """Countries and US state codes, lowercased: what follows an institution's
    name as its address, and so is no campus of it."""
    if not _PLACE_WORDS_CACHE:
        _PLACE_WORDS_CACHE.update(t.lower() for t in COUNTRY_TOKENS | US_STATE_TOKENS)
    return _PLACE_WORDS_CACHE


# Tokens often appearing as the city-or-region piece in Chinese addresses.
COMMON_REGION_TOKENS = {
    'BEIJING', 'HuBei', 'HUBEI', 'GUANGDONG', 'Shaanxi', 'Hubei', 'Beijing',
    'Shandong', 'Jiangsu', 'Anhui', 'Zhejiang', 'Tianjin', 'Hong Kong',
    'NSW', 'Victoria', 'WA', 'SA', 'QLD', 'ACT',
    'Bayern', 'BW', 'Baden-Württemberg', 'Hessen',
    'Select Region', 'Please select region, state or province',
    'Île-de-France', 'Lombardia',
}


# University-designator words: the English word and "Univ"/"Univ." abbreviation
# the source uses heavily, plus the foreign stems (accented and accent-free).
# Ordered longest-first so the alternation prefers the full foreign stem before
# the bare "univ". The trailing dot is matched separately ("\.?") in the regex.
_UNIV_WORD = (r'(?:université|universität|università|universidade|universidad|'
              r'universiteit|universite|universitat|universita|university|univ)')
# Connective after a leading designator ("University OF X", "Univ. DE X").
# "zu"/"zur" (German "Universität zu Köln") and the elided French/Italian
# "d'"/"dell'" ("Univ. d'Angers", "Univ. degli Studi dell'Insubria"), which
# take no space before the name, are connectives too.
_UNIV_CONN = r'(?:of|de|del|della|di|din|do|da|der|des|du|zu|zur)'
_UNIV_TOKEN_RE = re.compile(
    r'(?i)^(?P<before>.*?)\s*\b' + _UNIV_WORD + r'\b\.?\s*'
    r"(?P<conn>(?:" + _UNIV_CONN + r")\.?\s+|d'\s*|dell'\s*)?(?P<after>.*)$")

# A unit named straight after its university, with no comma between them:
# "Univ. of <Place> College of Medicine", "University of <Place> Department of
# Physics". The university is the institution.
_UNIT_AFTER_UNIVERSITY_RE = re.compile(
    r'(?i)\s+(?:(?:college|school|department|dept\.?|faculty)\s+of\b.*'
    r'|medical\s+(?:school|center|centre|ctr\.?|campus)'
    r'|health(?:care|\s+care|\s+system|\s+sciences?(?:\s+(?:center|centre|ctr\.?))?)?'
    r'|hospitals?(?:\s+and\s+clinics)?)$')

# A company's regional arm: "<Company> Europe", "<Company> North America", and
# "<Company> <Country> GmbH" (the legal form shows it is a company, not a
# public body named after its country).
_REGION_TAIL_RE = re.compile(
    r'(?<!\bof)(?<!\bfor)(?<!\bde)\s+(?:(?:north|south|latin)\s+america|'
    r'americas?|europe|asia(?:[\s-]pacific)?|emea)$', re.IGNORECASE)


def _strip_region_tail(inst: str, company: bool) -> str:
    """`inst` without the region its company's arm is named for. `company`:
    a legal form was just stripped from it."""
    out = _REGION_TAIL_RE.sub('', inst)
    if out == inst and company:
        words = inst.split()
        for n in (3, 2, 1):
            if len(words) > n and ' '.join(words[-n:]) in COUNTRY_TOKENS \
                    and words[-n - 1].lower() not in ('of', 'for', 'de', 'in'):
                out = ' '.join(words[:-n])
                break
    return out.strip() or inst

# Misspellings of "University" (the list normalize() folds for the anchors),
# put right in the raw text so the fallback finds the word too.
_UNIVERSITY_TYPO_RE = re.compile(
    r'(?i)\b(?:univeristy|univerisity|univrsity|universty|universiy|'
    r'universityy|universitry|universitity|uniwersity|unversity)\b')

# A job title printed in front of the employer with nothing between them:
# "Chief Executive Officer <Company>", "Staff Application Engineer <Company>".
_TITLE_WORDS = frozenset((
    'chief senior sr junior staff principal executive vice global group '
    'technical technology strategy operating scientific application '
    'applications product marketing sales business development research '
    'and of').split())
_TITLE_ROLES = frozenset((
    'officer president engineer manager director founder co-founder '
    'cofounder scientist ceo cto coo cso cfo vp svp evp').split())
_TITLE_ACRONYMS = frozenset('ceo cto coo cso cfo vp svp evp'.split())


def _strip_job_title(raw: str) -> str:
    """`raw` without a job title that runs straight into the employer's name.
    The title is a run of title words ending in a role; one word is taken for
    a title only when it is an acronym ("CEO"), so that a name which merely
    begins with a role word ("President ...") is left alone."""
    tokens = raw.split()
    cut = 0
    for i, tok in enumerate(tokens):
        words = [w for w in re.split(r'[/&,|]', tok.lower().strip('.')) if w]
        if not words or not all(w in _TITLE_WORDS or w in _TITLE_ROLES for w in words):
            break
        if any(w in _TITLE_ROLES for w in words):
            # "<Title>, <Division>, ..." goes on to describe the job, not
            # the employer: a role followed by a comma ends no title.
            cut = 0 if tok.endswith(',') else i + 1
    if not cut or cut == len(tokens):
        return raw
    first = tokens[0].lower().strip('.,')
    if cut == 1 and first not in _TITLE_ACRONYMS:
        return raw
    rest = tokens[cut:]
    if rest[0].lower() in ('of', 'at', 'for', 'and', '&') or not rest[0][:1].isupper():
        return raw
    return ' '.join(rest)

# Subject words a university can be "of" in place of a place: "University of
# Science and Technology", "University of Applied Sciences <City>". Dropping
# the designator from such a name leaves no name at all ("Science and
# Technology"), so it is abbreviated instead (see _subject_university).
_SUBJECT_WORDS = {
    'science', 'sciences', 'technology', 'technologies', 'engineering',
    'applied', 'arts', 'chemistry', 'electronic', 'electronics', 'information',
    'mining', 'medicine', 'medical', 'education', 'economics',
}


def _subject_university(segment: str) -> tuple[str, str] | None:
    """For a university named after its subjects rather than a place, return
    (short, place):
        "University of Science and Technology"      -> ("UST", "")
        "Univ. of Applied Sciences <City>"          -> ("UAS", "<City>")
        "University of Technology"                  -> ("University of Technology", "")
    The short is the usual acronym, "U" plus the subjects' initials; with only
    one subject that would be two letters and mean nothing, so the name is kept
    whole. None for every other shape, including "<Name> University of ..."
    (the name before the designator is the short) and a subject run that
    continues into words this does not know ("... of Medicine and Pharmacy").
    """
    m = re.match(r'(?i)^(?:the\s+)?(?:university|univ\b\.?)\s+of\s+(?P<after>.+)$',
                 segment.strip())
    if not m:
        return None
    words = m.group('after').split()
    letters = []
    i = 0
    while i < len(words):
        w = words[i].strip(',').lower()
        if w in _SUBJECT_WORDS:
            letters.append(w[0].upper())
            i += 1
        elif (w in ('and', '&') and letters and i + 1 < len(words)
              and words[i + 1].strip(',').lower() in _SUBJECT_WORDS):
            i += 1
        else:
            break
    if not letters:
        return None
    place = ' '.join(words[i:]).strip(' ,')
    if re.match(r'(?i)(?:and|&|of|for)\b', place):
        return None
    if len(letters) == 1:
        return ('University of ' + ' '.join(words[:i]).strip(' ,'), place)
    return ('U' + ''.join(letters), place)

# Generic university qualifiers: when one of these is all that precedes the
# designator, the distinctive name is what FOLLOWS ("Technische University
# Berlin" -> "Berlin"), not the qualifier itself.
_GENERIC_QUALIFIER = {
    'technische', 'technical', 'technological', 'polytechnic', 'polytechnical',
    'politecnico', 'politecnica', 'pontificia', 'pontifical', 'pontificie',
}


def _strip_university_word(segment: str) -> str:
    """Reduce a university name to its distinctive place/proper-noun part.

    Splits on the university designator and keeps the recognizable name, per
    house style:
        "University of Michigan"              -> "Michigan"
        "Michigan State University"           -> "Michigan State"
        "Konkuk Univ."                        -> "Konkuk"
        "Univ. de Montpellier"                -> "Montpellier"
        "AGH Univ. of Science and Technology" -> "AGH"
        "Eulji University School of Medicine" -> "Eulji"
    Rule: text BEFORE the designator wins when present (it's the institution's
    name); otherwise the text AFTER it (the "University of X" shape). Guards
    "University College X", a distinct institution type, from being cut down.
    """
    s = re.sub(r'^the\s+', '', segment.strip(), flags=re.IGNORECASE)
    subject = _subject_university(s)
    if subject:
        short, place = subject
        if not place and short.isupper() and short != 'UST':
            # No city to tell it by, and no acronym in general use for the
            # bare name: keep the name whole.
            return re.sub(r'(?i)^(?:the\s+)?univ\w*\.?', 'University', s.strip())
        return ' '.join(x for x in subject if x)
    # German closed compounds ("Universitätsklinikum/Universitätsmedizin/
    # UniversitätsSpital Bonn") — the designator is glued to a noun, so the
    # word-boundary split below can't see it. Keep the distinctive name before
    # the compound if any ("Charité Universitätsmedizin Berlin" -> "Charité"),
    # else the city/name after it ("Universitätsklinikum Bonn" -> "Bonn").
    m = re.match(r'(?i)^(?P<before>.*?)\s*\buniversit[äa]ts\S*\s*(?P<after>.*)$', s)
    if m and (m.group('before').strip() or m.group('after').strip()):
        return (m.group('before').strip(' ,-') or m.group('after').strip())
    m = _UNIV_TOKEN_RE.match(s)
    if not m:
        return s
    before = m.group('before').strip(' ,-\u2013\u2014')
    after = m.group('after').strip()
    # Italian "Università degli Studi di X" and the "Studi di X" tail -> X.
    # "dell'" takes no space before the name ("degli Studi dell'Insubria").
    after = re.sub(r"(?i)^(?:degli\s+studi\s+|studi\s+)"
                   r"(?:(?:di|del|della)\s+|dell'\s*)",
                   '', after).strip()
    # A lowercase article left by "de la <Name>" ("Univ. de la <Name>"); a
    # capitalised one is part of the name ("Univ. de La Laguna") and stays.
    after = re.sub(r"^(?:la|le|les|los|las|el)\s+(?=[^\Wa-z_])", '', after)
    # "University College X" / "Univ. College X" — keep as-is (not "College X").
    if not before and re.match(r'college\b', after, re.IGNORECASE):
        return s
    if not before and m.group('conn'):
        place = _UNIT_AFTER_UNIVERSITY_RE.sub('', after)
        if place.strip():
            after = place.strip()
    # "before" is normally the institution's name ("Michigan State University" ->
    # "Michigan State"), EXCEPT when it's only a generic qualifier ("Technische"/
    # "Polytechnic"/"Pontificia ... University X"), where the distinctive part is
    # what follows.
    if before.lower() in {'technische', 'technical', 'technological'} and after:
        return 'TU ' + after          # standard short for technical universities
    if before.lower() in {'medizinische', 'medizinischen'} and after:
        # "Medizinische Univ. <City>[ - <Name>]": the medical universities'
        # own short form; the bare adjective would name none of them.
        return 'MedUni ' + re.split(r'\s+[-–—]\s+', after)[0]
    # "<...> Affiliated Hospital of <Name> Univ.": the name is what follows
    # "Hospital of".
    before = re.sub(r'(?i)^.*\bhospital\s+of\s+(?=\S)', '', before)
    if before and before.lower() not in _GENERIC_QUALIFIER:
        return before
    if after:
        return after
    return before or s


def _strip_parens(s: str) -> str:
    """Remove every parenthetical group, e.g. a "(United States)" /
    "(Korea, Republic of)" country tail or an embedded "(China)". Repeated so
    nested/adjacent groups all go. Keeps the short name free of parentheses."""
    prev = None
    while prev != s:
        prev = s
        s = re.sub(r'\s*\([^()]*\)', '', s).strip()
    return s


def _final_clean(s: str) -> str:
    """Final tidy of a short name: no parentheses, no commas, no periods —
    only internal hyphens and ampersands survive as punctuation."""
    s = _strip_parens(s)
    s = s.replace(',', ' ')
    s = s.replace('.', '')                    # "Co." -> "Co", "I.D." -> "ID"
    s = re.sub(r'\s+', ' ', s).strip()
    # Drop a leftover dangling connector at either edge ("Foo &" / "& Bar"),
    # e.g. a residue of a stripped legal tail — an internal "&" ("Texas A&M",
    # "Johnson & Johnson") is kept since strip() only trims the ends.
    s = re.sub(r'^(?:&|\+)\s+|\s+(?:&|\+)$', '', s)
    return s.strip(' -&+\u2013\u2014')


def _strip_legal_suffix(s: str) -> str:
    """Remove trailing corporate/legal-entity designators.

    Companies arrive as "Berxel Photonics Co., Ltd.", "Avo Photonics, Inc.",
    "Arktonics, LLC", "Advanced Fiber Resources Milan s.r.l." etc. The trailing
    designator (and any comma before it) is noise for a short name. Strip it
    repeatedly so "Co., Ltd." (two designators) fully collapses.
    """
    designators = (
        r'co\.,?\s*ltd\.?', r'co\.,?\s*limited', r'pvt\.?\s*ltd\.?',
        r'pte\.?,?\s*ltd\.?', r'pte\.?',
        r'ltd\.?', r'limited', r'llc', r'l\.l\.c\.', r'inc\.?',
        r'incorporated', r'corp\.?', r'corporation', r'gmbh',
        # German limited-partnership tails, incl. the "Co. KG"/"Co. KGaA"
        # compounds and the bare "KG"/"KGaA" forms (longest listed first).
        r'co\.,?\s*kgaa', r'co\.,?\s*kg', r'kgaa', r'kg',
        r'ag', r's\.r\.l\.?', r's\.a\.?', r'b\.v\.?',
        r'plc', r'pty\.?\s*ltd\.?',
        r'k\.?k\.?', r'oy', r'ab', r'a/s', r's\.p\.a\.?', r'spa', r'gbr',
        r'oyj', r'asa', r'nv', r'n\.v\.?', r'sas', r's\.a\.s\.?',
        r'co\.', r'company',
        # German registered association / Mexican civil association / Czech &
        # Polish Ltd / professional corp — trailing entity tags, not part of the
        # institution name.
        r'e\.?\s*v\.?', r'a\.?\s*c\.?', r'p\.?\s*c\.?',
        r's\.?\s*r\.?\s*o\.?', r'sp\.?\s*z\s*o\.?\s*o\.?', r's\.l\.?',
    )
    # Require a separator (comma, space, or start) before the designator so it
    # can't chew into a real word — e.g. "s.a." must not match the "sa" in
    # "Tulsa", and "ag" must be a standalone token, not the tail of a word.
    #
    # Between the separator and the designator, optionally consume an "&"/"and"/
    # "und"/"+" connector so a compound trailing tag like the German "GmbH & Co.
    # KG" fully collapses: one pass strips "& Co. KG" (connector + designator),
    # leaving "<Name> GmbH" for the next pass to strip — instead of stranding a
    # dangling "<Name> GmbH &". The connector is only consumed when a real
    # designator follows it, so an internal "&" in a name (e.g. "Johnson &
    # Johnson", "Texas A&M") is never touched.
    pat = re.compile(
        r'(?:^|(?<=[\s,]))[\s,]*(?:(?:&|\+|and|und)[\s,]*)?'
        r'(?:' + '|'.join(designators) + r')\s*$',
        re.IGNORECASE,
    )
    prev = None
    while prev != s:
        prev = s
        s = pat.sub('', s).strip()
    return s


_TRAILING_ACRONYM_RE = re.compile(
    r'^(?P<name>.+?)\s*\(\s*'
    r'(?P<acr>[A-Z][A-Za-z0-9]*[A-Z](?:-[A-Z0-9]+)?)'
    r'\s*\)\.?$'
)


def _trailing_acronym(raw: str) -> str | None:
    """If `raw` is a single clean 'Long Institution Name (ACRONYM)' string,
    return the ACRONYM; otherwise None.

    Fires only for the unambiguous whole-string shape, with guards so it can't
    mangle addresses or splice two organizations together:
      - the acronym is >=3 chars and mostly uppercase, and shorter than the
        name it abbreviates (rejects "(USA)"-style country tails and ordinary
        words);
      - the name part has no comma, no second '(' (a second parenthetical means
        the real unit lives elsewhere, e.g.
        "National Research Council of Italy (CNR) -The Institute…(ISOF)"), and
        no " - " clause splice joining two distinct bodies.
    Internal word hyphens ("Hamburg-Eppendorf", "Technology-Hellas") are fine.
    """
    s = (raw or '').strip()
    m = _TRAILING_ACRONYM_RE.match(s)
    if not m:
        return None
    acr = m.group('acr')
    name = m.group('name').strip()
    if len(acr) < 3:
        return None
    if sum(c.isupper() for c in acr) < 3:
        return None
    if len(acr) >= len(name):
        return None
    # A parenthetical country ("(USA)", "(UK)") is an address tail, not an
    # institution acronym — never treat it as the short label.
    if acr in COUNTRY_TOKENS or acr.upper() in {t.upper() for t in COUNTRY_TOKENS}:
        return None
    if ',' in name or '(' in name:
        return None
    # Reject a spaced-dash clause join (" - ", " – ") that splices two orgs;
    # tolerate tight intra-word hyphens like "Hamburg-Eppendorf".
    if re.search(r'\s[-\u2013\u2014]\s', name):
        return None
    return acr


def fallback_shorten(raw: str) -> str:
    """Algorithmic short name for affiliation strings no anchor matched.

    Strategy: split by commas, drop trailing country/state/zip/city pieces and
    leading department-like pieces, then take the first remaining segment as
    the institution.  Apply "University of X -> U X" if it fits.
    """
    # Self-declared acronym: when the WHOLE string is a single clean
    # "Long Institution Name (ACRONYM)" — e.g.
    # "Foundation for Research and Technology-Hellas (FORTH)",
    # "University Medical Center Hamburg-Eppendorf (UKE)" — the parenthetical
    # acronym is a far better short label than the long name the comma-based
    # logic below would otherwise return verbatim. This only runs after every
    # ANCHOR/LATE_ANCHOR/override has missed (canonicalize() calls
    # fallback_shorten last), so curated short names are never overridden.
    acr = _trailing_acronym(raw)
    if acr:
        return acr

    raw = _UNIVERSITY_TYPO_RE.sub('University', raw)
    raw = re.sub(r'(?i)\buniversity?of\b', 'University of', raw)
    raw = _strip_job_title(raw)
    # Remove any parenthetical (country tail like "(United States)" /
    # "(Korea, Republic of)", or an embedded "(China)") before anything else, so
    # no short name ever carries parentheses and a "(Country, qualifier)" tail
    # can't survive the comma-split below as a stray "Republic of)" fragment.
    several = bool(_SEVERAL_AFFILIATIONS_RE.search(raw))
    raw = _strip_parens(raw)
    legal = _strip_legal_suffix(raw) != raw
    raw = _strip_legal_suffix(raw)
    parts = [p.strip() for p in raw.split(',') if p.strip()]

    # Drop trailing region/country/state segments.
    def is_address_tail(p: str) -> bool:
        if p in COUNTRY_TOKENS:
            return True
        if p in US_STATE_TOKENS:
            return True
        if p in COMMON_REGION_TOKENS:
            return True
        # zip-code-like / postal-code-like
        if re.fullmatch(r'\d{4,6}', p):
            return True
        return False

    while parts and is_address_tail(parts[-1]):
        parts.pop()
    # Drop a trailing city segment if there's still a comma-chain (best-effort)
    # — but NOT if that trailing segment is itself clearly an institution.
    # Strings shaped like "Key Laboratory ..., Beijing ... University" leave
    # [Lab, University] after the tail strip; blindly popping the last segment
    # would discard the actual university and leave the lab behind.
    city = ''
    hint = _SPELLED_INSTITUTION_RE if several else INSTITUTION_HINT_WORDS
    # A hospital in last place is the institution, not the city it is in.
    if (len(parts) >= 2 and not hint.search(parts[-1])
            and not (not several and _OWN_BODY_RE.search(parts[-1]))):
        city = parts.pop()

    # Drop leading department-like segments. "<Name> Institute of Technology"
    # is an institution, though it contains "institute of", unless a
    # university is named after it (then it is that university's institute).
    while len(parts) > 1 and (
        DEPT_HINT_WORDS.search(parts[0])
        or parts[0].lower().strip().rstrip('.') in DEPT_BARE_NAMES
    ) and not (re.search(r'(?i)\binstitute of technology\b', parts[0])
               and not any(re.search(r'(?i)\buniv', later) for later in parts[1:])):
        parts.pop(0)

    if not parts:
        return raw.split(',')[0].strip()

    # A unit the department words above do not know ("Institut für <Fach>",
    # "<Group name>", a person's name) listed before its university: the
    # university is the institution. Not when the string holds several
    # affiliations, where the first one listed stands, nor when the first
    # segment is a body of its own (a hospital, a company).
    if (len(parts) > 1 and not several
            and not _UNIVERSITY_SEGMENT_RE.search(parts[0])
            and not _OWN_BODY_RE.search(parts[0])
            and _strip_legal_suffix(parts[0]) == parts[0]):
        for later in parts[1:]:
            if _UNIVERSITY_SEGMENT_RE.search(later) and not _OWN_BODY_RE.search(later):
                parts = [later]
                break

    inst = parts[0]
    # Re-strip a legal/corporate designator that was sitting on the chosen
    # segment rather than at the very end of the raw string. The up-front
    # _strip_legal_suffix only catches designators at the string's end; for
    # "HyperLight Corp., Cambridge, MA, USA" the "Corp." is mid-string and
    # survives until now (it's the tail of parts[0]). Strip it here so
    # "HyperLight Corp." -> "HyperLight", "Metalenz Inc" -> "Metalenz", etc.
    bare = _strip_legal_suffix(inst)
    inst = _strip_region_tail(bare, company=legal or bare != inst)
    # A university named after its subjects, with its city in the next segment
    # ("Univ. of <Subject> and <Subject>, <City>"): the city tells such
    # universities apart, so it joins the acronym.
    subject = _subject_university(inst)
    if subject and not subject[1] and city and not several and len(subject[0]) <= 6:
        inst = subject[0] + ' ' + city
    # The same for the national institutes of technology, each of which is
    # known by the campus that follows the comma.
    if inst.lower() == 'national institute of technology' and not several:
        campus = parts[1] if len(parts) > 1 else city
        if campus:
            return _final_clean('NIT ' + campus)
    # Reduce a university designator to its place/proper-noun ("University of
    # Michigan" -> "Michigan", "Konkuk Univ." -> "Konkuk") and strip any
    # remaining stray punctuation.
    inst = _strip_university_word(inst)
    return _final_clean(inst)


# ---------------------------------------------------------------------------
# Raw-key overrides — last resort for cases where the algorithm gets it wrong.
# Empty by default; populate during reconciliation against the existing map.
# ---------------------------------------------------------------------------

RAW_OVERRIDES: dict[str, str] = {
    # Truncated source (no trailing comma, so the 'chin,' anchor misses).
    'University of Science and Technology of Chin': 'USTC',
    # Typo'd standalone string that the 'university of rochester' anchor misses
    # because the misspelling ("Unviersity") breaks the substring match.
    'Unviersity of Rochester': 'Rochester',
    # CNR (Italy's Consiglio Nazionale delle Ricerche) short names arrive with
    # inconsistent hyphenization: some institutes use a spaced hyphen
    # ("CNR - IFN") and others a tight hyphen ("CNR-INO", "CNR-NANO"). Normalize
    # everything to the tight-hyphen scheme, and fold the bare-council labels
    # into "CNR Italy" to match the spelled-out anchor.
    'CNR': 'CNR Italy',
    'CNR - IFN': 'CNR-IFN',
    'CNR - ITAE': 'CNR-ITAE',
    # Bare institutional acronyms that arrive with no surrounding context for
    # any ANCHOR to match. Each is pinned to the same canonical short the
    # longer spelled-out forms resolve to elsewhere, so a single institution
    # renders the same short name regardless of which source string carried it.
    'TUW': 'TU Vienna',
    'INO': 'CNR-INO',
    'C2N': 'C2N Paris-Saclay',
    # Some source forms attach the parent CNRS organisation rather than the
    # specific lab — "CNRS - Université Montpellier" is really the IES
    # (Institut d'Électronique et des Systèmes) Montpellier lab. The bare
    # "CNRS" anchor would otherwise short this to the generic council label;
    # pin it to the specific lab.
    'CNRS - Université Montpellier': 'IES Montpellier',
    # Bare, location-less "Institute of Physics" — in this dataset it is the
    # alt-name of "Institute of Physics, Beijing, ..." (the CAS Institute of
    # Physics, co-affiliated with UCAS on the same talk), not a department of
    # some named university. Exact-match override so it pins ONLY this string
    # and can never grab "Institute of Physics, <University>" forms.
    'Institute of Physics': 'CAS IOP Beijing',
    # The Quantum Science Center is a DOE center headquartered at and led by
    # Oak Ridge National Laboratory, so it canonicalizes to "Oak Ridge" like the
    # spelled-out variants do. Most QSC strings already resolve to Oak Ridge via
    # the Oak Ridge anchor; these two carry no "Oak Ridge National Laboratory"
    # text (so the anchor misses) and would otherwise surface the bare "QSC"
    # acronym or the full string. Pin them to Oak Ridge for consistency.
    'Quantum Science Center (QSC)': 'Oak Ridge',
    'Quantum Science Center (QSC), Oak Ridge, TN, United States': 'Oak Ridge',
}


# ---------------------------------------------------------------------------
# Main canonicalization
# ---------------------------------------------------------------------------

# Curated labels kept verbatim by _polish — the bare place name would be
# ambiguous, so the disambiguating "U " prefix is deliberately preserved.
_POLISH_KEEP = {'U Miami', 'Korea Univ', 'American Univ'}


# Misspellings of common words, put right in the short name itself. normalize()
# folds the same ones for matching, but a short the fallback takes from the raw
# text would otherwise keep the misspelling and stand apart from the correctly
# spelt name of the same institution.
_SHORT_SPELLING = [
    (re.compile(r'\b(?:Institue|Institite|Insitute|Insttute|Intitute)\b'), 'Institute'),
    (re.compile(r'\bMassachus+et+s\b'), 'Massachusetts'),
]


def _polish(short: str) -> str:
    """Enforce house style on a final short label, whatever produced it (anchor,
    override, or fallback). General pass, not a per-string fix:
      - no parentheses ("Konkuk Univ. (Korea" / "X (Country)" never survive);
      - drop the university designator to a place name ("Ain Shams University" ->
        "Ain Shams", "University of Huddersfield" -> "Huddersfield");
      - drop a lone "U " / " U" affix in favor of the place ("U Chicago" ->
        "Chicago", "American U" -> "American"); acronym prefixes like "UC", "UT",
        "TU", "UMass" (no following space) are untouched;
      - strip stray commas/abbreviation dots (hyphens and '&' are kept).
    Idempotent: labels already in good form pass through unchanged."""
    if short.strip() in _POLISH_KEEP:
        return short.strip()
    s = _strip_parens(short)
    # Drop a leading "<Label>:" prefix ("Institute: Amsterdam Medical Center" ->
    # "Amsterdam Medical Center") and a leading lowercase article.
    s = re.sub(r'^[A-Za-z][\w.&-]*:\s+', '', s)
    s = re.sub(r'(?i)^the\s+', '', s)
    s = _strip_university_word(s)
    # Drop any remaining standalone "Univ"/"Univ." abbreviation token (a mid-name
    # one the leading/trailing rules don't reach, e.g. "Azienda Ospedaliera Univ.
    # Careggi"). Only the abbreviation — the full word "University" is left for
    # the College guard above to protect.
    s = re.sub(r'\bUniv\.?\b', '', s, flags=re.IGNORECASE)
    s = _strip_legal_suffix(s)         # "Aloe Semiconductor Inc." -> "Aloe Semiconductor"
    # A standalone "U" token is the "University" abbreviation ("U Chicago",
    # "Leibniz U Hannover", "American U") — drop it for the place name. Multi-
    # letter acronyms ("UC", "NYU", "VU") have no word boundary and are untouched.
    s = re.sub(r'\bU\b', '', s)
    # Expand the "Nat"/"Natl" abbreviation that some short forms carry
    # ("Seoul Nat" -> "Seoul National", "Hefei Natl Lab" -> "Hefei National Lab").
    s = re.sub(r'(?i)\bnatl?\b', 'National', s)
    for pattern, word in _SHORT_SPELLING:
        s = pattern.sub(word, s)
    out = _final_clean(s)
    # Never collapse to nothing: a degenerate input that is only a legal tag
    # ("A.C.") keeps its parenthesis-free, comma-free original rather than ''.
    return out or _final_clean(_strip_parens(short)) or short.strip()


# A fallback name at least this long gives way to the acronym that the string
# itself declares for it.
_LONG_NAME = 30
_DECLARED_ACRONYM_RE = re.compile(
    r'\(\s*([A-Z][A-Za-z0-9&+]*[A-Z0-9](?:-[A-Za-z0-9]+)*)\s*\)')


def _letters(s: str) -> str:
    return re.sub(r'[^a-z0-9]', '', _strip_accents(s).lower())


def _declared_acronym(raw: str, short: str) -> str | None:
    """The acronym `raw` gives in parentheses to the very name that became
    `short`: "<Long Name> (<ACR>) (<Country>)", "<Long Name> (<ACR>), <City>",
    "<Long (<ACR>) Name>". None when the comma-segment holding the parenthesis
    is not that name (the acronym is some other body's), or holds two."""
    want = _letters(short)
    countries = {t.upper() for t in COUNTRY_TOKENS}
    for m in _DECLARED_ACRONYM_RE.finditer(raw):
        acr = m.group(1)
        if (len(acr) < 3 or sum(c.isupper() for c in acr) < 3
                or acr.upper() in countries):
            continue
        start = raw.rfind(',', 0, m.start()) + 1
        end = raw.find(',', m.end())
        segment = raw[start:end if end != -1 else len(raw)]
        named = [a for a in _DECLARED_ACRONYM_RE.findall(segment)
                 if a.upper() not in countries]
        if len(named) != 1:
            continue
        if _letters(_polish(_strip_parens(segment))) == want:
            return acr
    return None


def canonicalize(raw: str) -> str:
    out = _polish(_canonicalize(raw))
    if out.strip():
        return out
    # Degenerate input (only a legal tag like "A.C.") polished to nothing — keep
    # the parenthesis/comma-free original so the label is never empty.
    return _final_clean(_strip_parens(raw)) or raw.strip()


def _canonicalize(raw: str) -> str:
    if raw in RAW_OVERRIDES:
        return RAW_OVERRIDES[raw]
    norm = normalize(raw)
    address = _address_parts(norm)
    for needle, short in ANCHORS:
        label = _anchor_label(needle, short, norm, address)
        if label:
            return label
    # A string that lists several affiliations is named, when no anchor above
    # claims it, by the fallback from its first-listed one; a late anchor found
    # in a later one must not take it from that.
    listed = _SEVERAL_AFFILIATIONS_RE.search(raw)
    if listed:
        norm = normalize(raw[:listed.end()])
        address = _address_parts(norm)
    for needle, short in LATE_ANCHORS:
        label = _anchor_label(needle, short, norm, address)
        if label:
            return label
    result = fallback_shorten(raw)

    # Some sources write affiliations as "Institution (Country)" or
    # "Institution – Country" with NO comma (e.g. "mirSense (France)",
    # "Technical University Vienna (Austria)", "IEMN – France"). The comma-based
    # tail-stripping in fallback_shorten can't see past a glued, comma-less
    # country, so such a string canonicalizes to ITSELF — and the app then shows
    # no short-name chip (a chip is only rendered when short != long). When, and
    # ONLY when, the normal pipeline above failed to shorten the string at all
    # (result == raw, modulo a trailing period), retry on a copy with that
    # trailing country tail removed. This is strictly additive: any string the
    # existing anchors/overrides/fallback already shorten is returned before we
    # get here, so already-curated maps are byte-for-byte unchanged; we
    # only rescue strings that would otherwise have had no short form.
    if len(result) >= _LONG_NAME:
        acr = _declared_acronym(raw, _polish(result))
        if acr:
            return acr
    if _norm_eq_raw(result, raw):
        stripped = _strip_trailing_country(raw)
        if stripped and stripped != raw:
            # Re-canonicalize the country-free string: it may now hit an anchor
            # (e.g. "University of Leeds …" -> "U Leeds") or, at minimum, the
            # bare institution itself is a shorter label than the original
            # "Institution (Country)". Either is an improvement over showing no
            # chip, so prefer the stripped canonicalization whenever it differs
            # from the original raw input.
            retry = canonicalize(stripped)
            if retry and not _norm_eq_raw(retry, raw):
                return retry
    return result


def _norm_eq_raw(short: str, raw: str) -> bool:
    """True when a canonicalization 'short' is really just the input unchanged
    (no shortening happened), ignoring a trailing period and surrounding
    whitespace — the condition under which the app would render no chip."""
    a = (short or "").strip().rstrip(".").strip()
    b = (raw or "").strip().rstrip(".").strip()
    return a == b


# Trailing country tail in the comma-less "(Country)" or "<dash> Country" forms
# that the comma-based fallback can't reach. Built from the existing
# COUNTRY_TOKENS set (defined above) so the two never drift apart. Dash variants
# cover ASCII hyphen and en/em dashes. Anchored to the END of the string.
_COUNTRY_TAIL_RE = re.compile(
    r"\s*(?:\(\s*(?:%s)\s*\)|[\-\u2013\u2014]\s*(?:%s))\s*$" % (
        "|".join(re.escape(c) for c in
                 sorted(COUNTRY_TOKENS, key=len, reverse=True)),
        "|".join(re.escape(c) for c in
                 sorted(COUNTRY_TOKENS, key=len, reverse=True)),
    ),
    re.IGNORECASE,
)


def _strip_trailing_country(raw: str) -> str:
    """Remove a trailing comma-less country tail, e.g.
    'mirSense (France)' -> 'mirSense', 'IEMN – France' -> 'IEMN'. Loops to
    handle a rare doubled tail like '… (NEST) (Italy)' (the parenthetical that
    is NOT a country, like '(NEST)', is left intact)."""
    out = (raw or "").strip()
    while True:
        new = _COUNTRY_TAIL_RE.sub("", out).strip()
        if new == out:
            return out
        out = new


# ---------------------------------------------------------------------------
# Cross-string consolidation of diacritic-only spelling variants.
#
# The same institution often appears under spellings that differ ONLY by
# accents — typically because it's written in different languages/orthographies
# (Spanish "Universidad de Málaga" vs the ASCII "Universidad de Malaga"; Catalan
# "Universitat Politècnica de València" vs Spanish "Universidad Politécnica de
# Valencia"; French "École Polytechnique" vs "Ecole Polytechnique"). Each
# spelling shortens consistently, but to a DIFFERENT label ("Málaga" vs
# "Malaga"), so one institution ends up with two chips.
#
# This pass folds those together: shorts that become byte-identical once their
# diacritics are stripped (CASE PRESERVED) are treated as one institution and
# all remapped to a single winner spelling. Case is deliberately kept in the
# fold key so this NEVER merges labels that differ by case alone — those can be
# genuinely different institutions (e.g. the German acronym "IOM" vs the
# Portuguese company "Iom"), which we must not conflate.
# ---------------------------------------------------------------------------

def _strip_accents(s: str) -> str:
    return ''.join(c for c in unicodedata.normalize('NFD', s)
                   if not unicodedata.combining(c))


# Every short label any curated anchor / late anchor / raw override can emit.
# A spelling in this set is an intentional, hand-chosen canonical form, so when
# an accent-only group contains one it wins over any fallback-derived spelling
# (protects deliberately-accented labels like "Almería", "Göttingen", "Münster"
# from being de-accented by a colliding fallback string).
_CURATED_SHORTS = ({s for _, s in ANCHORS if '{' not in s}
                   | {s for _, s in LATE_ANCHORS if '{' not in s})


# Shorts shorter than this (letters and digits only) are merged only when they
# differ by diacritics alone: two different acronyms can share their letters
# and differ in case.
_VARIANT_MIN_LETTERS = 5

_SMALL_WORDS = {'and', 'of', 'for', 'in', 'the', 'de', 'des', 'du', 'di', 'la'}


def _variant_key(short: str) -> str:
    """What two spellings of one short name have in common: the letters and
    digits, without diacritics, case, spaces, hyphens or apostrophes."""
    bare = _strip_accents(short)
    letters = re.sub(r'[^a-z0-9]', '', bare.lower())
    return letters if len(letters) >= _VARIANT_MIN_LETTERS else bare


def _odd_words(short: str) -> int:
    """How many words of a short name are written unusually: a first word with
    no capital at all, a long word all in capitals, a capitalized connector.
    Between two spellings of one name, the one with fewer is the better kept."""
    words = short.split()
    odd = 0
    for k, word in enumerate(words):
        letters = ''.join(c for c in word if c.isalpha())
        if not letters:
            continue
        if k == 0 and letters.islower():
            odd += 1
        elif letters.isupper() and len(letters) > 4:
            odd += 1
        elif k > 0 and word.lower() in _SMALL_WORDS and word != word.lower():
            odd += 1
    return odd


# The spelling to keep for a short name that the programs write more than one
# way (an accent, capitals, a hyphen, an apostrophe). A name listed here comes
# out this way in every conference, whichever spellings that conference holds
# — so two apps never show one institution two ways. tests/ fails when the
# pooled strings hold a name with two spellings that nothing here settles.
_SPELLINGS = (
    'AEPONYX',
    'AG Consulting',
    'Ain Shams',
    'Aix-Marseille',
    'Al-Azhar',
    'Alite SRL',
    'Almería',
    'Antalya Training and Research Hospital',
    'Apollon',
    'ATLANT 3D',
    'Atrium Health Wake Forest Baptist',
    'Autónoma de Tamaulipas',
    'Ben-Gurion',
    "Bishop's School",
    'Brelyon',
    'Calabria',
    'Católica del Perú',
    'Chi 3 Optics',
    "Children's Health Andrews Institute",
    'Chungnam National',
    'Citizen Finedevice',
    'CNR-NANO',
    'Ctr Español de Metrología',
    'CTS-UNINOVA',
    'CTS-UNINOVA-LASI',
    'Cyberdyne',
    'Datrix',
    'DoGain Optoelectronic Technology',
    'Dokuz Eylül',
    'Duisburg-Essen',
    'Edwards Lifesciences',
    'ELI-NP',
    'Exail',
    'Federal do Paraná',
    'FEMTOprint',
    'Fotonir ApS',
    'Fujifilm Business Innovation',
    'GAMDAN Optics',
    'Genomalight',
    'Glasgow',
    'Go Lion',
    'Helmut Schmidt',
    'Heriot-Watt',
    'HLJ Technology',
    'HyperLight',
    'Ikerbasque',
    'INESC INOV-Lab',
    'Ingeniería y Tecnología',
    'InPhred',
    'Instituto de Física de São Carlos',
    'Instituto Nacional de Oftalmología',
    'IRsweep',
    'IS-Soft',
    'Ji Hua Laboratory',
    'Koh Young Technology',
    'LASEA',
    'LightHouse',
    'LongPath Technologies',
    'Luxtelligence SA',
    'Lyncée Tec SA',
    'Lynred',
    'Max-IR Labs',
    'MedStar Georgetown Transplant Institute',
    'Milano-Bicocca',
    'mirSense',
    'Moxtek',
    'Málaga',
    'n2-Photonics',
    'Nacional de Ingeniería',
    'NanoseeX',
    'National Research Council',
    'Nebraska-Lincoln',
    'Nexstrom',
    'OFS Fitel',
    'ONERA',
    'OXIDE',
    'País Vasco',
    'Phase Sensitive Innovations',
    'Puerto Rico Mayagüez',
    'Pukyong National',
    'QuantumFrontiers',
    'R A Fisher Associates',
    "Saint Mary's College",
    'Seedsight LDA',
    "Seoul St Mary's Hospital",
    'Shimadzu',
    'Sun Yat-sen',
    'Tamron',
    'TCG CREST',
    'Tecnológico de Monterrey',
    'Tokyo Electron',
    'Tokyo Ohka Kogyo',
    'Topcon',
    'Tydex',
    'Télécom Paris',
    'Umicore IR Glass',
    'Valencia',
    'Warwick',
    'X-Celeprint',
    'Zürich',
    'École de Technologie Supérieure',
    'École Polytechnique',
    'Özyeğin',
)


def _settled_spellings() -> dict[str, str]:
    """{_variant_key: the spelling to use}: every curated label (an anchor's
    or an override's, as it comes out polished), then _SPELLINGS, which also
    decides between two curated labels that are one name."""
    from collections import defaultdict
    by_key: dict[str, set] = defaultdict(set)
    for label in _CURATED_SHORTS | set(RAW_OVERRIDES.values()):
        short = _polish(label)
        by_key[_variant_key(short)].add(short)
    table = {k: next(iter(v)) for k, v in by_key.items() if len(v) == 1}
    table.update({_variant_key(s): s for s in _SPELLINGS})
    return table


_SPELLING_OF = _settled_spellings()


def _consolidate_accent_variants(mapping: dict[str, str]) -> dict[str, str]:
    """Remap shorts that are one name spelt differently onto one winner.

    A name with a settled spelling (_SPELLING_OF) takes it, in every
    conference alike. What follows is for the names nothing has settled yet,
    and depends on which spellings this conference holds.

    Two shorts are one name when they differ only by diacritics, or (for
    names of _VARIANT_MIN_LETTERS letters or more) only by case, spaces,
    hyphens or apostrophes.

    Winner per group, by descending preference:
      1. a curated (anchor/override) spelling — the intended canonical form;
      2. the spelling with the fewest unusually written words (_odd_words);
      3. the spelling the most raw strings already resolve to (data consensus);
      4. the accented spelling (the native, more-correct orthography);
      5. the spelling with more capitals;
      6. the longer spelling, then alphabetical — purely for determinism.
    No-op for any conference whose shorts have no such collisions, so maps
    without variants are byte-for-byte unchanged.
    """
    from collections import Counter, defaultdict
    mapping = {raw: _SPELLING_OF.get(_variant_key(short), short)
               for raw, short in mapping.items()}
    counts = Counter(mapping.values())            # raw strings per short label
    curated = _CURATED_SHORTS | set(RAW_OVERRIDES.values())
    groups: dict[str, set] = defaultdict(set)
    for short in set(mapping.values()):
        groups[_variant_key(short)].add(short)

    winner_of: dict[str, str] = {}
    for variants in groups.values():
        if len(variants) < 2:
            continue
        winner = max(variants, key=lambda s: (
            s in curated, -_odd_words(s), counts[s], s != _strip_accents(s),
            sum(c.isupper() for c in s), len(s), s))
        for v in variants:
            if v != winner:
                winner_of[v] = winner
    if not winner_of:
        return mapping
    return {raw: winner_of.get(short, short) for raw, short in mapping.items()}


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------

def build(data: dict | list) -> dict[str, str]:
    """Build the raw-affiliation -> short-name mapping.

    `data` is the dict the processor bundles into conference_data.json. This
    reads only its "affiliation_sources" value: a single flat list of raw
    affiliation strings (full-address lines, presider affiliations, and
    institution names all pooled and de-duplicated by the processor, which also
    splits any ';'-joined lists at the source). Each distinct string is
    canonicalized into its short label.

    Callers may pass either the whole JSON (a dict with an "affiliation_sources"
    list) or the bare list itself.

    Pure apart from progress logging: it RETURNS the mapping and writes no file.
    Normal app builds (build_conference_app.py) just use the returned dict — no
    affiliation_map.txt is dropped on disk. Callers that want a text dump (the
    CLI's --out, the regression tests) render it themselves via render_text().
    Verbose by design: the canonicalization is summarized on stdout, prefixed
    `[affil]` to match the convention build_conference_app.py uses for
    affiliation-related logs.
    """
    print('[affil] building map from the processor data JSON')
    if isinstance(data, dict):
        sources = data.get('affiliation_sources') or []
    else:
        # The bare affiliation_sources list passed directly.
        sources = data or []
    affils: set[str] = {s.strip() for s in sources if s and s.strip()}

    print(f'[affil]   canonicalizing {len(affils):,} unique raw strings…')
    mapping = {k: canonicalize(k) for k in sorted(affils)}

    # How many of the raw strings landed in the curated anchors/overrides
    # vs. fell all the way through to fallback_shorten? Computed BEFORE the
    # accent-consolidation below so the stat reflects the canonicalizer itself.
    n_fallback = sum(1 for k, v in mapping.items() if v == fallback_shorten(k))

    # Fold together shorts that differ only by diacritics (the same institution
    # written in different languages/orthographies), so one institution renders
    # one chip rather than several accent-variant chips.
    before = dict(mapping)
    mapping = _consolidate_accent_variants(mapping)
    n_merged = sum(1 for k in mapping if mapping[k] != before[k])
    if n_merged:
        print(f'[affil]   consolidated {n_merged} affiliation(s) onto an '
              f'accent-variant canonical spelling')
    n_short = len(set(mapping.values()))
    n_anchored = len(mapping) - n_fallback
    print(f'[affil]   {n_anchored:,} matched a curated anchor; '
          f'{n_fallback:,} used the fallback shortener')
    print(f'[affil] built map: {len(mapping):,} raw -> {n_short:,} short names')

    return mapping


def render_text(mapping: dict[str, str]) -> str:
    """Return the mapping as a deterministic, tab-separated text block.

    One ``<raw_affiliation>\t<canonical_short_name>`` line per entry, sorted by
    raw key, with a trailing newline. Tab is the separator (rather than comma)
    because the raw affiliation keys themselves contain many commas; any tab or
    newline embedded in a key/value is defanged to a space so each mapping stays
    on exactly one line.

    This is a PURE function — it touches no filesystem. It's what the regression
    tests compare against their golden snapshots and what the CLI prints/writes.
    """
    lines = []
    for k in sorted(mapping):
        kk = k.replace('\t', ' ').replace('\n', ' ')
        vv = mapping[k].replace('\t', ' ').replace('\n', ' ')
        lines.append(f'{kk}\t{vv}')
    return '\n'.join(lines) + '\n'


def main() -> None:
    import json
    ap = argparse.ArgumentParser()
    ap.add_argument('--data', default='conference_data.json',
                    help='Path to the data JSON the processor produces.')
    ap.add_argument('--out', default=None,
                    help='Optional path to write the rendered map to. If '
                         'omitted, the map is printed to stdout and NO file is '
                         'written.')
    args = ap.parse_args()
    with open(args.data, encoding='utf-8') as f:
        data = json.load(f)
    text = render_text(build(data))
    if args.out:
        Path(args.out).write_text(text, encoding='utf-8')
        print(f'[affil] wrote {args.out}')
    else:
        # No --out: emit to stdout so a caller can redirect if they want a file,
        # but nothing is dropped on disk by default.
        print(text, end='')


if __name__ == '__main__':
    main()