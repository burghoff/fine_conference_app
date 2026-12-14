"""Tests for title_case: recasing the titles a program prints in ALL CAPS.

Every title and name here is invented.
"""
import ast
import importlib.util
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def tc():
    spec = importlib.util.spec_from_file_location(
        "title_case", SCRIPTS_DIR / "title_case.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


# --- roman numerals ---------------------------------------------------------
@pytest.mark.parametrize("word", [
    # Each starts with a letter a roman numeral can start with. None is one.
    "CORRELATION", "DYNAMICS", "MICROSCOPY", "IMAGING", "CELL", "LASERS",
    "VALLEY", "XENON", "LIGHT", "DIAGNOSTIC", "MIMICKING", "INNER", "CIVIL",
    "VILLI", "MILL", "LIMIT", "DIM", "ILL",
])
def test_a_word_that_starts_like_a_numeral_is_not_one(tc, word):
    assert not tc.is_roman_numeral(word)
    assert tc.recase_token(word, {}) == word.capitalize()


@pytest.mark.parametrize("numeral", ["II", "III", "IV", "VI", "IX", "XII",
                                     "XVIII", "XXIII", "XL", "MMXXV"])
def test_a_roman_numeral_stays_capital(tc, numeral):
    assert tc.is_roman_numeral(numeral)
    assert tc.recase_token(numeral, {}) == numeral
    assert tc.smart_title(f"NOVEL DEVICES {numeral}", {}) == f"Novel Devices {numeral}"


def test_a_single_letter_is_not_frozen_as_a_numeral(tc):
    assert not tc.is_roman_numeral("I")
    assert tc.smart_title("DEVICES AND CIRCUITS I", {}) == "Devices and Circuits I"


# --- smart_title ------------------------------------------------------------
def test_title_case_with_minor_words(tc):
    assert tc.smart_title("CELL, TISSUE, AND ORGAN DYNAMICS I", {}) == \
        "Cell, Tissue, and Organ Dynamics I"
    assert tc.smart_title("THE LIMITS OF IMAGING IN VIVO", {}) == \
        "The Limits of Imaging in Vivo"


def test_first_word_and_word_after_a_colon_are_capitalized(tc):
    assert tc.smart_title("ON MATERIALS: A LOOK AT THE FIELD", {}) == \
        "On Materials: A Look at the Field"


def test_acronyms_plurals_and_compounds(tc):
    acr = {"ABX": "AbX", "QRS": "QRS"}
    assert tc.smart_title("ABX AND QRSS FOR LOW-COST QRS-BASED IMAGING", acr) == \
        "AbX and QRSs for Low-Cost QRS-Based Imaging"
    assert tc.recase_token("ABX-ON-QRS", acr) == "AbX-on-QRS"
    assert tc.recase_token("ABX'S", acr) == "AbX's"


def test_an_acronym_that_is_also_a_minor_word_keeps_its_casing(tc):
    assert tc.smart_title("SENSING AT THE EDGE", {"AT": "AT"}) == "Sensing AT the Edge"


def test_accented_capitals_are_recased_with_their_word(tc):
    assert tc.smart_title("A CAF\u00c9 RESONATOR", {}) == "A Caf\u00e9 Resonator"
    assert tc.smart_title("\u00c9COLE AND FIELD", {}) == "\u00c9cole and Field"


def test_signs_and_greek_letters_are_left_alone(tc):
    # The micro sign is not a letter to recase: its capital is another letter.
    assert tc.smart_title("A \u00b5DICER FOR TISSUE", {}) == "A \u00b5Dicer for Tissue"
    assert tc.smart_title("3 \u03a9 LOADS", {}) == "3 \u03a9 Loads"


def test_a_token_looked_up_whole_keeps_its_casing(tc):
    acr = {"AB12-3": "AB12-3", "X-RAY": "X-ray"}
    assert tc.smart_title("DETECTION OF AB12-3 BY X-RAY", acr) == "Detection of AB12-3 by X-ray"


# --- is_allcaps_title -------------------------------------------------------
def test_which_titles_count_as_all_caps(tc):
    assert tc.is_allcaps_title("NOVEL DEVICES II")
    assert tc.is_allcaps_title("QRSs AND OTHER NOVEL DEVICES")   # one small letter
    assert not tc.is_allcaps_title("Novel devices for QRS imaging")
    assert not tc.is_allcaps_title("II")                         # too little to tell


# --- learn_acronyms ---------------------------------------------------------
def test_learns_the_most_common_acronym_casing(tc):
    prose = ["Fast AbX readout", "AbX arrays at scale", "An ABX primer",
             "Imaging with QRS", "Imaging again"]
    acr = tc.learn_acronyms(prose)
    assert acr["ABX"] == "AbX" and acr["QRS"] == "QRS"
    assert "IMAGING" not in acr and "FAST" not in acr


def test_a_name_teaches_a_casing_the_prose_never_writes(tc):
    acr = tc.learn_acronyms(["Imaging of tissue"], ["ZedWorks Institute", "QRS Labs"])
    assert acr["ZEDWORKS"] == "ZedWorks" and acr["QRS"] == "QRS"


def test_a_name_cannot_outvote_an_ordinary_word_of_the_prose(tc):
    # A laboratory called PRISM, listed on many talks, and one talk about a prism.
    prose = ["A prism for beam steering"]
    names = ["PRISM Laboratory"] * 40
    assert "PRISM" not in tc.learn_acronyms(prose, names)
    assert tc.smart_title("NOVEL PRISM DESIGNS", tc.learn_acronyms(prose, names)) == \
        "Novel Prism Designs"


def test_a_name_still_counts_when_the_prose_only_has_a_stray_spelling(tc):
    # The prose never writes the word in lower case, so the names count too.
    acr = tc.learn_acronyms(["Sources at Thz frequencies"], ["THz Centre"] * 3)
    assert acr["THZ"] == "THz"


# --- unfamiliar_short_words -------------------------------------------------
def test_reports_short_words_the_prose_never_uses(tc):
    prose = [f"Imaging of tissue with light, part {i}" for i in range(40)]
    caps = ["QZT IMAGING OF TISSUE II", "LIGHT AND QZT", "ZEDWORKSIAN LIGHT"]
    assert tc.unfamiliar_short_words(caps, prose, {}) == ["Qzt"]
    assert tc.unfamiliar_short_words(caps, prose, {"QZT": "QZT"}) == []


def test_reports_nothing_when_there_is_too_little_prose_to_tell(tc):
    assert tc.unfamiliar_short_words(["QZT IMAGING"], ["Imaging"], {}) == []
    # ... or when most of the program's titles are the ALL-CAPS ones.
    prose = [f"Imaging of tissue, part {i}" for i in range(40)]
    caps = [f"QZT IMAGING {i}" for i in range(30)]
    assert tc.unfamiliar_short_words(caps, prose, {}) == []


def test_a_formula_looked_up_whole_is_not_reported(tc):
    prose = [f"Imaging of tissue with light, part {i}" for i in range(40)]
    assert tc.unfamiliar_short_words(["QZTO3 IMAGING"], prose, {"QZTO3": "QzTO3"}) == []


# --- the builder ------------------------------------------------------------
def test_the_builder_defines_no_module_level_name_twice():
    """A second definition silently replaces the first for every function that
    runs later, whichever one it meant: this is how words starting with a
    roman-numeral letter came to be left in capitals."""
    tree = ast.parse((SCRIPTS_DIR / "build_conference_app.py").read_text(encoding="utf-8"))
    seen: dict[str, int] = {}
    twice = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            names = [node.name]
        elif isinstance(node, ast.Assign):
            names = [t.id for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names = [node.target.id]
        else:
            names = []
        for name in names:
            if name in seen:
                twice.append(f"{name} (lines {seen[name]} and {node.lineno})")
            seen[name] = node.lineno
    assert not twice, twice
