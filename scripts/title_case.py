"""title_case.py - recase titles a program prints in ALL CAPS.

A program that prints titles in ALL CAPS still writes its acronyms in normal
mixed case elsewhere (other titles, session descriptions, institution names),
so that correctly-cased text is a ready-made dictionary of how each acronym is
actually written. The builder learns that casing from the conference's own
data (learn_acronyms) and uses it to render the shouting titles in Title Case
(smart_title). Nothing conference-specific lives here: the only hardcoded data
is the CURATED_ACRONYMS seed of generic field vocabulary.

This is its own module, not part of build_conference_app.py, so that it can be
imported and tested (see tests/test_title_case.py).
"""
from __future__ import annotations

import re
from collections import Counter

# Joining words a title keeps in lower case, except as its first or last word
# or straight after a colon.
TITLE_MINOR = {"a", "an", "and", "as", "at", "but", "by", "for", "from", "in",
               "of", "on", "or", "the", "to", "via", "with", "vs", "nor"}

# A seed of well-known field acronyms / materials / units that may never appear
# in mixed case in an all-caps-titled program, so they can't be learned from the
# corpus. These are GENERIC domain vocabulary (not conference content); extend
# as needed. Keyed UPPERCASE -> canonical; curated entries override the learned
# casing. Alpha runs inside a hyphen/slash compound are looked up individually.
CURATED_ACRONYMS = {
    # MEMS / NEMS family
    "MEMS": "MEMS", "NEMS": "NEMS", "FERRONEMS": "FerroNEMS", "MEM": "MEM",
    "CMOS": "CMOS", "MBE": "MBE", "BIOMEMS": "BioMEMS", "MOEMS": "MOEMS",
    # piezoelectric / wide-bandgap materials & compounds
    "ALN": "AlN", "ALSCN": "AlScN", "SCALN": "ScAlN", "SC": "Sc", "SIC": "SiC",
    "GAN": "GaN", "GAAS": "GaAs", "PZT": "PZT", "PMN": "PMN", "PT": "PT",
    "HZO": "HZO", "HFO": "HfO", "SIO": "SiO", "LITAO": "LiTaO", "LINBO": "LiNbO",
    "ZNO": "ZnO",
    # transducers / detectors
    "PMUT": "PMUT", "PMUTS": "PMUTs", "CMUT": "CMUT", "BAW": "BAW", "SAW": "SAW",
    "SFAT": "SFAT", "SPAD": "SPAD",
    # devices / processes / measurement
    "DLP": "DLP", "LDV": "LDV", "DOF": "DOF", "IMU": "IMU", "SOI": "SOI",
    "PDMS": "PDMS", "PECVD": "PECVD", "VHF": "VHF", "FET": "FET",
    "BIOFET": "BioFET", "CNT": "CNT", "RF": "RF", "LC": "LC", "DC": "DC",
    "IR": "IR", "VNC": "VNC", "SU": "SU", "TPP": "TPP", "PP": "PP", "DLW": "DLW",
    "ML": "ML", "AI": "AI", "RT": "RT", "LAMP": "LAMP", "TCF": "TCF",
    "TCQ": "TCQ", "NN": "NN", "GW": "GW", "THG": "THG", "ENZ": "ENZ",
    "LED": "LED", "OLED": "OLED", "CAD": "CAD", "DHM": "DHM", "DCS": "DCS",
    # chemistry / biology / medicine
    "DNA": "DNA", "RNA": "RNA", "PFOS": "PFOS", "PFAS": "PFAS", "PH": "pH",
    "OTC": "OTC", "PTT": "PTT", "PK": "PK", "PD": "PD",
    # units (lower/mixed case)
    "MHZ": "MHz", "GHZ": "GHz", "KHZ": "kHz", "MK": "mK", "PPM": "ppm",
    "NM": "nm",
    # well-known organizations / brands
    "ADI": "ADI", "NIST": "NIST", "NRL": "NRL", "CEA": "CEA", "NANOSI": "NanoSI",
}


def is_allcaps_title(s: str) -> bool:
    """True when a title's alphabetic content is essentially all upper-case:
    the signal that it is a SHOUTING title needing acronym-aware recasing rather
    than a normally-cased one (which is left untouched)."""
    letters = [c for c in s if c.isalpha()]
    if len(letters) < 3:
        return False
    upper = sum(1 for c in letters if c.isupper())
    return upper / len(letters) >= 0.8


def _count_forms(texts) -> dict[str, Counter]:
    """Each token's spellings, keyed by its UPPERCASE form."""
    forms: dict[str, Counter] = {}
    for text in texts:
        for tok in (text or "").split():
            core = tok.strip(".,;:!?()[]{}\"'")
            if len(core) < 2 or not any(c.isalpha() for c in core):
                continue
            forms.setdefault(core.upper(), Counter())[core] += 1
    return forms


def _is_acronym_cased(form: str) -> bool:
    """Has an uppercase letter and is not just an ordinary Capitalized word."""
    return (any(c.isupper() for c in form)
            and form != form[:1].upper() + form[1:].lower())


def learn_acronyms(prose: list[str], names: list[str] = ()) -> dict[str, str]:
    """Learn canonical acronym casing from already-correctly-cased text. Maps
    each token's UPPERCASE form to its most common observed casing, keeping only
    those whose canonical form is genuinely acronym-cased.

    `prose` is running text (normally-cased titles, session descriptions);
    `names` is institution names, which carry brand and laboratory casings the
    prose may never spell out. A name counts like prose, with one exception: a
    word the prose writes in plain lower case is an ordinary word of this
    program, and what the prose says about it stands. Otherwise a laboratory
    whose all-capitals name is an ordinary word, listed on many talks, would
    outvote that word's ordinary use and put it in capitals in every title."""
    prose_forms = _count_forms(prose)
    name_forms = _count_forms(names)
    acr: dict[str, str] = {}
    for up in prose_forms.keys() | name_forms.keys():
        counter = Counter(prose_forms.get(up, ()))
        ordinary = any(form == form.lower() for form in counter)
        if not ordinary:
            counter.update(name_forms.get(up, ()))
        # Ties go to the spelling met first, prose before names.
        canon = max(counter, key=counter.get)
        if _is_acronym_cased(canon):
            acr[up] = canon
    return acr


# A whole roman numeral (II, XVIII), and nothing that merely starts like one:
# an ordinary word made of or starting with the letters i/v/x/l/c/d/m is NOT a
# numeral and must not be frozen uppercase. Always use with fullmatch().
_ROMAN_NUMERAL_RE = re.compile(
    r"M{0,4}(CM|CD|D?C{0,3})(XC|XL|L?X{0,3})(IX|IV|V?I{0,3})", re.I)


def is_roman_numeral(alpha: str) -> bool:
    return len(alpha) >= 2 and _ROMAN_NUMERAL_RE.fullmatch(alpha) is not None


# A run of Latin letters, accented ones included, so that an accented capital
# inside a word is recased with the rest of it. Greek letters and signs (the
# micro sign, the multiplication sign) are left as they are: in a title they
# are symbols, and upper- or lowercasing one would change what it says.
_LETTERS = "A-Za-z\u00C0-\u00D6\u00D8-\u00F6\u00F8-\u024F"
_RUN_RE = re.compile(f"[{_LETTERS}]+")


def _lookup(up: str, acr: dict[str, str]) -> str | None:
    """A token's learned casing, also for the plural of a learned acronym."""
    if up in acr:
        return acr[up]
    if up.endswith("S") and up[:-1] in acr:
        return acr[up[:-1]] + "s"
    return None


def recase_token(core: str, acr: dict[str, str]) -> str:
    """Apply acronym casing to one UPPERCASE token, falling back to roman-numeral
    preservation and ordinary Capitalization. Alpha runs inside a hyphen/slash
    compound are recased independently so a buried acronym still restores, and a
    minor joining word inside a compound (not its first run) is lowercased
    (a fabricated example: "ABX-ON-XYZ" -> "AbX-on-XyZ")."""
    hit = _lookup(core.upper(), acr)
    if hit is not None:
        return hit
    alpha = re.sub(r"[^A-Za-z]", "", core)
    if is_roman_numeral(alpha):
        return core.upper()

    idx = [0]

    def _run(m: "re.Match") -> str:
        seg = m.group(0)
        first = idx[0] == 0
        idx[0] += 1
        hit = _lookup(seg.upper(), acr)
        if hit is not None:
            return hit
        if not first and seg.lower() in TITLE_MINOR:
            return seg.lower()
        return seg[:1].upper() + seg[1:].lower()
    out = _RUN_RE.sub(_run, core)
    # Possessive: "ADI'S" -> "ADI's".
    return re.sub(r"'S\b", "'s", out)


def smart_title(t: str, acr: dict[str, str]) -> str:
    """Render an all-UPPERCASE title for display: restore learned acronym
    casing, lowercase minor joining words (except at the start/end), and
    capitalize the first word and any word after a colon."""
    toks = t.split()
    n = len(toks)
    out = []
    at_start = True   # first word, or first word after a ':'
    for i, tok in enumerate(toks):
        alpha = re.sub(r"[^A-Za-z]", "", tok).lower()
        if _lookup(tok.upper(), acr) is None \
                and 0 < i < n - 1 and alpha in TITLE_MINOR:
            rep = tok.lower()
        else:
            rep = recase_token(tok, acr)
        if at_start:
            j = next((k for k, c in enumerate(rep) if c.isalpha()), None)
            if j is not None and rep[j].islower():
                rep = rep[:j] + rep[j].upper() + rep[j + 1:]
        out.append(rep)
        at_start = tok.endswith(":")
    return " ".join(out)


def unfamiliar_short_words(caps_titles: list[str], prose: list[str],
                           acr: dict[str, str], *, max_len: int = 5,
                           min_prose: int = 30) -> list[str]:
    """Where a missed acronym would be: the short words of the ALL-CAPS titles
    that were Capitalized like ordinary words although the program's normally-
    cased text never uses them as one. Most frequent first, as Capitalized.
    Most are names and plain words the prose happens not to contain; the list
    is for a curator to glance over, not a list of errors. Empty when the
    program has too little normally-cased text to tell (fewer than `min_prose`
    pieces, or less than twice as many as it has ALL-CAPS titles), since most
    words would then be unfamiliar."""
    if len(prose) < max(min_prose, 2 * len(caps_titles)):
        return []
    known = set()
    for text in prose:
        for w in _RUN_RE.findall(text or ""):
            if w == w.lower() or w == w.capitalize():
                known.add(w.lower())
    seen: Counter = Counter()
    for t in caps_titles:
        for tok in t.split():
            if _lookup(tok.strip(".,;:!?()[]{}\"'").upper(), acr) is not None:
                continue            # the token as a whole has its casing
            for w in _RUN_RE.findall(tok):
                if len(w) < 2 or w.lower() in TITLE_MINOR or w.lower() in known:
                    continue
                if _lookup(w.upper(), acr) is not None or is_roman_numeral(w):
                    continue
                if len(w) <= max_len or not re.search(r"[AEIOUYaeiouy]", w):
                    seen[w.capitalize()] += 1
    return [w for w, _ in seen.most_common()]
